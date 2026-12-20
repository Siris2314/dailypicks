"""Every day's picks with their entry prices, and how they've done since. Stored in picks_history.json."""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

HISTORY_FILE = "picks_history.json"


def history_path(base_dir: Path) -> Path:
    return Path(base_dir) / HISTORY_FILE


def load_history(base_dir: Path) -> dict[str, Any]:
    p = history_path(base_dir)
    if not p.exists():
        return {"picks": [], "last_run": None}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"picks": [], "last_run": None}
    data.setdefault("picks", [])
    data.setdefault("last_run", None)
    return data


def save_history(base_dir: Path, history: dict[str, Any]) -> None:
    p = history_path(base_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(history, indent=2, default=str), encoding="utf-8")
    tmp.replace(p)


def record_picks(history: dict[str, Any], day: date, as_of: str, picks: list[dict[str, Any]],
                 spy_price: float | None, report: str) -> dict[str, Any]:
    """Store today's picks, replacing any earlier run from the same day (the latest run is the one that counts)."""
    today = day.isoformat()
    kept = [p for p in history["picks"] if p["date"] != today]
    for p in picks:
        kept.append({"date": today, "as_of": as_of, "ticker": p["ticker"], "price": p["price"],
                     "spy_price": spy_price, "headline": p["headline"], "conviction": p["conviction"],
                     "horizon": p["horizon"], "basis": p.get("basis", "news")})
    return {"picks": kept, "last_run": {"date": today, "as_of": as_of, "report": report}}


def recent_tickers(history: dict[str, Any], before: date, days: int = 5) -> list[str]:
    out = []
    for p in sorted(history["picks"], key=lambda x: x["date"], reverse=True):
        if p["date"] < before.isoformat() and p["ticker"] not in out:
            out.append(p["ticker"])
    return out[:days * 2]


@dataclass
class TrackRow:
    date: str
    ticker: str
    headline: str
    price: float
    now: float | None
    ret: float | None          # since the pick, fraction
    spy_ret: float | None      # S&P 500 (SPY) over the same period
    beat: bool | None


def track_record(history: dict[str, Any], prices_now: dict[str, float], spy_now: float | None,
                 today: date, as_of: str | None = None) -> tuple[list[TrackRow], dict[str, Any]]:
    """Return since each pick vs. the S&P 500 over the same period, newest first. A pick counts once there has
    been at least one trading day since it was made (prices as of a later date); until then it's pending."""
    rows: list[TrackRow] = []
    pending = 0
    for p in sorted(history["picks"], key=lambda x: x["date"], reverse=True):
        if p["date"] >= today.isoformat():
            continue
        if as_of and p.get("as_of") and p["as_of"] >= as_of:
            pending += 1
            continue
        now = prices_now.get(p["ticker"])
        ret = now / p["price"] - 1 if now and p.get("price") else None
        spy = spy_now / p["spy_price"] - 1 if spy_now and p.get("spy_price") else None
        beat = None if ret is None or spy is None else ret > spy
        rows.append(TrackRow(p["date"], p["ticker"], p.get("headline", ""), p["price"], now, ret, spy, beat))
    scored = [r for r in rows if r.ret is not None and r.spy_ret is not None]
    summary: dict[str, Any] = {"count": len(scored), "pending": pending}
    if scored:
        summary.update(
            avg_ret=sum(r.ret for r in scored) / len(scored),
            avg_spy=sum(r.spy_ret for r in scored) / len(scored),
            beat_rate=sum(1 for r in scored if r.beat) / len(scored),
        )
    return rows, summary


def clean(v):
    return None if isinstance(v, float) and (math.isnan(v) or math.isinf(v)) else v
