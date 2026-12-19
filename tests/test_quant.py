import math

import numpy as np
import pandas as pd
import pytest

from etf_research.metrics import compute_metrics, high_correlation_pairs, correlation_matrix
from etf_research.scoring import score

from .conftest import synthetic_prices


def test_metrics_on_known_series():
    idx = pd.bdate_range("2025-01-01", periods=300)
    # steady 0.1 %/day growth, with a 10 % drop on day 250 that is never recovered
    s = pd.Series(100 * 1.001 ** np.arange(300), index=idx)
    s.iloc[250:] *= 0.9
    m = compute_metrics(pd.DataFrame({"AAA": s}), {}, risk_free=0.0, market="AAA").loc["AAA"]
    assert m.ret_1m == pytest.approx(1.001 ** 21 - 1, rel=1e-6)
    assert m.ret_12m == pytest.approx(0.9 * 1.001 ** 252 - 1, rel=1e-6)
    assert m.max_dd_12m == pytest.approx(-0.1, abs=1e-3)
    assert m.dd_from_high < 0
    assert m.beta == 1.0
    assert math.isnan(m.expense_pct)


def test_short_history_is_skipped():
    p = synthetic_prices()
    p.loc[p.index[:-30], "PDBC"] = np.nan  # only 30 days of data
    m = compute_metrics(p, {}, 0.0)
    assert "PDBC" not in m.index and "SPY" in m.index


def test_cash_does_not_win_momentum(bundle):
    """T-bill ETFs have ~0 volatility; risk-adjusted momentum must not explode for them."""
    s = bundle.scored
    assert s.loc["SGOV", "f_momentum"] < s["f_momentum"].max()


def test_profiles_change_ranking(bundle):
    m = bundle.metrics.loc[bundle.universe.tickers]
    cons = score(m, "conservative", 0.04)
    aggr = score(m, "aggressive", 0.04)
    # the conservative profile should rank the low-vol T-bill fund higher than the aggressive profile does
    assert cons.loc["SGOV", "quant_score"] >= aggr.loc["SGOV", "quant_score"]
    assert set(cons["quant_score"].between(0, 100)) == {True}


def test_correlated_pairs():
    p = synthetic_prices()
    p["SPY2"] = p["SPY"] * 1.0001
    pairs = high_correlation_pairs(correlation_matrix(p, ["SPY", "SPY2", "GLD"]))
    assert pairs[0][:2] == ("SPY", "SPY2")


def test_signal_flags_read_signs_correctly():
    from etf_research.agents.base import signal_flags
    down = {"vs_sma200": -0.15, "ret_12m": -0.2, "rsi14": 25, "dd_from_high": -0.3, "vol_12m": 0.5, "quant_score": 4}
    assert signal_flags(down) == ("below 200d avg, down over 12m, oversold, 30% below 12m high, "
                                  "very volatile, low-ranked by quant")
    up = {"vs_sma200": 0.05, "ret_12m": 0.2, "rsi14": 75, "dd_from_high": -0.01, "vol_12m": 0.04, "quant_score": 90}
    assert signal_flags(up) == "above 200d avg, up over 12m, overbought, low volatility, top-ranked by quant"
    assert signal_flags({"vs_sma200": float("nan")}) == ""


def test_runaway_output_is_retried_fresh():
    from types import SimpleNamespace

    from etf_research.config import OllamaConfig
    from etf_research.llm import OllamaLLM
    from etf_research.schemas import PickCheck

    llm = OllamaLLM(OllamaConfig(max_retries=1))
    sent = []
    replies = iter([
        SimpleNamespace(message=SimpleNamespace(content='{"ticker": "SPY", "reason": "aaaaaaaa', thinking=""),
                        done_reason="length", prompt_eval_count=10, eval_count=8192),
        SimpleNamespace(message=SimpleNamespace(content='{"ticker": "SPY", "verdict": "keep", "reason": "ok"}',
                                                thinking=""), done_reason="stop", prompt_eval_count=10, eval_count=20),
    ])

    def fake_chat(messages, fmt):
        sent.append([m["content"] for m in messages])
        return next(replies)

    llm._chat = fake_chat
    out = llm.structured(agent="t", system="s", user="u", schema=PickCheck, allowed_tickers=["SPY"])
    assert out.verdict == "keep" and llm.calls[-1].attempts == 2
    assert len(sent[1]) == 2 and "aaaa" not in " ".join(sent[1]) and "short sentences" in sent[1][1]


def test_missing_tickers_are_retried(monkeypatch, tmp_path):
    from etf_research.data import market
    from etf_research.data.cache import DiskCache

    idx = pd.bdate_range("2026-01-01", periods=5)
    calls = []

    def fake_download(tickers, period, threads=True):
        calls.append((list(tickers), threads))
        if threads:  # the parallel download drops XLF
            return pd.DataFrame({"SPY": range(5), "XLF": [np.nan] * 5}, index=idx, dtype=float)
        return pd.DataFrame({"XLF": [1.0, 2, 3, 4, 5]}, index=idx)

    monkeypatch.setattr(market, "download_prices", fake_download)
    monkeypatch.setattr(market, "_fund_info", lambda t: market.FundInfo(ticker=t))
    md = market.fetch_market_data(["SPY", "XLF"], "2y", DiskCache(tmp_path, 1))
    assert md.missing == [] and md.prices["XLF"].notna().all()
    assert calls == [(["SPY", "XLF"], True), (["XLF"], False)]
