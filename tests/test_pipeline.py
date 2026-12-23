"""The daily-picks pipeline end to end, with a scripted fake model (no Ollama, no network)."""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import date

import pytest

from etf_research.history import record_picks
from etf_research.llm import LLMError, build_json_schema
from etf_research.pipeline import run_picks
from etf_research.report import render_markdown, write_reports
from etf_research.schemas import (NewsBrief, Pick, PickCheck, Picks, Scenario, Scenarios, SectorTilt,
                                  SkepticReview, Theme)

TODAY = date(2026, 12, 19)


def brief():
    return NewsBrief(mood="neutral", summary="Rates are expected to fall.", themes=[
        Theme(title="Rate cuts ahead", explanation="The Fed hinted at cuts.", headline_ids=["N1", "N5"],
              helps=["bonds", "gold"], hurts=["dollar"], importance=4)])


def pick(t, ids=("N1",), conviction=4):
    return Pick(ticker=t, headline=f"Buy {t}", why_today="Because of the news.", what_it_is=f"{t} fund",
                risk="It can fall.", horizon="months", conviction=conviction, headline_ids=list(ids))


class FakeLLM:
    """Picks the given tickers in order; the skeptic drops anything listed in `drop`."""

    def __init__(self, choose=("GLD", "TLT"), drop=(), fail=()):
        self.choose, self.drop, self.fail = list(choose), set(drop), set(fail)
        self.prompts: dict[str, list[str]] = {}
        self.enums: dict[str, dict] = {}
        self.calls = []

    def structured(self, *, agent, system, user, schema, allowed_tickers=None, enums=None):  # noqa: C901
        self.prompts.setdefault(agent, []).append(user)
        self.enums[agent] = {"ticker": allowed_tickers, **(enums or {})}
        if agent in self.fail:
            raise LLMError(f"{agent}: simulated failure")
        if schema is NewsBrief:
            return brief()
        if schema is Picks:
            chosen = [t for t in self.choose if t in allowed_tickers][:2] or allowed_tickers[:1]
            return Picks(picks=[pick(t) for t in chosen])
        if schema is Scenarios:
            def sc(name, us, odds):
                return Scenario(name=name, story="Oil spikes (N1, N2) and stocks fall.", odds_pct=odds, us_stocks_pct=us, intl_stocks_pct=us,
                                bonds_pct=1.0, commodities_pct=0.0,
                                sector_tilts=[SectorTilt(sector="technology", tilt_pct=-5)], watch_for="w",
                                headline_ids=["N1"])
            return Scenarios(scenarios=[sc("Downside", -10, 30), sc("Base case", 2, 50), sc("Upside", 8, 30)])
        if schema is SkepticReview:
            return SkepticReview(checks=[PickCheck(ticker=t, verdict="drop" if t in self.drop else "keep",
                                                   reason="too hot" if t in self.drop else "fine")
                                         for t in allowed_tickers])
        raise AssertionError(schema)


def test_daily_picks(cfg, bundle, headlines, tmp_path):
    llm = FakeLLM()
    r = run_picks(cfg, llm, data=bundle, headlines=headlines, today=TODAY)
    assert [p.ticker for p in r.picks] == ["GLD", "TLT"] and {p.basis for p in r.picks} == {"news"}
    assert len(r.picks[0].chart) == 63 and r.picks[0].chart[-1][1] == pytest.approx(r.picks[0].price, abs=0.01)
    assert r.brief.themes[0].title == "Rate cuts ahead"
    assert r.picks[0].price and r.picks[0].numbers["ret_1w"] is not None
    # agents only see real headlines and eligible tickers
    assert llm.enums["picker"]["headline_ids"] == [h.id for h in headlines]
    assert set(llm.enums["picker"]["ticker"]) == set(bundle.scored.index) - {"SPY"}, \
        "SPY just copies the US core fund, so it isn't offered as a satellite pick"
    assert "Fed signals rate cuts" in llm.prompts["news_analyst"][0]
    md, js = write_reports(r, tmp_path / "reports")
    text = md.read_text(encoding="utf-8")
    assert "Buy GLD" in text and "Not financial advice" in text and "https://example.com/0" in text
    data = json.loads(js.read_text(encoding="utf-8"))
    assert data["picks"][0]["ticker"] == "GLD" and data["headlines"][0]["id"] == "N1"


def test_skeptic_drop_triggers_one_repick(cfg, bundle, headlines):
    llm = FakeLLM(choose=["QQQ", "GLD", "TLT"], drop=["QQQ", "GLD"])
    r = run_picks(cfg, llm, data=bundle, headlines=headlines, today=TODAY)
    assert len(r.picks) == 2, "always two picks"
    assert r.picks[0].ticker == "TLT" and r.picks[0].basis == "news"
    assert r.picks[1].basis == "numbers" and r.picks[1].ticker not in ("QQQ", "GLD", "TLT")
    assert {d["ticker"] for d in r.dropped} == {"QQQ", "GLD"}
    assert len(llm.prompts["picker"]) == 2 and "Already rejected" in llm.prompts["picker"][1]
    assert "QQQ" not in llm.enums["picker"]["ticker"], "rejected tickers can't be picked again"


def test_second_round_asks_only_for_the_missing_pick(cfg, bundle, headlines):
    llm = FakeLLM(choose=["GLD", "QQQ", "TLT"], drop=["QQQ"])
    r = run_picks(cfg, llm, data=bundle, headlines=headlines, today=TODAY)
    assert [p.ticker for p in r.picks] == ["GLD", "TLT"]
    assert "pick exactly 1 ETF " in llm.prompts["picker"][1] and "Already picked today: GLD" in llm.prompts["picker"][1]


def test_fallback_when_everything_is_rejected(cfg, bundle, headlines):
    llm = FakeLLM(choose=list(bundle.scored.index), drop=list(bundle.scored.index))
    r = run_picks(cfg, llm, data=bundle, headlines=headlines, today=TODAY)
    assert r.picks[0].ticker == "SPY" and r.picks[0].basis == "default" and r.picks[0].horizon == "years"
    assert len(r.picks) == 2 and r.picks[1].basis == "numbers"


def test_failures_degrade_gracefully(cfg, bundle, headlines):
    r = run_picks(cfg, FakeLLM(fail={"news_analyst", "skeptic"}), data=bundle, headlines=headlines, today=TODAY)
    assert r.brief is None and [p.ticker for p in r.picks] == ["GLD", "TLT"]
    assert any("news analyst failed" in n for n in r.notes) and any("double-checked" in n for n in r.notes)
    r = run_picks(cfg, FakeLLM(fail={"picker"}), data=bundle, headlines=headlines, today=TODAY)
    assert [p.basis for p in r.picks] == ["default", "numbers"]
    render_markdown(r)


def test_no_news_still_picks(cfg, bundle):
    llm = FakeLLM()
    r = run_picks(cfg, llm, data=bundle, headlines=[], today=TODAY)
    assert r.picks and "news_analyst" not in llm.prompts
    assert "No news was available" in llm.prompts["picker"][0]


def test_overlapping_picks_are_reduced(cfg, bundle, headlines):
    bundle.market.prices["IWM"] = bundle.market.prices["QQQ"] * 1.0001  # make IWM move exactly like QQQ
    r = run_picks(cfg, FakeLLM(choose=["QQQ", "IWM"]), data=bundle, headlines=headlines, today=TODAY)
    assert r.picks[0].ticker == "QQQ" and len(r.picks) == 2 and r.picks[1].ticker != "IWM"
    assert any("same bet twice" in n for n in r.notes)


def test_track_record_uses_history(cfg, bundle, headlines):
    first = run_picks(cfg, FakeLLM(), data=bundle, headlines=headlines, today=date(2026, 12, 18))
    hist = record_picks({"picks": [], "last_run": None}, date(2026, 12, 18), first.as_of,
                        [asdict(p) for p in first.picks], first.spy_price, "x.json")
    hist["picks"][0]["price"] *= 0.9          # pretend GLD was 10% cheaper when picked
    for p in hist["picks"]:
        p["as_of"] = "2025-01-02"             # picked on an earlier trading day than today's prices
    llm = FakeLLM()
    r = run_picks(cfg, llm, data=bundle, headlines=headlines, history=hist, today=TODAY)
    gld = next(t for t in r.track if t.ticker == "GLD")
    assert gld.ret == pytest.approx(1 / 0.9 - 1) and gld.spy_ret == pytest.approx(0)
    assert r.track_summary["count"] == 2 and r.track_summary["beat_rate"] == 0.5
    recent = llm.prompts["picker"][0].split("## Recent picks")[1].splitlines()[1]
    assert recent == "GLD, TLT"


def test_schema_restricts_tickers_and_headline_ids():
    schema = build_json_schema(Picks, ["SPY", "QQQ"], {"headline_ids": ["N2", "N10", "N1"]})
    p = schema["properties"]["picks"]["items"]["properties"]
    assert p["ticker"]["enum"] == ["QQQ", "SPY"]
    assert p["headline_ids"]["items"]["enum"] == ["N1", "N2", "N10"]
    assert "$defs" not in json.dumps(schema) and "$ref" not in json.dumps(schema)


def test_headline_ids_are_scrubbed_from_reader_text():
    from etf_research.pipeline import _clean_text

    assert _clean_text("Protected from the restrictions mentioned in headlines N18 and N40.") == \
        "Protected from the restrictions mentioned in today's headlines."
    assert _clean_text("Rates are falling (N3, N7). Buy bonds (headline N2).") == "Rates are falling. Buy bonds."
    assert _clean_text("N95 masks are not an id") == "N95 masks are not an id"


def test_name_only_headline_and_uncited_pick_are_fixed(cfg, bundle, headlines):
    class NameOnly(FakeLLM):
        def structured(self, **kw):
            out = super().structured(**kw)
            if kw["schema"] is Picks:
                out.picks[0].headline = "The G.L.D. fund, U.S. edition"
                out.picks[0].what_it_is = "The G.L.D. fund, U.S. edition, holding gold"
                out.picks[0].why_today = "Gold tends to rise when rates fall. It is up this year."
                out.picks[0].headline_ids = []
            return out

    r = run_picks(cfg, NameOnly(), data=bundle, headlines=headlines, today=TODAY)
    assert r.picks[0].headline == "Gold tends to rise when rates fall."
    assert r.picks[0].why_today == "It is up this year.", "the headline isn't repeated in the explanation"
    assert r.picks[0].basis == "market" and r.picks[1].basis == "news"


def test_picks_avoid_duplicating_what_you_own(cfg, bundle, headlines, monkeypatch):
    from etf_research.holdings import Holdings, Position
    import etf_research.portfolio as portfolio

    bundle.market.prices["GLD"] = bundle.market.prices["QQQ"] * 1.0001   # GLD now moves exactly like QQQ
    monkeypatch.setattr(portfolio, "full_check", lambda cfg, llm, h, prices: {"report": {"total": 1000.0}})
    llm = FakeLLM(choose=["GLD", "TLT", "IEF"])
    h = Holdings([Position("QQQ", value=1000.0)])
    r = run_picks(cfg, llm, data=bundle, headlines=headlines, holdings=h, today=TODAY)
    assert "GLD" not in [p.ticker for p in r.picks] and len(r.picks) == 2
    assert "GLD" not in llm.enums["picker"]["ticker"], "a duplicate of a holding is screened out before the picker"
    assert "What the investor already owns" in llm.prompts["picker"][0] and "QQQ" in llm.prompts["picker"][0]
    assert " | fit" in llm.prompts["picker"][0], "the picker sees how each fund fits the portfolio"
    assert r.portfolio == {"report": {"total": 1000.0}}



def test_forecast_for_example_plan_and_for_your_holdings(cfg, bundle, headlines, monkeypatch):
    import etf_research.portfolio as portfolio
    from etf_research.holdings import Holdings, Position

    for t in ("VTI", "VXUS", "BND"):  # the core funds' price history
        bundle.market.prices[t] = bundle.market.prices["SPY" if t == "VTI" else "IEF" if t == "BND" else "GLD"]
    r = run_picks(cfg, FakeLLM(), data=bundle, headlines=headlines, today=TODAY)
    o = r.outlook
    assert o["illustrative"] and o["total"] == 10_000 and len(o["scenarios"]) == 3
    assert sum(s["odds_pct"] for s in o["scenarios"]) in (99, 100, 101), "odds are normalized"
    down, base, up = o["scenarios"]
    assert down["yours"]["ret_pct"] < base["yours"]["ret_pct"] < up["yours"]["ret_pct"]
    assert o["sim"]["bands"][0]["p50"] == 10_000 and len(o["sim"]["bands"]) == 13
    assert down["story"] == "Oil spikes and stocks fall.", "headline ids are scrubbed from the story"

    def fake_check(cfg_, llm, h, prices):
        return {"holdings": [{"ticker": "QQQ", "name": "", "value": 8000.0, "role": "satellite", "cash": False},
                             {"ticker": "VMFXX", "name": "", "value": 2000.0, "role": "cash", "cash": True}],
                "report": {"total": 10000.0}}
    monkeypatch.setattr(portfolio, "full_check", fake_check)
    r = run_picks(cfg, FakeLLM(), data=bundle, headlines=headlines, today=TODAY,
                  holdings=Holdings([Position("QQQ", value=8000.0), Position("VMFXX", value=2000.0, cash=True)]))
    o = r.outlook
    assert not o["illustrative"] and o["total"] == 10_000
    d = o["scenarios"][0]
    # 80% in stocks at -10% minus a 5-point tech tilt on a 30% tech fund; cash doesn't move
    assert d["yours"]["ret_pct"] == pytest.approx(0.8 * (-10 - 0.3 * 5), abs=0.01)
    assert d["yours"]["drivers"][0]["ticker"] == "QQQ"
    # the plan: 83% stocks (core + satellite shaped like QQQ) at -11.5%, 17% bonds at +1%
    assert d["plan"]["ret_pct"] == pytest.approx(0.83 * -11.5 + 0.17 * 1.0, abs=0.01)
