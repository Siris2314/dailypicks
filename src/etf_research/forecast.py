"""Where your money could go: a statistical range plus news-driven scenarios. Scenarios, not predictions.

1. Simulation: replays the portfolio's real daily moves from the past two years (keeping how its funds move
   together and how jumpy they are), re-centered on long-run average returns instead of last year's.
2. Scenarios: the scenario analyst proposes market and sector moves for the next 3 months; this module
   applies them to each holding by its exposure, so the dollar results are plain arithmetic.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from .allocation import _corr
from .overlap import SECTOR_NAMES, Profile

# Long-run yearly return assumptions used to center the simulation (not forecasts of any particular year)
LONG_RUN = {"us": 0.06, "intl": 0.065, "bonds": 0.04, "commodities": 0.03}
COMMODITY_WORDS = ("gold", "silver", "commodit", "oil", "crude", "copper", "platinum", "precious")
BOND_WORDS = ("bond", "treasury", "fixed income", "aggregate", "municipal", "tips")
SIM_DAYS, SIM_PATHS = 252, 4000
PERCENTILES = (10, 25, 50, 75, 90)


@dataclass
class Exposure:
    ticker: str
    value: float
    kind: str                     # stocks | bonds | commodities | cash
    region: str = "us"            # us | intl (stocks only)
    sectors: dict[str, float] = field(default_factory=dict)   # normalized to 1 (stocks only)


def exposure_of(ticker: str, name: str, value: float, role: str, profile: Profile | None,
                prices: pd.DataFrame | None, core: dict[str, str]) -> Exposure:
    n = (name or "").lower()
    if role == "cash":
        return Exposure(ticker, value, "cash")
    if role == "bonds":
        return Exposure(ticker, value, "bonds")
    if profile is not None and profile.sectors:
        tot = sum(profile.sectors.values()) or 1
        if role in ("us", "intl"):
            region = role
        else:
            cu, ci = _corr(prices, ticker, core["us"]), _corr(prices, ticker, core["intl"])
            region = "intl" if (ci or 0) > (cu or 0) + 0.05 else "us"
        return Exposure(ticker, value, "stocks", region, {k: v / tot for k, v in profile.sectors.items()})
    if any(w in n for w in COMMODITY_WORDS):
        return Exposure(ticker, value, "commodities")
    if any(w in n for w in BOND_WORDS):
        return Exposure(ticker, value, "bonds")
    return Exposure(ticker, value, "stocks", "us")


def plan_exposures(targets: dict[str, float], total: float, core: dict[str, str], profiles: dict[str, Profile],
                   satellite: list[Exposure]) -> list[Exposure]:
    """The target plan, in dollars: core funds at their targets, and the satellite slice shaped like the
    investor's current satellite funds (or like US stocks if there are none)."""
    out = []
    for role in ("us", "intl"):
        p = profiles.get(core[role])
        secs = {k: v / (sum(p.sectors.values()) or 1) for k, v in p.sectors.items()} if p and p.sectors else {}
        out.append(Exposure(core[role], total * targets[role] / 100, "stocks", role, secs))
    out.append(Exposure(core["bonds"], total * targets["bonds"] / 100, "bonds"))
    sat_total = sum(e.value for e in satellite)
    sat_value = total * targets["satellite"] / 100
    if sat_total > 0:
        out += [Exposure(e.ticker, sat_value * e.value / sat_total, e.kind, e.region, e.sectors) for e in satellite]
    elif sat_value:
        out.append(Exposure(core["us"], sat_value, "stocks", "us"))
    return out


# ---------------------------------------------------------------- simulation

def _proxy(e: Exposure, core: dict[str, str]) -> str:
    return core["bonds"] if e.kind == "bonds" else core["intl"] if e.region == "intl" else core["us"]


def _expected(e: Exposure, risk_free: float) -> float:
    if e.kind == "cash":
        return risk_free
    if e.kind == "stocks":
        return LONG_RUN[e.region]
    return LONG_RUN[e.kind]


def simulate(exposures: list[Exposure], prices: pd.DataFrame, core: dict[str, str], risk_free: float,
             days: int = SIM_DAYS, paths: int = SIM_PATHS, seed: int = 7) -> dict[str, Any]:
    total = sum(e.value for e in exposures)
    if total <= 0:
        return {}
    rets = {}
    for e in exposures:
        if e.kind == "cash":
            continue
        t = e.ticker if e.ticker in prices.columns and prices[e.ticker].notna().sum() > 250 else _proxy(e, core)
        if t in prices.columns:
            rets[e.ticker] = prices[t].pct_change()
    daily = pd.DataFrame(rets).iloc[-504:].dropna()
    if len(daily) < 120:
        return {}
    w = np.array([next(e.value for e in exposures if e.ticker == c) / total for c in daily.columns])
    port = daily.values @ w                                   # the portfolio's real daily moves
    mu_year = sum(e.value / total * _expected(e, risk_free) for e in exposures)
    # cash doesn't move day to day; its interest is part of the long-run average the moves are re-centered on
    port = port - port.mean() + (1 + mu_year) ** (1 / 252) - 1
    rng = np.random.default_rng(seed)
    draws = port[rng.integers(0, len(port), size=(paths, days))]
    growth = np.cumprod(1 + draws, axis=1)
    months = [0] + [round(m * days / 12) for m in range(1, 13)]
    bands = []
    for m, d in enumerate(months):
        vals = np.full(paths, 1.0) if d == 0 else growth[:, d - 1]
        bands.append({"month": m, **{f"p{p}": round(float(np.percentile(vals, p)) * total, 2) for p in PERCENTILES}})
    end = growth[:, -1]
    return {
        "bands": bands,
        "loss_chance_1y": round(float((end < 1).mean()), 3),
        "big_drop_chance_1y": round(float((growth.min(axis=1) < 0.85).mean()), 3),
        "assumed_return": round(mu_year, 4),
        "days_of_history": int(len(port)),
    }


# ---------------------------------------------------------------- scenarios

def scenario_return(e: Exposure, s: dict[str, Any]) -> float:
    """Percent change of one holding under a scenario."""
    if e.kind == "cash":
        return 0.0
    if e.kind == "bonds":
        return s["bonds_pct"]
    if e.kind == "commodities":
        return s["commodities_pct"]
    base = s["intl_stocks_pct"] if e.region == "intl" else s["us_stocks_pct"]
    tilts = {t["sector"]: t["tilt_pct"] for t in s.get("sector_tilts", [])}
    return base + sum(w * tilts.get(k, 0.0) for k, w in e.sectors.items())


def apply_scenario(exposures: list[Exposure], s: dict[str, Any]) -> dict[str, Any]:
    total = sum(e.value for e in exposures)
    contrib = [(e.ticker, e.value * scenario_return(e, s) / 100) for e in exposures]
    change = sum(c for _, c in contrib)
    drivers = sorted(contrib, key=lambda x: -abs(x[1]))[:3]
    return {"ret_pct": round(change / total * 100, 2) if total else 0.0, "change": round(change, 2),
            "value_after": round(total + change, 2),
            "drivers": [{"ticker": t, "change": round(c, 2)} for t, c in drivers if abs(c) >= 0.5]}


def normalize_odds(scenarios: list[dict[str, Any]]) -> None:
    tot = sum(max(1, s["odds_pct"]) for s in scenarios)
    for s in scenarios:
        s["odds_pct"] = round(max(1, s["odds_pct"]) / tot * 100)


def portfolio_makeup(exposures: list[Exposure]) -> dict[str, Any]:
    """Shares of the money by asset type, region and sector, for the scenario analyst to read."""
    total = sum(e.value for e in exposures) or 1
    kinds: dict[str, float] = {}
    sectors: dict[str, float] = {}
    for e in exposures:
        key = f"{'US' if e.region == 'us' else 'international'} stocks" if e.kind == "stocks" else e.kind
        kinds[key] = kinds.get(key, 0) + e.value / total
        for k, w in e.sectors.items():
            sectors[k] = sectors.get(k, 0) + e.value / total * w
    return {"kinds": {k: round(v * 100, 1) for k, v in sorted(kinds.items(), key=lambda x: -x[1])},
            "sectors": {SECTOR_NAMES.get(k, k): round(v * 100, 1)
                        for k, v in sorted(sectors.items(), key=lambda x: -x[1]) if v >= 0.01}}


def to_dicts(exposures: list[Exposure]) -> list[dict[str, Any]]:
    return [asdict(e) for e in exposures]
