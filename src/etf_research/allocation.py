"""Core and satellite: a simple target mix for a hands-off investor.

Core (most of the money): three broad, cheap funds (US stocks, international stocks, bonds), split by one
risk choice. Satellite (a capped slice): everything else, which is where the daily picks belong.
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

PLAN_FILE = "plan.json"
RISKS = ("low", "medium", "high")
STOCK_SHARE = {"low": 0.50, "medium": 0.80, "high": 0.95}   # share of the core in stocks
US_SHARE_OF_STOCKS = 0.70                                     # the rest is international
CORE_ROLES = ("us", "intl", "bonds")
ROLE_NAMES = {"us": "US stocks", "intl": "International stocks", "bonds": "Bonds",
              "satellite": "Satellite (picks)", "cash": "Cash"}
SAME_AS_CORE_CORR = 0.97      # a fund that moves this closely with a core fund does the same job
ON_TARGET_PTS = 5.0           # within this many percentage points counts as on target

# Funds that do the same job as each core fund (index funds and their mutual-fund twins)
EQUIVALENTS: dict[str, set[str]] = {
    "us": {"VTI", "VTSAX", "VTSMX", "VOO", "VFIAX", "VFINX", "VV", "ITOT", "IVV", "SPY", "SPLG", "SCHB",
           "SCHX", "FSKAX", "FXAIX", "FZROX", "SWTSX", "SWPPX"},
    "intl": {"VXUS", "VTIAX", "VTMGX", "VEA", "VEU", "VFWAX", "IXUS", "IEFA", "ACWX", "SCHF", "FTIHX",
             "FZILX", "SWISX"},
    "bonds": {"BND", "VBTLX", "VBMFX", "AGG", "SCHZ", "FXNAX", "IUSB", "BNDX", "VTABX"},
}
BOND_WORDS = ("bond", "treasury", "fixed income", "aggregate", "municipal", "tips")


@dataclass
class PlanSettings:
    risk: str = "medium"
    satellite_pct: float = 15.0

    def validate(self) -> None:
        if self.risk not in RISKS:
            raise ValueError(f"risk must be one of {', '.join(RISKS)}")
        if not 0 <= self.satellite_pct <= 30:
            raise ValueError("the satellite slot must be between 0% and 30%")


def load_settings(base_dir: Path, default: PlanSettings | None = None) -> PlanSettings:
    p = Path(base_dir) / PLAN_FILE
    try:
        d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        s = PlanSettings(**{**asdict(default or PlanSettings()), **{k: v for k, v in d.items()
                                                                   if k in ("risk", "satellite_pct")}})
        s.validate()
        return s
    except (OSError, ValueError, TypeError):
        return default or PlanSettings()


def save_settings(base_dir: Path, s: PlanSettings) -> None:
    s.validate()
    p = Path(base_dir) / PLAN_FILE
    p.write_text(json.dumps(asdict(s), indent=2), encoding="utf-8")


def targets(s: PlanSettings) -> dict[str, float]:
    """Target share of the whole portfolio for each slot, in percent; adds up to 100."""
    core = 100 - s.satellite_pct
    stocks = core * STOCK_SHARE[s.risk]
    t = {"us": stocks * US_SHARE_OF_STOCKS, "intl": stocks * (1 - US_SHARE_OF_STOCKS),
         "bonds": core - stocks, "satellite": s.satellite_pct}
    return {k: round(v, 1) for k, v in t.items()}


def _corr(prices: pd.DataFrame, a: str, b: str) -> float | None:
    if prices is None or a not in prices.columns or b not in prices.columns:
        return None
    r = np.log(prices[[a, b]] / prices[[a, b]].shift(1)).iloc[-252:].dropna()
    if len(r) < 60:
        return None
    c = float(r[a].corr(r[b]))
    return None if math.isnan(c) else c


def role_of(ticker: str, name: str, core: dict[str, str], prices: pd.DataFrame | None,
            is_bond_fund: bool = False) -> str:
    """Which slot a holding fills: us / intl / bonds (core), or satellite."""
    for role in CORE_ROLES:
        if ticker == core.get(role) or ticker in EQUIVALENTS[role]:
            return role
    n = name.lower()
    if is_bond_fund and any(w in n for w in BOND_WORDS):
        return "bonds"
    for role in ("us", "intl"):
        c = _corr(prices, ticker, core[role])
        if c is not None and c >= SAME_AS_CORE_CORR:
            return role
    return "satellite"


def core_equivalents(tickers: list[str], core: dict[str, str], prices: pd.DataFrame | None) -> set[str]:
    """Which of these tickers are really core funds (so they make poor satellite picks)."""
    return {t for t in tickers if role_of(t, "", core, prices) != "satellite"}


def compare(holdings: list[dict[str, Any]], s: PlanSettings) -> dict[str, Any]:
    """Where the money is now vs the targets. holdings: [{ticker, value, role, cash}]."""
    tgt = targets(s)
    total = sum(h.get("value") or 0 for h in holdings)
    now = {k: 0.0 for k in (*CORE_ROLES, "satellite", "cash")}
    funds: dict[str, list[str]] = {k: [] for k in now}
    for h in holdings:
        role = "cash" if h.get("cash") else h.get("role") or "satellite"
        now[role] += h.get("value") or 0
        funds[role].append(h["ticker"])
    rows = []
    for role in (*CORE_ROLES, "satellite", "cash"):
        cur = now[role] / total * 100 if total else 0.0
        target = tgt.get(role, 0.0)
        diff = cur - target
        # small targets get a proportionally small tolerance: 0% of a 3.5% bond target is "under", not "on target"
        tolerance = min(ON_TARGET_PTS, max(1.0, 0.25 * target))
        status = ("on target" if abs(diff) <= tolerance else "over" if diff > 0 else "under")
        if role == "cash":
            status = "cash"
        rows.append({"role": role, "name": ROLE_NAMES[role], "target_pct": target, "now_pct": round(cur, 1),
                     "now_value": round(now[role], 2), "gap_value": round(target / 100 * total - now[role], 2),
                     "status": status, "funds": funds[role]})
    sat = next(r for r in rows if r["role"] == "satellite")
    return {"total": round(total, 2), "rows": rows, "satellite_over_cap": sat["now_pct"] > s.satellite_pct + 0.05,
            "satellite_pct_now": sat["now_pct"]}
