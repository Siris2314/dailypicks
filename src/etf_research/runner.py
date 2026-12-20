"""One daily-picks run with everything around it: history, reports. Used by the CLI and the app."""
from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Callable

from .config import Config
from .history import load_history, record_picks, save_history
from .holdings import load_holdings
from .llm import LLM
from .pipeline import DailyPicks, run_picks
from .report import write_reports

log = logging.getLogger(__name__)


def run_once(cfg: Config, llm: LLM, *, refresh: bool = False, today: date | None = None,
             progress: Callable[[str], None] = log.info) -> tuple[DailyPicks, Path, Path]:
    today = today or date.today()
    history = load_history(cfg.base_dir)
    holdings = load_holdings(cfg.base_dir)
    result = run_picks(cfg, llm, history=history, today=today, refresh=refresh, holdings=holdings,
                       progress=progress)
    md, js = write_reports(result, cfg.path(cfg.output.reports_dir))
    save_history(cfg.base_dir, record_picks(history, today, result.as_of, [asdict(p) for p in result.picks],
                                            result.spy_price, js.name))
    return result, md, js
