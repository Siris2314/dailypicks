"""The read-only dashboard copy: static page, data files, no portfolio when asked, no-index headers."""
from __future__ import annotations

import json

from etf_research.holdings import Holdings, Position, save_holdings
from etf_research.pipeline import run_picks
from etf_research.report import write_reports
from etf_research.site import build_site

from .test_pipeline import TODAY, FakeLLM


def make_report(cfg, bundle, headlines, holdings=None):
    r = run_picks(cfg, FakeLLM(), data=bundle, headlines=headlines, today=TODAY, holdings=holdings)
    write_reports(r, cfg.path(cfg.output.reports_dir))
    return r


def test_site_has_the_static_page_and_data(cfg, bundle, headlines, tmp_path):
    make_report(cfg, bundle, headlines)
    out = tmp_path / "site"
    files = build_site(cfg, out)
    page = (out / "index.html").read_text(encoding="utf-8")
    assert "window.DP_STATIC = true" in page and page.index("DP_STATIC") < page.index('"use strict"')
    latest = json.loads((out / "data" / "latest.json").read_text())
    assert [p["ticker"] for p in latest["picks"]] == ["GLD", "TLT"]
    status = json.loads((out / "data" / "status.json").read_text())
    assert status["running"] is False and status["built"]
    assert json.loads((out / "data" / "holdings.json").read_text()) is None
    assert "noindex" in (out / "_headers").read_text() and "Disallow: /" in (out / "robots.txt").read_text()
    assert any(f.startswith("reports/") and f.endswith(".md") for f in files)
    assert not (out / "data" / "mail.json").exists(), "the mailing list is never published"


def test_site_without_portfolio_leaves_out_your_money(cfg, bundle, headlines, tmp_path, monkeypatch):
    import etf_research.portfolio as portfolio
    monkeypatch.setattr(portfolio, "full_check", lambda cfg, llm, h, prices: {"report": {"total": 1000.0}})
    h = Holdings([Position("QQQ", value=1000.0)])
    save_holdings(cfg.base_dir, h)
    make_report(cfg, bundle, headlines, holdings=h)
    out = tmp_path / "site"
    build_site(cfg, out, portfolio=False)
    latest = json.loads((out / "data" / "latest.json").read_text())
    assert latest["portfolio"] is None and latest["outlook"] is None
    assert all(p["fit"] is None for p in latest["picks"])
    assert json.loads((out / "data" / "holdings.json").read_text()) is None
    assert json.loads((out / "data" / "plan.json").read_text())["compare"] is None
    assert not (out / "reports").exists() or not any((out / "reports").iterdir())


def test_page_static_mode_hides_server_controls():
    from importlib import resources
    page = resources.files("etf_research").joinpath("web/index.html").read_text(encoding="utf-8")
    assert "body.static #run" in page and "body.static #mail" in page
    assert 'fetch(`data/${name}.json`' in page
