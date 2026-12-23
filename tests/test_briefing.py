"""News briefings: citations become links, uncited points are dropped, market moves come from prices,
the end-of-day schedule, and the desktop notification."""
from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from etf_research import briefing as br
from etf_research import notify as nt
from etf_research.app import Engine
from etf_research.llm import build_json_schema
from etf_research.schemas import Briefing, BriefPoint, CitedLine

from .conftest import make_headlines
from .test_app import call, server  # noqa: F401  (fixture)

NOW = datetime(2026, 12, 19, 17, 30, tzinfo=timezone.utc)


def briefing(points=None):
    return Briefing(
        headline="Stocks slip as chip rules (N3) bite",
        summary="Tech fell [N3] while oil rose.", headline_ids=["N3", "N1"],
        points=points or [
            BriefPoint(section="business", title="Chip rules", text="Chip stocks fell (N3, N4).", headline_ids=["N3", "N4"]),
            BriefPoint(section="markets", title="Stocks dip", text="The S&P 500 fell.", headline_ids=["N1"]),
            BriefPoint(section="world", title="Made up", text="Nothing cited.", headline_ids=["N99"]),
        ],
        for_investors=[CitedLine(text="Chip funds could stay volatile.", headline_ids=["N3"])],
        watch_next=[CitedLine(text="Inflation data on Wednesday.", headline_ids=["N2"])],
    )


class FakeEditor:
    def __init__(self, result=None):
        self.result, self.prompts, self.enums = result or briefing(), [], {}

    def structured(self, *, agent, system, user, schema, allowed_tickers=None, enums=None):
        assert schema is Briefing
        self.prompts.append(user)
        self.enums = enums
        return self.result


def prices(days=6, today_row=True):
    idx = pd.bdate_range("2026-12-14", periods=days)
    if not today_row:
        idx = idx[:-1]
    data = {t: [100.0 + i for i in range(len(idx))] for t in ("SPY", "QQQ", "XLK", "XLE")}
    data["^TNX"] = [4.0 + 0.01 * i for i in range(len(idx))]
    data["^VIX"] = [15.0 - 0.5 * i for i in range(len(idx))]
    return pd.DataFrame(data, index=idx)


def test_citations_become_numbered_links_and_uncited_points_are_dropped(cfg):
    hs = make_headlines(6)
    llm = FakeEditor()
    data = br.build_briefing(cfg, llm, "evening", headlines=hs, prices=prices(), now=NOW)
    assert llm.enums == {"headline_ids": [h.id for h in hs]}, "the model can only cite headlines it was shown"
    # numbered in order of first citation, each with its real link
    assert [s["n"] for s in data["sources"]] == [1, 2, 3, 4]
    assert data["sources"][0]["link"] == "https://example.com/2" and data["summary_cites"] == [1, 2]
    assert [s["key"] for s in data["sections"]] == ["markets", "business"], "fixed order; the uncited point is gone"
    assert data["dropped"] == 1 and any("without a source" in n for n in data["notes"])
    chip = data["sections"][1]["points"][0]
    assert chip == {"title": "Chip rules", "text": "Chip stocks fell.", "cites": [1, 3]}
    assert "(N3)" not in data["headline"] and "[N3]" not in data["summary"], "ids are scrubbed from the text"
    assert data["for_investors"][0]["cites"] == [1] and data["watch_next"][0]["cites"] == [4]


def test_every_cited_line_needs_a_source_in_the_schema():
    schema = build_json_schema(Briefing, enums={"headline_ids": ["N1", "N2"]})
    point = schema["properties"]["points"]["items"]
    assert point["properties"]["headline_ids"]["items"]["enum"] == ["N1", "N2"]
    assert point["properties"]["headline_ids"]["minItems"] == 1
    assert schema["properties"]["for_investors"]["items"]["properties"]["headline_ids"]["minItems"] == 1


def test_market_moves_from_prices():
    m = br.market_moves(prices(), NOW)
    spy = next(i for i in m["items"] if i["ticker"] == "SPY")
    assert m["session"] == "2026-12-21" and spy["change_pct"] == round((105 / 104 - 1) * 100, 2)
    tnx = next(i for i in m["items"] if i["ticker"] == "^TNX")
    assert tnx["kind"] == "yield" and tnx["change"] == pytest.approx(0.01)
    assert [s["ticker"] for s in m["sectors"]] == ["XLK", "XLE"]
    text = br.moves_text(m, "2026-12-21")
    assert "Trading day: 2026-12-21 (today)" in text and "S&P 500 (SPY): +0.96%" in text and "+1 basis points" in text


def test_morning_uses_the_last_completed_day():
    p = prices()
    today = datetime(2026, 12, 21, 8, tzinfo=timezone.utc)
    m = br.market_moves(p, today, completed_only=True)
    assert m["session"] == "2026-12-18"
    assert "aren't in yet" in br.moves_text(m, "2026-12-21")


def test_late_daily_bar_is_filled_from_intraday():
    daily = prices()
    daily.loc[daily.index[-1], "SPY"] = float("nan")       # Yahoo hasn't published today's bar yet
    idx = pd.date_range("2026-12-21 09:30", periods=4, freq="2h", tz="America/New_York")
    intraday = pd.DataFrame({"SPY": [103.0, 103.5, float("nan"), 102.0]}, index=idx)
    out = br.with_intraday(daily, intraday)
    assert out.loc["2026-12-21", "SPY"] == 102.0, "the day's last intraday price"
    assert out.loc["2026-12-18", "SPY"] == 104.0, "earlier days are untouched"


def test_edition_window_prefers_recent_news(cfg):
    hs = make_headlines(6)
    assert br.recent(hs, "evening", NOW) == hs, "too few recent headlines: use everything read"
    many = [h for i in range(4) for h in make_headlines(6)]
    for i, h in enumerate(many):
        h.id, h.published = f"N{i + 1}", NOW - timedelta(hours=1 if i < 14 else 30)
    assert len(br.recent(many, "evening", NOW)) == 14


def test_save_load_and_markdown_links(cfg):
    data = br.build_briefing(cfg, FakeEditor(), "evening", headlines=make_headlines(6), prices=prices(), now=NOW)
    path = br.save_briefing(cfg, data)
    assert path.name == "2026-12-19-evening.json" and br.FILE_NAME.match(path.name)
    assert br.load_briefing(cfg, "evening")["headline"] == data["headline"]
    assert br.load_briefing(cfg, "morning") is None
    md = path.with_suffix(".md").read_text(encoding="utf-8")
    assert "[Test Wire](https://example.com/2)" in md and "## Companies and industries" in md
    title, body = br.notification_text(data)
    assert title == "Daily Picks · End of day" and "S&P 500" in body


def test_evening_is_due_once_after_the_hour(cfg):
    e = Engine(cfg)
    assert not e.evening_due(datetime(2026, 12, 19, 16, 59))
    assert e.evening_due(datetime(2026, 12, 19, 17, 0))
    br.briefings_dir(cfg).mkdir()
    (br.briefings_dir(cfg) / "2026-12-19-evening.json").write_text("{}")
    assert not e.evening_due(datetime(2026, 12, 19, 21, 0)), "already written today"
    assert e.evening_due(datetime(2026, 12, 20, 17, 5))
    cfg.briefing.evening = False
    assert not e.evening_due(datetime(2026, 12, 20, 17, 5))


def test_evening_job_notifies_and_frees_the_gpu(cfg, monkeypatch):
    sent = []
    monkeypatch.setattr(nt, "notify", lambda *a: sent.append(a) or True)

    class LLM(FakeEditor):
        unloaded = 0

        def unload(self):
            LLM.unloaded += 1
            return True

    llm = LLM()
    e = Engine(cfg)
    monkeypatch.setattr(e, "wait_for_ollama", lambda: llm)
    monkeypatch.setattr(br, "fetch_news", lambda *a, **k: (make_headlines(6), []))
    monkeypatch.setattr(br, "download_moves", lambda: prices())
    e.running = True
    e._brief("evening")
    assert e.running is False and e.error is None and LLM.unloaded == 1
    assert sent and sent[0][0] == "Daily Picks · End of day" and sent[0][2].endswith("/#news")
    assert br.load_briefing(cfg, "evening") is not None
    cfg.briefing.notify_evening = False
    sent.clear()
    e._brief("evening")
    assert not sent


def test_briefing_endpoints(server, cfg):  # noqa: F811
    engine, url = server
    code, body = call(url + "/api/briefings")
    assert code == 200 and json.loads(body) == {"morning": None, "evening": None}
    code, _ = call(url + "/api/briefing", {"edition": "evening"})
    assert code == 403, "needs the app's header"
    code, _ = call(url + "/api/briefing", {"edition": "noon"}, {"X-ETF-App": "1"})
    assert code == 400


def test_windows_notification_text_is_passed_as_data():
    title, body = 'Daily Picks', "Stocks fell'; Remove-Item C:\\ -Recurse; '<b>"
    cmd, env = nt.windows_command(title, body, "http://127.0.0.1:8765/#news")
    script = base64.b64decode(cmd[cmd.index("-EncodedCommand") + 1]).decode("utf-16-le")
    assert "Remove-Item" not in script and env["DP_BODY"] == body, "text reaches PowerShell only as a variable"
    assert "SecurityElement]::Escape" in script and "$env:DP_BODY" in script


def test_notify_never_raises(monkeypatch):
    def boom(*a, **k):
        raise OSError("no notifier")
    monkeypatch.setattr(nt.subprocess, "run", boom)
    assert nt.notify("t", "b") is False


def test_morning_run_writes_the_briefing_from_the_same_headlines(cfg, monkeypatch):
    import etf_research.app as app_mod

    llm = FakeEditor()
    llm.unload = lambda: True
    e = Engine(cfg)
    monkeypatch.setattr(e, "wait_for_ollama", lambda: llm)
    hs = make_headlines(6)
    monkeypatch.setattr(app_mod, "run_once", lambda c, l, progress: (
        type("R", (), {"picks": [type("P", (), {"ticker": "SPY"})()], "headlines": hs})(), None, None))
    monkeypatch.setattr(br, "download_moves", lambda: prices())
    monkeypatch.setattr(br, "fetch_news", lambda *a, **k: pytest.fail("the morning briefing reuses the run's news"))
    cfg.briefing.evening_hour = 24          # whatever the clock says, it's "morning"
    e.running = True
    e._run()
    assert e.error is None and br.load_briefing(cfg, "morning")["read"]["headlines"] == 6
    assert any(p["message"].startswith("News editor is writing the morning briefing") for p in e.progress)
