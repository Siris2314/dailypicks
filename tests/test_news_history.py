from datetime import date, datetime, timedelta, timezone

import pytest

from etf_research.data.news import parse_feed, select_headlines
from etf_research.history import load_history, record_picks, save_history, track_record

RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Wire</title>
<item><title><![CDATA[Fed &amp; markets: <b>rates</b> to fall]]></title><link>https://example.com/a</link>
  <description>&lt;p&gt;The Fed signalled cuts.&lt;/p&gt;</description><pubDate>Fri, 18 Dec 2026 23:36:00 GMT</pubDate></item>
<item><title>No date</title><link>https://example.com/b</link></item>
<item><title>Bad link</title><link>javascript:alert(1)</link><pubDate>Fri, 18 Dec 2026 20:00:00 GMT</pubDate></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Atom</title>
<entry><title>Oil slides</title><link href="https://example.com/oil"/><updated>2026-12-18T10:00:00Z</updated>
<summary>Supply glut.</summary></entry></feed>"""

BOMB = b"""<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;">]>
<rss><channel><item><title>&lol2;</title></item></channel></rss>"""


def test_parse_rss_and_atom():
    items = parse_feed(RSS, "Wire")
    assert [i["title"] for i in items] == ["Fed & markets: rates to fall", "Bad link"]
    assert items[0]["summary"] == "The Fed signalled cuts." and items[0]["link"] == "https://example.com/a"
    assert items[1]["link"] == "", "non-http links are dropped"
    assert items[0]["published"] == datetime(2026, 12, 18, 23, 36, tzinfo=timezone.utc)
    atom = parse_feed(ATOM, "Atom")
    assert atom[0]["title"] == "Oil slides" and atom[0]["link"] == "https://example.com/oil"


def test_entity_expansion_is_refused():
    with pytest.raises(Exception):
        parse_feed(BOMB, "Evil")


def _h(title, source, hours_ago, summary=""):
    now = datetime(2026, 12, 19, 8, tzinfo=timezone.utc)
    return {"title": title, "summary": summary, "link": "", "source": source,
            "published": now - timedelta(hours=hours_ago)}


def test_select_headlines_balances_dedupes_and_ages_out():
    now = datetime(2026, 12, 19, 8, tzinfo=timezone.utc)
    raw = [_h(f"Busy story {i}", "Busy", i * 0.1) for i in range(20)]
    raw += [_h("Quiet story", "Quiet", 10), _h("Old story", "Quiet", 50),
            _h("Fed cuts rates - Reuters", "Google", 1, summary="Fed cuts rates - Reuters"),
            _h("Fed cuts rates", "Other", 2)]
    hs = select_headlines(raw, now, max_age_hours=36, max_total=6, max_per_source=10)
    titles = [h.title for h in hs]
    assert "Quiet story" in titles, "a quiet source still gets its turn"
    assert "Old story" not in titles
    assert sum(t.startswith("Busy") for t in titles) <= 4
    fed = [h for h in hs if h.title.startswith("Fed cuts")]
    assert len(fed) == 1 and fed[0].summary == "", "duplicate dropped; summary that repeats the title removed"
    assert [h.id for h in hs] == [f"N{i}" for i in range(1, len(hs) + 1)]
    assert hs == sorted(hs, key=lambda h: h.published, reverse=True)


def test_history_roundtrip_and_same_day_replace(tmp_path):
    h = load_history(tmp_path)
    assert h == {"picks": [], "last_run": None}
    pick = {"ticker": "GLD", "price": 100.0, "headline": "x", "conviction": 4, "horizon": "months"}
    h = record_picks(h, date(2026, 12, 18), "2026-12-18", [pick], 500.0, "a.json")
    h = record_picks(h, date(2026, 12, 19), "2026-12-19", [pick | {"ticker": "TLT"}], 505.0, "b.json")
    h = record_picks(h, date(2026, 12, 19), "2026-12-19", [pick | {"ticker": "XLV"}], 505.0, "c.json")
    save_history(tmp_path, h)
    h = load_history(tmp_path)
    assert [p["ticker"] for p in h["picks"]] == ["GLD", "XLV"] and h["last_run"]["report"] == "c.json"
    rows, summary = track_record(h, {"GLD": 110.0, "XLV": 1.0}, 550.0, date(2026, 12, 19))
    assert [r.ticker for r in rows] == ["GLD"], "today's pick has no track record yet"
    assert rows[0].ret == pytest.approx(0.10) and rows[0].spy_ret == pytest.approx(0.10)
    assert summary["count"] == 1 and summary["beat_rate"] == 0.0


def test_local_config_overrides(tmp_path):
    from etf_research.config import load_config

    (tmp_path / "config.toml").write_text('[ollama]\nmodel = "qwen3:8b"\nnum_ctx = 12288\n\n[picks]\nper_day = 2\n')
    assert load_config(tmp_path / "config.toml").ollama.model == "qwen3:8b"
    (tmp_path / "config.local.toml").write_text('[ollama]\nmodel = "qwen3.5:9b"\n\n[picks]\nper_day = 1\n')
    cfg = load_config(tmp_path / "config.toml")
    assert (cfg.ollama.model, cfg.ollama.num_ctx, cfg.picks.per_day) == ("qwen3.5:9b", 12288, 1)
    assert "CNBC" in cfg.news.feeds
    (tmp_path / "config.local.toml").write_text('[ollama]\nmodle = "x"\n')
    with pytest.raises(ValueError, match="unknown config key ollama.modle"):
        load_config(tmp_path / "config.toml")


def test_yahoo_rates_signal_when_fred_is_missing():
    from etf_research.data.macro import Indicator, MacroSnapshot, derive_signals

    snap = MacroSnapshot(indicators=[Indicator("10-year Treasury yield (%)", "", 4.2, "2026-12-18"),
                                     Indicator("13-week T-bill yield (%)", "", 3.6, "2026-12-18")])
    assert snap.risk_free_rate == pytest.approx(0.036)
    assert any("positively sloped at +0.60 pp" in s for s in derive_signals(snap, None, []))


def test_picks_wait_for_a_trading_day_before_counting():
    h = record_picks({"picks": [], "last_run": None}, date(2026, 12, 19), "2026-12-18",
                     [{"ticker": "GLD", "price": 100.0, "headline": "x", "conviction": 3, "horizon": "months"}],
                     500.0, "a.json")
    rows, summary = track_record(h, {"GLD": 100.0}, 500.0, date(2026, 12, 20), as_of="2026-12-18")
    assert rows == [] and summary == {"count": 0, "pending": 1}, "weekend: no new prices, nothing to score yet"
    rows, summary = track_record(h, {"GLD": 103.0}, 505.0, date(2026, 12, 22), as_of="2026-12-21")
    assert summary["count"] == 1 and summary["pending"] == 0 and rows[0].beat is True


def test_link_is_preferred_over_a_non_url_guid():
    from etf_research.data.news import parse_feed
    xml = b"""<rss><channel><item><guid isPermaLink="false">WP-MKTW-1</guid><title>Stocks slip</title>
    <link>https://www.marketwatch.com/story/x</link><pubDate>Thu, 24 Dec 2026 02:52:00 GMT</pubDate></item></channel></rss>"""
    assert parse_feed(xml, "MarketWatch")[0]["link"] == "https://www.marketwatch.com/story/x"
