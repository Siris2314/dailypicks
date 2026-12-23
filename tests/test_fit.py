"""Portfolio fit: picks avoid overlapping what you own, at least one diversifies, and adding to a fund you
already own stays possible and is shown as such."""
from __future__ import annotations

import pytest

from etf_research import overlap
from etf_research.fit import assess, weights_of
from etf_research.holdings import Holdings, Position
from etf_research.overlap import Profile
from etf_research.pipeline import run_picks
from etf_research.report import render_markdown

from .test_pipeline import TODAY, FakeLLM

TECH = {"technology": 0.6, "communication_services": 0.4}


def profiles():
    return {
        "QQQ": Profile("QQQ", "fund", {"AAPL": 0.10, "MSFT": 0.10}, {"AAPL": "Apple", "MSFT": "Microsoft"}, TECH),
        "SPY": Profile("SPY", "fund", {"AAPL": 0.07, "MSFT": 0.06, "JPM": 0.02}, {"AAPL": "Apple"}, TECH),
        "IWM": Profile("IWM", "bond_or_other"),
        "TLT": Profile("TLT", "bond_or_other"),
    }


def test_labels_against_the_whole_portfolio(bundle):
    prices = bundle.market.prices.copy()
    prices["QQQX"] = prices["QQQ"] * 1.0001                       # a copy of a fund you own
    fits = assess(["QQQ", "QQQX", "SPY", "IWM", "TLT"], {"QQQ": 1.0}, prices, profiles())
    assert fits["QQQ"].label == "owned" and "100% of your invested money" in fits["QQQ"].reason
    assert fits["QQQX"].label == "duplicate" and "QQQ" in fits["QQQX"].reason
    spy = fits["SPY"]
    assert spy.label == "overlaps" and spy.top_owned == pytest.approx(13 / 15, abs=0.01)
    assert "Apple" in spy.reason and "technology" in spy.reason, "names the shared companies and the crowded sector"
    assert fits["IWM"].label == "partly" and 0.75 <= fits["IWM"].corr < 0.92
    assert fits["TLT"].label == "diversifies" and fits["TLT"].reason.startswith("It adds something new")


def test_weights_skip_cash_and_price_shares(bundle):
    h = Holdings([Position("QQQ", shares=2.0), Position("TLT", value=0.0), Position("VMFXX", value=500, cash=True)])
    w = weights_of(h, bundle.market.prices)
    assert w == {"QQQ": 1.0}


@pytest.fixture
def owns_qqq(monkeypatch):
    import etf_research.portfolio as portfolio
    table = profiles()
    monkeypatch.setattr(overlap, "fetch_profile", lambda t: table.get(t, Profile(t, "bond_or_other")))
    monkeypatch.setattr(portfolio, "full_check", lambda cfg, llm, h, prices: {"report": {"total": 1000.0}})
    return Holdings([Position("QQQ", value=1000.0)])


def test_adding_to_a_fund_you_own_is_allowed_and_shown(cfg, bundle, headlines, owns_qqq):
    llm = FakeLLM(choose=["QQQ", "TLT", "GLD"])
    r = run_picks(cfg, llm, data=bundle, headlines=headlines, holdings=owns_qqq, today=TODAY)
    assert [p.ticker for p in r.picks] == ["QQQ", "TLT"]
    assert r.picks[0].fit["label"] == "owned" and r.picks[0].fit["label_text"] == "Add to a fund you own"
    assert r.picks[1].fit["label"] == "diversifies"
    assert "SPY" not in llm.enums["picker"]["ticker"], "heavy overlap with what you own is screened out"
    md = render_markdown(r)
    assert "**Fit with what you own:** Add to a fund you own." in md


def test_two_overlapping_ideas_make_room_for_one_that_diversifies(cfg, bundle, headlines, owns_qqq):
    llm = FakeLLM(choose=["QQQ", "IWM", "TLT"])
    r = run_picks(cfg, llm, data=bundle, headlines=headlines, holdings=owns_qqq, today=TODAY)
    assert [p.ticker for p in r.picks] == ["QQQ", "TLT"], "the best idea stays; the second slot diversifies"
    assert any(d["ticker"] == "IWM" and "adds something new" in d["reason"] for d in r.dropped)
    second = llm.prompts["picker"][1]
    assert "Every ETF in the table above adds something their portfolio lacks" in second
    assert "IWM" not in llm.enums["picker"]["ticker"] and "QQQ" not in llm.enums["picker"]["ticker"]


def test_without_holdings_nothing_changes(cfg, bundle, headlines):
    r = run_picks(cfg, FakeLLM(), data=bundle, headlines=headlines, today=TODAY)
    assert all(p.fit is None for p in r.picks)


def test_a_headline_that_is_just_the_fund_name_is_replaced():
    from etf_research.pipeline import _headline
    from etf_research.schemas import Pick
    p = Pick(ticker="XLP", headline="State Street Consumer Staples Select Sector ETF",
             why_today="People still need to eat when the economy slows. More text.", what_it_is="Staples",
             risk="r", horizon="months", conviction=3, headline_ids=[])
    assert _headline(p, "State Street Consumer Staples Select Sector SPDR ETF") == "People still need to eat when the economy slows."
