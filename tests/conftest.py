from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from etf_research.config import Bucket, Config, Universe
from etf_research.data.macro import Indicator, MacroSnapshot
from etf_research.data.market import FundInfo, MarketData
from etf_research.metrics import compute_metrics
from etf_research.pipeline import DataBundle
from etf_research.scoring import score

TICKERS = {
    "us_equity": ["SPY", "QQQ", "IWM"],
    "fixed_income": ["SGOV", "IEF", "TLT"],
    "real_assets": ["GLD", "PDBC"],
}


def synthetic_prices(n: int = 400, seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2024-06-03", periods=n)
    drift = {"SPY": 0.0004, "QQQ": 0.0006, "IWM": 0.0001, "SGOV": 0.00015, "IEF": 0.0001,
             "TLT": -0.0001, "GLD": 0.0008, "PDBC": 0.0, "UUP": 0.0}
    vol = {"SPY": 0.01, "QQQ": 0.013, "IWM": 0.014, "SGOV": 0.0002, "IEF": 0.004,
           "TLT": 0.009, "GLD": 0.009, "PDBC": 0.011, "UUP": 0.004}
    mkt = rng.normal(0, 1, n)
    cols = {}
    for t in drift:
        beta = 0.9 if t in ("SPY", "QQQ", "IWM") else 0.1
        shocks = beta * mkt + np.sqrt(1 - beta ** 2) * rng.normal(0, 1, n)
        cols[t] = 100 * np.exp(np.cumsum(drift[t] + vol[t] * shocks))
    return pd.DataFrame(cols, index=idx)


@pytest.fixture
def universe() -> Universe:
    return Universe(buckets=[Bucket(k, k.replace("_", " "), v) for k, v in TICKERS.items()],
                    benchmarks=["SPY", "TLT", "GLD", "UUP"])


@pytest.fixture
def bundle(universe) -> DataBundle:
    prices = synthetic_prices()
    info = {t: FundInfo(ticker=t, name=f"{t} fund", expense_ratio_pct=0.1, aum_usd=1e10, yield_pct=1.0)
            for t in prices.columns}
    macro = MacroSnapshot(indicators=[Indicator("3-month Treasury yield", "%", 4.0, "2026-01-01")],
                          signals=["VIX at 18.0 is normal."])
    metrics = compute_metrics(prices, info, macro.risk_free_rate)
    scored = score(metrics.loc[universe.tickers], "moderate", macro.risk_free_rate)
    return DataBundle(universe=universe, market=MarketData(prices=prices, info=info), macro=macro,
                      metrics=metrics, scored=scored)


@pytest.fixture
def cfg(tmp_path) -> Config:
    return Config(base_dir=tmp_path)


def make_headlines(n: int = 6):
    from datetime import datetime, timedelta, timezone

    from etf_research.data.news import Headline

    now = datetime(2026, 12, 19, 8, tzinfo=timezone.utc)
    titles = ["Fed signals rate cuts next year", "Gold hits record as dollar slides", "Oil falls on supply glut",
              "Tech earnings beat estimates", "Bond yields drop sharply", "Trade tensions ease"]
    return [Headline(id=f"N{i + 1}", title=titles[i % len(titles)], summary="", source="Test Wire",
                     published=now - timedelta(hours=i), link=f"https://example.com/{i}") for i in range(n)]


@pytest.fixture
def headlines():
    return make_headlines()


@pytest.fixture(autouse=True)
def offline_fund_profiles(monkeypatch):
    """Tests never call Yahoo: fund profiles come from a fixed table."""
    from etf_research import overlap
    from etf_research.overlap import Profile

    tech = {"technology": 0.3, "financial_services": 0.15, "healthcare": 0.15, "industrials": 0.1,
            "consumer_cyclical": 0.1, "communication_services": 0.1, "energy": 0.1}

    def fake(ticker):
        if ticker in ("BND", "SGOV", "IEF", "TLT"):
            return Profile(ticker, "bond_or_other")
        if ticker in ("GLD", "PDBC"):
            return Profile(ticker, "bond_or_other")
        return Profile(ticker, "fund", {"AAPL": 0.07}, {"AAPL": "Apple"}, tech)

    monkeypatch.setattr(overlap, "fetch_profile", fake)
