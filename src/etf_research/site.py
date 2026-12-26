"""A read-only copy of the dashboard as plain files, for hosting where there's no app running (for example
Cloudflare Pages, rebuilt after each GitHub Actions run).

The page is the normal dashboard in static mode: it reads data/*.json instead of the app's API and hides the
controls that need a server. With your holdings it shows dollar amounts, so host it behind a login.
"""
from __future__ import annotations

import json
import shutil
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Any

from .config import Config

STATIC_FLAG = "<script>window.DP_STATIC = true;</script>\n"
HEADERS = """/*
  X-Robots-Tag: noindex, nofollow
  Cache-Control: no-store
  X-Frame-Options: DENY
  X-Content-Type-Options: nosniff
  Referrer-Policy: no-referrer
"""


def _write(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")


def build_site(cfg: Config, out: Path, portfolio: bool = True) -> list[str]:
    """Write the dashboard to `out`. Without portfolio, holdings, plan comparison and forecast are left out.
    Returns the files written."""
    from .app import Engine
    from .briefing import load_briefing
    from .holdings import load_holdings
    from .portfolio import load_overlap

    e = Engine(cfg)
    out = Path(out)
    (out / "data").mkdir(parents=True, exist_ok=True)
    page = resources.files("etf_research").joinpath("web/index.html").read_text(encoding="utf-8")
    anchor = '<script>\n"use strict";'
    if anchor not in page:
        raise RuntimeError("dashboard page layout changed: can't mark it read-only")
    (out / "index.html").write_text(page.replace(anchor, STATIC_FLAG + anchor, 1), encoding="utf-8")

    latest = e.latest()
    if latest and not portfolio:
        latest = {**latest, "portfolio": None, "outlook": None,
                  "picks": [{**p, "fit": None, "why_today": p.get("why_public") or p.get("why_today")}
                            for p in latest.get("picks", [])]}
    status = {**e.status(), "running": False, "error": None, "built": datetime.now().astimezone().isoformat()}
    plan = e.plan()
    if not portfolio:
        plan = {**plan, "compare": None}
    holdings = load_overlap(cfg.base_dir) if portfolio and load_holdings(cfg.base_dir) else None
    files = {"status": status, "latest": latest, "history": e.history(), "plan": plan, "holdings": holdings,
             "briefings": {ed: load_briefing(cfg, ed) for ed in ("morning", "evening")}}
    for name, data in files.items():
        _write(out / "data" / f"{name}.json", data)

    written = ["index.html"] + [f"data/{n}.json" for n in files]
    if latest:   # the report downloads linked from "Behind the scenes"
        (out / "reports").mkdir(exist_ok=True)
        for key in ("report_md", "report_json"):
            src = e.reports_dir / latest[key]
            if src.is_file() and portfolio:
                shutil.copy(src, out / "reports" / src.name)
                written.append(f"reports/{src.name}")
    (out / "_headers").write_text(HEADERS, encoding="utf-8")
    (out / "robots.txt").write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")
    return written + ["_headers", "robots.txt"]
