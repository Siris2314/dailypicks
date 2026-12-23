"""PDF export: browser discovery, the headless print command, the API endpoint and the print view."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from etf_research import pdf
from etf_research.pdf import PdfError, clean_sections, print_path, render_pdf

from .test_app import call, server  # noqa: F401  (fixture)

FAKE_PDF = b"%PDF-1.7\n" + b"x" * 2000


def fake_browser(monkeypatch, outputs):
    """Each call writes outputs.pop(0) (bytes, or None for nothing) where the browser was told to print."""
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        out = next(a.split("=", 1)[1] for a in cmd if a.startswith("--print-to-pdf="))
        data = outputs.pop(0)
        if data is not None:
            Path(out).write_bytes(data)
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(pdf.subprocess, "run", run)
    return calls


def test_render_uses_a_throwaway_profile_and_checks_the_result(monkeypatch):
    calls = fake_browser(monkeypatch, [FAKE_PDF])
    assert render_pdf("http://127.0.0.1:1/?print=1", "edge.exe") == FAKE_PDF
    cmd = calls[0]
    assert cmd[0] == "edge.exe" and "--headless=new" in cmd and cmd[-1] == "http://127.0.0.1:1/?print=1"
    profile = next(a for a in cmd if a.startswith("--user-data-dir="))
    assert "dailypicks-pdf-" in profile, "never the profile you browse with"


def test_falls_back_to_the_older_headless_mode(monkeypatch):
    calls = fake_browser(monkeypatch, [None, FAKE_PDF])
    assert render_pdf("http://x/", "chrome") == FAKE_PDF
    assert "--headless" in calls[1] and "--headless=new" not in calls[1]


def test_no_pdf_is_an_error(monkeypatch):
    fake_browser(monkeypatch, [b"<html>not a pdf" + b" " * 2000, None])
    with pytest.raises(PdfError):
        render_pdf("http://x/", "chrome")


def test_sections_are_validated():
    assert clean_sections(None) == ["news", "market"], "your portfolio is opt-in"
    assert clean_sections(["portfolio", "news"]) == ["news", "portfolio"]
    with pytest.raises(ValueError):
        clean_sections(["news", "../etc"])
    assert print_path(["news"]) == "/?print=1&sections=news"


def test_configured_browser_must_exist(tmp_path):
    exe = tmp_path / "browser.exe"
    assert pdf.find_browser(str(exe)) is None
    exe.write_text("")
    assert pdf.find_browser(str(exe)) == str(exe)


def test_export_endpoint(server, monkeypatch):  # noqa: F811
    engine, url = server
    code, _ = call(url + "/api/export", {"sections": ["news"]})
    assert code == 403, "needs the app's header"
    code, body = call(url + "/api/export", {"sections": ["secrets"]}, {"X-ETF-App": "1"})
    assert code == 400
    monkeypatch.setattr(pdf, "find_browser", lambda configured="": None)
    code, body = call(url + "/api/export", {"sections": ["news"]}, {"X-ETF-App": "1"})
    assert code == 501 and json.loads(body)["fallback"] == "/?print=1&sections=news&dialog=1"
    seen = []
    monkeypatch.setattr(pdf, "find_browser", lambda configured="": "edge.exe")
    monkeypatch.setattr(pdf, "render_pdf", lambda u, b, timeout=90: seen.append(u) or FAKE_PDF)
    code, body = call(url + "/api/export", {"sections": ["news", "portfolio"]}, {"X-ETF-App": "1"})
    assert code == 200 and body == FAKE_PDF
    assert seen[0].startswith("http://127.0.0.1:") and seen[0].endswith("/?print=1&sections=news,portfolio")


def test_page_has_the_print_view_and_export_dialog(server):  # noqa: F811
    _, url = server
    _, body = call(url + "/")
    html = body.decode()
    assert 'id="export"' in html and 'id="export-dlg"' in html and "body.print" in html
    assert '<input type="checkbox" name="portfolio">' in html, "portfolio is unticked by default"
