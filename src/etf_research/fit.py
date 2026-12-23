"""How each candidate ETF fits what you already own, so the daily picks diversify instead of piling on.

Three checks, all in code, against your whole portfolio (not one fund at a time):
- correlation of the fund's daily moves with your portfolio's over the past year
- how much of the fund's 10 largest holdings are companies you already own through your funds
- whether it leans into a sector that's already a big share of your stock money

Each fund gets a label: duplicate / overlaps (kept out of the picks), owned (adding to a fund you already have:
allowed when it's the best idea, and shown as such), partly, or diversifies. With two picks a day, at least one
must diversify.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

from .holdings import Holdings
from .overlap import NEAR_DUP_CORR, SECTOR_MED, SECTOR_NAMES, Profile, _corr

OVERLAPS_CORR, PARTLY_CORR = 0.92, 0.75      # correlation with your portfolio
OVERLAPS_TOP, PARTLY_TOP = 0.40, 0.20        # share of its top holdings you already own
OVERLAPS_LEAN, PARTLY_LEAN = 0.40, 0.20      # share of it in sectors you're already heavy in
OWNED_MIN = 0.005                            # you "own" a company at 0.5% of your invested money or more
BLOCKING = ("duplicate", "overlaps")
LABEL_TEXT = {"owned": "Add to a fund you own", "duplicate": "Duplicates a holding", "overlaps": "Overlaps",
              "partly": "Partly overlaps", "diversifies": "Diversifies"}


@dataclass
class Fit:
    ticker: str
    label: str                    # owned | duplicate | overlaps | partly | diversifies
    corr: float | None            # with your whole portfolio, past year
    closest: str | None = None    # the holding it moves most like
    closest_corr: float | None = None
    top_owned: float | None = None            # share of its top-10 weight in companies you already own
    shared: list[str] = field(default_factory=list)   # those companies' names
    leans: list[str] = field(default_factory=list)    # crowded sectors it adds to
    lean_pct: float = 0.0
    reason: str = ""
    owned_pct: float | None = None            # for a fund you own: its share of your invested money

    def short(self) -> str:
        """Compact column for the picker's table."""
        bits = [self.label]
        if self.corr is not None:
            bits.append(f"r {self.corr:.2f}")
        if self.top_owned:
            bits.append(f"{self.top_owned * 100:.0f}% owned")
        if self.leans:
            bits.append(f"adds {', '.join(self.leans).lower()}")
        return " · ".join(bits)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["label_text"] = LABEL_TEXT[self.label]
        return d


def weights_of(h: Holdings, prices: pd.DataFrame) -> dict[str, float]:
    """Share of invested money (cash excluded) in each holding."""
    vals: dict[str, float] = {}
    for p in h.positions:
        if p.cash:
            continue
        v = p.value
        if not v and p.shares and p.ticker in prices.columns and prices[p.ticker].notna().any():
            v = p.shares * float(prices[p.ticker].dropna().iloc[-1])
        if v and v > 0:
            vals[p.ticker] = vals.get(p.ticker, 0) + v
    total = sum(vals.values())
    return {t: v / total for t, v in vals.items()} if total else {}


def portfolio_returns(weights: dict[str, float], prices: pd.DataFrame, days: int = 252) -> pd.Series | None:
    cols = [t for t in weights if t in prices.columns]
    if not cols:
        return None
    r = np.log(prices[cols] / prices[cols].shift(1)).iloc[-days:]
    w = pd.Series({t: weights[t] for t in cols})
    known = r.notna().astype(float).mul(w, axis=1).sum(axis=1)
    port = r.fillna(0).mul(w, axis=1).sum(axis=1) / known.where(known > 0)
    port = port.dropna()
    return port if len(port) > 60 else None


def exposure(weights: dict[str, float], profiles: dict[str, Profile]) -> tuple[dict[str, float], dict[str, str]]:
    """Companies you own through your funds (from their top 10 lists): share of invested money, and names."""
    exp: dict[str, float] = {}
    names: dict[str, str] = {}
    for t, w in weights.items():
        pr = profiles.get(t)
        if not pr:
            continue
        for s, x in pr.top.items():
            exp[s] = exp.get(s, 0) + w * x
            names.setdefault(s, pr.top_names.get(s, s))
    return exp, names


def sector_mix(weights: dict[str, float], profiles: dict[str, Profile]) -> dict[str, float]:
    """Each sector's share of your stock money (funds with a known sector breakdown)."""
    mix: dict[str, float] = {}
    known = 0.0
    for t, w in weights.items():
        pr = profiles.get(t)
        if pr and pr.sectors:
            tot = sum(pr.sectors.values()) or 1
            known += w
            for k, x in pr.sectors.items():
                mix[k] = mix.get(k, 0) + w * x / tot
    return {k: v / known for k, v in mix.items()} if known else {}


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def _names(xs: list[str]) -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


def assess(candidates: list[str], weights: dict[str, float], prices: pd.DataFrame,
           profiles: dict[str, Profile]) -> dict[str, Fit]:
    port = portfolio_returns(weights, prices)
    exp, names = exposure(weights, profiles)
    mix = sector_mix(weights, profiles)
    crowded = {k: v for k, v in mix.items() if v >= SECTOR_MED}
    out: dict[str, Fit] = {}
    for t in candidates:
        corr = None
        if port is not None and t in prices.columns:
            r = np.log(prices[t] / prices[t].shift(1)).reindex(port.index)
            both = pd.concat([r, port], axis=1).dropna()
            if len(both) > 60:
                c = float(both.iloc[:, 0].corr(both.iloc[:, 1]))
                corr = None if math.isnan(c) else round(c, 2)
        closest, closest_corr = None, None
        for h in weights:
            if h == t:
                continue
            c = _corr(prices, t, h)
            if c is not None and not math.isnan(c) and (closest_corr is None or c > closest_corr):
                closest, closest_corr = h, round(c, 2)
        pr = profiles.get(t)
        top_owned, shared = None, []
        leans, lean_pct = [], 0.0
        if pr and pr.top and pr.kind == "fund":
            tot = sum(pr.top.values()) or 1
            owned = [s for s in pr.top if exp.get(s, 0) >= OWNED_MIN]
            top_owned = round(sum(pr.top[s] for s in owned) / tot, 2)
            shared = [pr.top_names.get(s, s) for s in sorted(owned, key=lambda s: -pr.top[s])][:4]
        if pr and pr.sectors and crowded:
            tot = sum(pr.sectors.values()) or 1
            adds = {k: pr.sectors.get(k, 0) / tot for k in crowded if pr.sectors.get(k, 0) / tot >= 0.10}
            lean_pct = round(sum(adds.values()), 2)
            leans = [SECTOR_NAMES.get(k, k) for k in sorted(adds, key=lambda k: -adds[k])]

        f = Fit(t, "diversifies", corr, closest, closest_corr, top_owned, shared, leans, lean_pct)
        heavy, some = [], []
        if corr is not None:
            if corr >= OVERLAPS_CORR:
                heavy.append(f"it moves almost in step with your portfolio (correlation {corr:.2f} over the past year)")
            elif corr >= PARTLY_CORR:
                some.append(f"it moves fairly closely with your portfolio (correlation {corr:.2f})")
        if top_owned is not None and top_owned >= PARTLY_TOP:
            msg = (f"{_pct(top_owned)} of its largest holdings are companies you already own"
                   + (f" ({_names(shared)})" if shared else ""))
            (heavy if top_owned >= OVERLAPS_TOP else some).append(msg)
        if lean_pct >= PARTLY_LEAN:
            sec = _names([s.lower() for s in leans])
            already = _names([f"{SECTOR_NAMES.get(k, k).lower()} {_pct(v)}" for k, v in crowded.items()])
            msg = f"{_pct(lean_pct)} of it is in {sec}, which is already a big part of your stock money ({already})"
            (heavy if lean_pct >= OVERLAPS_LEAN else some).append(msg)

        if t in weights:
            f.owned_pct = round(weights[t], 3)
            f.label = "owned"
            f.reason = (f"You already own it ({_pct(weights[t])} of your invested money). Buying more adds to a "
                        "position you have rather than diversifying, which is fine when it's still the best idea.")
        elif closest_corr is not None and closest_corr >= NEAR_DUP_CORR:
            f.label, f.reason = "duplicate", f"It moves almost exactly like {closest}, which you already own."
        elif heavy:
            f.label, f.reason = "overlaps", "It overlaps heavily with what you own: " + "; ".join(heavy + some) + "."
        elif some:
            f.label, f.reason = "partly", "It partly overlaps with what you own: " + "; ".join(some) + "."
        else:
            bits = []
            if corr is not None:
                bits.append(f"it moves only loosely with your portfolio (correlation {corr:.2f})" if corr >= 0.3
                            else f"it barely moves with your portfolio (correlation {corr:.2f})")
            if top_owned is not None:
                bits.append("none of its largest holdings are companies you already own" if top_owned == 0
                            else f"only {_pct(top_owned)} of its largest holdings are companies you already own")
            f.reason = ("It adds something new: " + "; ".join(bits) + ".") if bits else \
                "It adds something your portfolio doesn't have much of."
        out[t] = f
    return out


def portfolio_summary(weights: dict[str, float], profiles: dict[str, Profile]) -> str:
    """Two lines for the picker: where the investor's stock money already is."""
    mix = sector_mix(weights, profiles)
    exp, names = exposure(weights, profiles)
    secs = ", ".join(f"{SECTOR_NAMES.get(k, k)} {_pct(v)}" for k, v in sorted(mix.items(), key=lambda x: -x[1])[:5])
    cos = ", ".join(f"{names[s]} {_pct(v)}" for s, v in sorted(exp.items(), key=lambda x: -x[1])[:6])
    out = []
    if secs:
        out.append(f"Biggest sectors of their stock money: {secs}")
    if cos:
        out.append(f"Companies they own most through their funds (share of invested money): {cos}")
    return "\n".join(out)


def assess_candidates(cfg, h: Holdings, prices: pd.DataFrame, candidates: list[str]) -> tuple[dict[str, Fit], str]:
    """Fits for every candidate, plus the portfolio summary for the picker."""
    from .data.cache import DiskCache
    from .overlap import fetch_profiles
    from .portfolio import PROFILE_TTL_HOURS

    weights = weights_of(h, prices)
    if not weights:
        return {}, ""
    profiles = fetch_profiles(sorted(set(candidates) | set(weights)),
                              DiskCache(cfg.path(cfg.data.cache_dir), PROFILE_TTL_HOURS))
    return assess(candidates, weights, prices, profiles), portfolio_summary(weights, profiles)
