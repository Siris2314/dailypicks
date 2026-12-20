"""Overlap finder: where your funds duplicate each other, and what you really own underneath.

Three signals, all computed in code:
- shared top holdings (Yahoo lists each fund's 10 largest positions, so this is a lower bound)
- sector similarity (the full sector breakdown of each fund)
- price correlation over the past year (covers everything inside the funds)
"""
from __future__ import annotations

import logging
import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .data.cache import DiskCache
from .holdings import Holdings

log = logging.getLogger(__name__)

SECTOR_NAMES = {
    "technology": "Technology", "financial_services": "Financials", "healthcare": "Health care",
    "consumer_cyclical": "Consumer discretionary", "consumer_defensive": "Consumer staples",
    "communication_services": "Communication", "industrials": "Industrials", "energy": "Energy",
    "utilities": "Utilities", "realestate": "Real estate", "basic_materials": "Materials",
}

NEAR_DUP_CORR, NEAR_DUP_SECTOR = 0.97, 0.90
HEAVY_CORR, HEAVY_SECTOR, HEAVY_TOP = 0.85, 0.80, 0.20
STOCK_MED, STOCK_HIGH = 0.05, 0.10
SECTOR_MED, SECTOR_HIGH = 0.35, 0.50


@dataclass
class Profile:
    ticker: str
    kind: str                      # fund | stock | bond_or_other
    top: dict[str, float] = field(default_factory=dict)        # constituent -> weight (0-1)
    top_names: dict[str, str] = field(default_factory=dict)
    sectors: dict[str, float] = field(default_factory=dict)    # sector key -> weight (0-1)


def _sector_key(s: str) -> str:
    k = s.strip().lower().replace(" ", "_")
    return "realestate" if k == "real_estate" else k


def fetch_profile(ticker: str) -> Profile:
    import yfinance as yf

    from .data.certs import yf_session

    t = yf.Ticker(ticker, session=yf_session())
    try:
        fd = t.funds_data
        top = fd.top_holdings
        sectors = {k: float(v) for k, v in (fd.sector_weightings or {}).items() if v}
        if len(top) or sectors:
            col = top.columns[-1]
            return Profile(ticker, "fund", top={str(i): float(top.loc[i, col]) for i in top.index},
                           top_names={str(i): str(top.loc[i, "Name"]) for i in top.index if "Name" in top.columns},
                           sectors=sectors)
        return Profile(ticker, "bond_or_other")
    except Exception:
        pass
    try:  # an individual stock: it is its own only holding
        info = t.info or {}
        sector = info.get("sector")
        return Profile(ticker, "stock", top={ticker: 1.0}, top_names={ticker: info.get("shortName") or ticker},
                       sectors={_sector_key(sector): 1.0} if sector else {})
    except Exception as exc:
        log.warning("no profile for %s: %s", ticker, exc)
        return Profile(ticker, "bond_or_other")


def fetch_profiles(tickers: list[str], cache: DiskCache) -> dict[str, Profile]:
    def one(t):
        return t, cache.get_or_set(f"profile:{t}", lambda: fetch_profile(t))
    with ThreadPoolExecutor(max_workers=6) as pool:
        return dict(pool.map(one, tickers))


# ---------------------------------------------------------------- analysis

@dataclass
class Pair:
    a: str
    b: str
    corr: float | None
    sector_similarity: float | None
    top_overlap: float          # sum of min weights over shared top holdings (lower bound)
    shared: list[str]
    verdict: str                # near_duplicate | heavy | ok


@dataclass
class Finding:
    severity: str               # high | medium | low
    kind: str                   # duplicate | overlap | stock | sector
    title: str
    detail: str
    tickers: list[str]


@dataclass
class OverlapReport:
    total: float
    invested: float             # excluding cash
    cash: float
    weights: dict[str, float]   # ticker -> share of invested money
    pairs: list[Pair]
    stocks: list[dict]          # look-through: {ticker, name, value, pct, via: [fund tickers]}
    sectors: list[dict]         # {sector, name, value, pct}
    coverage: float             # share of invested money whose sectors are known
    findings: list[Finding]
    roles: dict[str, str] = field(default_factory=dict)   # ticker -> us / intl / bonds / satellite


def _corr(prices: pd.DataFrame, a: str, b: str) -> float | None:
    if a not in prices.columns or b not in prices.columns:
        return None
    r = np.log(prices[[a, b]] / prices[[a, b]].shift(1)).iloc[-252:].dropna()
    return float(r[a].corr(r[b])) if len(r) > 60 else None


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def _usd(x: float) -> str:
    return f"${x:,.0f}"


def analyze(h: Holdings, profiles: dict[str, Profile], prices: pd.DataFrame) -> OverlapReport:
    cash = sum(p.value or 0 for p in h.positions if p.cash)
    vals = {p.ticker: p.value or 0.0 for p in h.positions if not p.cash and (p.value or 0) > 0}
    invested = sum(vals.values())
    total = invested + cash
    weights = {t: v / invested for t, v in vals.items()} if invested else {}
    findings: list[Finding] = []

    # 1. pairs of funds that duplicate each other
    pairs: list[Pair] = []
    held = sorted(vals, key=lambda t: -vals[t])
    for i, a in enumerate(held):
        for b in held[i + 1:]:
            pa, pb = profiles.get(a), profiles.get(b)
            if not pa or not pb or "bond_or_other" in (pa.kind, pb.kind):
                continue
            shared = sorted(set(pa.top) & set(pb.top), key=lambda s: -(pa.top[s] + pb.top[s]))
            top_ov = sum(min(pa.top[s], pb.top[s]) for s in shared)
            sec = (sum(min(pa.sectors.get(k, 0), pb.sectors.get(k, 0)) for k in set(pa.sectors) | set(pb.sectors))
                   if pa.sectors and pb.sectors else None)
            c = _corr(prices, a, b)
            if c is not None and (c >= NEAR_DUP_CORR or (c >= 0.93 and (sec or 0) >= NEAR_DUP_SECTOR)):
                verdict = "near_duplicate"
            elif c is not None and c >= HEAVY_CORR and (top_ov >= HEAVY_TOP or (sec or 0) >= HEAVY_SECTOR):
                verdict = "heavy"
            else:
                verdict = "ok"
            pairs.append(Pair(a, b, c, sec, top_ov, shared, verdict))
    for p in pairs:
        together = vals[p.a] + vals[p.b]
        shared_txt = (f" Both have {', '.join(p.shared[:4])} among their 10 largest holdings." if p.shared else "")
        if p.verdict == "near_duplicate":
            findings.append(Finding(
                "high", "duplicate", f"{p.a} and {p.b} are nearly the same investment",
                f"Their prices moved together almost perfectly over the past year (correlation {p.corr:.2f})"
                + (f" and {_pct(p.sector_similarity)} of their sector mix matches." if p.sector_similarity else ".")
                + shared_txt + f" Owning both ({_usd(together)}, {_pct(together / invested)} of your invested money) "
                  "adds paperwork and possibly fees without adding diversification.", [p.a, p.b]))
        elif p.verdict == "heavy":
            findings.append(Finding(
                "medium", "overlap", f"{p.a} and {p.b} overlap heavily",
                f"They move closely together (correlation {p.corr:.2f})"
                + (f", share {_pct(p.sector_similarity)} of their sector mix" if p.sector_similarity else "")
                + f", and at least {_pct(p.top_overlap)} of each is the same companies." + shared_txt
                + " They're less diversified as a pair than they look.", [p.a, p.b]))

    # 2. look-through: the companies you own through your funds
    exposure: dict[str, float] = {}
    via: dict[str, list[str]] = {}
    names: dict[str, str] = {}
    for t, v in vals.items():
        pr = profiles.get(t)
        if not pr:
            continue
        for s, w in pr.top.items():
            exposure[s] = exposure.get(s, 0) + v * w
            via.setdefault(s, []).append(t)
            names.setdefault(s, pr.top_names.get(s, s))
    stocks = sorted(({"ticker": s, "name": names[s], "value": round(x, 2), "pct": x / invested if invested else 0,
                      "via": via[s]} for s, x in exposure.items()), key=lambda d: -d["value"])
    def _and(xs: list[str]) -> str:
        return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]

    for s in stocks:
        if s["pct"] >= STOCK_MED and len(s["via"]) >= 2:
            funds = [t for t in s["via"] if t != s["ticker"]]
            how = (f"You own {s['name']} directly and through {_and(funds)}" if s["ticker"] in s["via"]
                   else f"{_and(funds)} all hold {s['name']} ({s['ticker']})")
            findings.append(Finding(
                "high" if s["pct"] >= STOCK_HIGH else "medium", "stock",
                f"{s['name']} shows up in {len(s['via'])} of your holdings",
                f"{how}. Altogether at least {_usd(s['value'])} ({_pct(s['pct'])} of your invested money) rides "
                "on this one company.", s["via"]))
        elif s["pct"] >= STOCK_HIGH:
            findings.append(Finding(
                "medium", "stock", f"{_pct(s['pct'])} of your money is in {s['name']}",
                f"One company is a large share of your portfolio ({_usd(s['value'])}).", s["via"]))

    # 3. sectors
    sec_val: dict[str, float] = {}
    known = 0.0
    for t, v in vals.items():
        pr = profiles.get(t)
        if pr and pr.sectors:
            known += v
            tot = sum(pr.sectors.values()) or 1
            for k, w in pr.sectors.items():
                sec_val[k] = sec_val.get(k, 0) + v * w / tot
    sectors = sorted(({"sector": k, "name": SECTOR_NAMES.get(k, k.replace("_", " ").title()), "value": round(x, 2),
                       "pct": x / known if known else 0} for k, x in sec_val.items()), key=lambda d: -d["value"])
    for s in sectors:
        if s["pct"] >= SECTOR_MED:
            findings.append(Finding(
                "high" if s["pct"] >= SECTOR_HIGH else "medium", "sector",
                f"{_pct(s['pct'])} of your stock money is in {s['name'].lower()}",
                f"Across all your funds, {s['name'].lower()} adds up to {_usd(s['value'])}. The whole US market "
                "is spread across 11 sectors, so a share this large makes your results depend heavily on one "
                "industry.", [t for t in vals if profiles.get(t) and profiles[t].sectors.get(s["sector"], 0) >= 0.2]))

    order = {"high": 0, "medium": 1, "low": 2}
    findings.sort(key=lambda f: order[f.severity])
    return OverlapReport(total=total, invested=invested, cash=cash, weights=weights, pairs=pairs,
                         stocks=stocks[:15], sectors=sectors, coverage=known / invested if invested else 0,
                         findings=findings)


def duplicates_of_holdings(candidates: list[str], held: list[str], prices: pd.DataFrame,
                           threshold: float = NEAR_DUP_CORR) -> dict[str, str]:
    """Candidate picks that move almost exactly like something already owned: {candidate: held ticker}."""
    out = {}
    for c in candidates:
        for h in held:
            if c == h:   # adding to a fund you already own is fine
                continue
            r = _corr(prices, c, h)
            if r is not None and r >= threshold and not math.isnan(r):
                out[c] = h
                break
    return out
