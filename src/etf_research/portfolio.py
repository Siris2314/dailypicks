"""Glue for your holdings: prices, fund profiles, the overlap report, and the overlap agent's review."""
from __future__ import annotations

import json
import logging
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pandas as pd

from .agents.overlap import OverlapAnalyst
from .allocation import role_of
from .config import Config
from .data.cache import DiskCache
from .data.market import fetch_market_data
from .holdings import Holdings, fill_values
from .llm import LLM, LLMError
from .overlap import OverlapReport, analyze, fetch_profiles
from .schemas import OverlapReview

log = logging.getLogger(__name__)
OVERLAP_FILE = "overlap.json"
PROFILE_TTL_HOURS = 24 * 7   # what's inside a fund changes slowly


def holdings_table(h: Holdings, total: float, amounts: bool = True) -> str:
    """The holdings for an agent. Without amounts (an online AI service), only each one's share is shown."""
    lines = ["ticker | name | value | share of total" if amounts else "ticker | name | share of total"]
    for p in sorted(h.positions, key=lambda p: -(p.value or 0)):
        share = (p.value or 0) / total * 100 if total else 0
        name = f"{(p.name or '')[:40]}{' (cash)' if p.cash else ''}"
        lines.append(f"{p.ticker} | {name} | ${p.value or 0:,.0f} | {share:.1f}%" if amounts
                     else f"{p.ticker} | {name} | {share:.1f}%")
    return "\n".join(lines)


def overlap_report(cfg: Config, h: Holdings, prices: pd.DataFrame | None = None) -> tuple[OverlapReport, list[str]]:
    """Price the holdings, look inside each fund and compute the overlap report. Returns (report, notes)."""
    cache = DiskCache(cfg.path(cfg.data.cache_dir), cfg.data.cache_ttl_hours)
    notes: list[str] = []
    tickers = h.tickers
    core = list(cfg.plan.core.values())
    if prices is None or any(t not in prices.columns for t in tickers + core):
        prices = fetch_market_data(tickers + core + ["SPY"], cfg.data.history_period, cache).prices
    last = {t: float(prices[t].dropna().iloc[-1]) for t in tickers if t in prices.columns and prices[t].notna().any()}
    missing = fill_values(h, last)
    if missing:
        notes.append(f"No price found for {', '.join(missing)}; enter their dollar value instead.")
    profiles = fetch_profiles(tickers, DiskCache(cfg.path(cfg.data.cache_dir), PROFILE_TTL_HOURS))
    unknown = [t for t, p in profiles.items() if p.kind == "bond_or_other"]
    if unknown:
        notes.append(f"No holdings data for {', '.join(unknown)} (usually bond or money funds); they're counted "
                     "in your total but left out of the stock overlap checks.")
    report = analyze(h, profiles, prices)
    report.roles = {p.ticker: role_of(p.ticker, p.name, cfg.plan.core, prices,
                                      is_bond_fund=profiles.get(p.ticker) is not None
                                      and profiles[p.ticker].kind == "bond_or_other")
                    for p in h.positions if not p.cash}
    return report, notes


def review(llm: LLM, report: OverlapReport, h: Holdings) -> OverlapReview:
    amounts = getattr(llm, "local", True)
    return OverlapAnalyst(llm).run(report, holdings_table(h, report.total, amounts), amounts=amounts)


def save_overlap(base_dir: Path, report: OverlapReport, notes: list[str], h: Holdings,
                 advice: OverlapReview | None = None) -> dict[str, Any]:
    data = {
        "holdings": [{**asdict(p), "role": "cash" if p.cash else report.roles.get(p.ticker, "satellite")}
                     for p in sorted(h.positions, key=lambda p: -(p.value or 0))],
        "imported": h.imported, "source": h.source,
        "report": asdict(report), "notes": notes,
        "review": advice.model_dump() if advice else None,
    }
    p = Path(base_dir) / OVERLAP_FILE
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    tmp.replace(p)
    return data


def load_overlap(base_dir: Path) -> dict[str, Any] | None:
    p = Path(base_dir) / OVERLAP_FILE
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except (OSError, ValueError):
        return None


def full_check(cfg: Config, llm: LLM | None, h: Holdings, prices: pd.DataFrame | None = None) -> dict[str, Any]:
    """Report + (if a model is available) the agent's review, saved for the dashboard."""
    report, notes = overlap_report(cfg, h, prices)
    advice = None
    if llm is not None and report.weights:
        try:
            advice = review(llm, report, h)
        except LLMError as exc:
            log.warning("%s", exc)
            notes.append(f"The overlap analyst failed ({exc}); the findings above are from the numbers only.")
    return save_overlap(cfg.base_dir, report, notes, h, advice)
