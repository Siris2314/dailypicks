"""Export the dashboard as a PDF for sharing.

The dashboard has a print view (`/?print=1&sections=...`): light colors, no buttons, every section fully
expanded. A Chromium-based browser that is already installed (Edge on Windows, Chrome, Chromium or Brave)
renders it headlessly to a PDF with the same charts and clickable source links. Nothing is uploaded anywhere.
"""
from __future__ import annotations

import logging
import os
import platform
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

log = logging.getLogger(__name__)

# what can go in an export besides today's picks (always included)
SECTIONS = {"news": "The news briefing", "market": "Market themes and track record",
            "portfolio": "Your plan, holdings and forecast (shows dollar amounts)"}
DEFAULT_SECTIONS = ["news", "market"]   # your portfolio is opt-in: the point is sharing


class PdfError(RuntimeError):
    pass


def _candidates() -> list[str]:
    system = platform.system()
    if system == "Windows":
        roots = [os.environ.get(k, "") for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
        rel = [r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe",
               r"BraveSoftware\Brave-Browser\Application\brave.exe", r"Chromium\Application\chrome.exe"]
        return [str(Path(r) / p) for p in rel for r in roots if r]
    if system == "Darwin":
        return ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                "/Applications/Chromium.app/Contents/MacOS/Chromium",
                "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"]
    names = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge",
             "microsoft-edge-stable", "brave-browser"]
    return [p for p in (shutil.which(n) for n in names) if p]


def find_browser(configured: str = "") -> str | None:
    """The browser to print with: [app] pdf_browser if set, otherwise the first one installed."""
    if configured:
        return configured if Path(configured).is_file() or shutil.which(configured) else None
    return next((p for p in _candidates() if Path(p).is_file()), None)


def clean_sections(sections) -> list[str]:
    if sections is None:
        return list(DEFAULT_SECTIONS)
    if not isinstance(sections, list) or any(s not in SECTIONS for s in sections):
        raise ValueError(f"sections must be a list of: {', '.join(SECTIONS)}")
    return [s for s in SECTIONS if s in sections]


def print_path(sections: list[str]) -> str:
    return f"/?print=1&sections={','.join(clean_sections(sections))}"


def render_pdf(url: str, browser: str, timeout: float = 90) -> bytes:
    """Print a page to PDF with a headless browser. Uses a throwaway browser profile, so it never touches
    (or waits on) the one you browse with."""
    with tempfile.TemporaryDirectory(prefix="dailypicks-pdf-", ignore_cleanup_errors=True) as d:
        out = Path(d) / "report.pdf"
        last = ""
        for mode in ("--headless=new", "--headless"):   # the older mode is a fallback for older browsers
            cmd = [browser, mode, "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                   "--disable-extensions", "--hide-scrollbars", f"--user-data-dir={Path(d) / 'profile'}",
                   "--no-pdf-header-footer", "--print-to-pdf-no-header", "--virtual-time-budget=15000",
                   "--run-all-compositor-stages-before-draw", f"--print-to-pdf={out}", url]
            if platform.system() == "Linux" and hasattr(os, "geteuid") and os.geteuid() == 0:
                cmd.insert(2, "--no-sandbox")     # Chrome refuses to run as root with its sandbox
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout / 2,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                last = (r.stderr or r.stdout or "").strip()[-300:]
            except subprocess.TimeoutExpired:
                last = f"{Path(browser).name} took too long"
            except OSError as exc:
                raise PdfError(f"Couldn't start {browser}: {exc}") from exc
            if out.is_file() and out.stat().st_size > 1000:
                data = out.read_bytes()
                if data.startswith(b"%PDF"):
                    return data
            log.warning("PDF export with %s %s produced no PDF: %s", Path(browser).name, mode, last)
        raise PdfError(f"{Path(browser).name} didn't produce a PDF ({last or 'no output'}).")


def export_standalone(cfg, sections: list[str] | None = None) -> bytes:
    """For the command line: serve the dashboard on a temporary local port just long enough to print it."""
    from http.server import ThreadingHTTPServer

    from .app import Engine, make_handler

    browser = find_browser(cfg.app.pdf_browser)
    if browser is None:
        raise PdfError("No Chrome, Edge, Chromium or Brave browser found; set [app] pdf_browser in config.toml.")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), None)
    port = srv.server_address[1]
    srv.RequestHandlerClass = make_handler(Engine(cfg), port)
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        return render_pdf(f"http://127.0.0.1:{port}{print_path(clean_sections(sections))}", browser)
    finally:
        srv.shutdown()
        srv.server_close()
