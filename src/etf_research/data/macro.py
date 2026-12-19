"""Macro indicators: FRED (no API key needed) and market gauges from Yahoo Finance."""
from __future__ import annotations

import io
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta

import pandas as pd
import requests

from .cache import DiskCache
from .certs import ca_bundle

log = logging.getLogger(__name__)

FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv"

# id -> (label, unit, transform). transform "level" = show value; "yoy" = year-over-year % change of an index.
FRED_SERIES: dict[str, tuple[str, str, str]] = {
    "DFF": ("Fed funds rate (effective)", "%", "level"),
    "DGS3MO": ("3-month Treasury yield", "%", "level"),
    "DGS2": ("2-year Treasury yield", "%", "level"),
    "DGS10": ("10-year Treasury yield", "%", "level"),
    "T10Y2Y": ("10y minus 2y yield spread", "pp", "level"),
    "T10YIE": ("10-year breakeven inflation", "%", "level"),
    "CPIAUCSL": ("CPI inflation (YoY)", "%", "yoy"),
    "PCEPILFE": ("Core PCE inflation (YoY)", "%", "yoy"),
    "UNRATE": ("Unemployment rate", "%", "level"),
    "ICSA": ("Initial jobless claims (weekly)", "k", "level"),
    "BAMLH0A0HYM2": ("High-yield credit spread (OAS)", "%", "level"),
}

# Yahoo symbols -> label
MARKET_GAUGES: dict[str, str] = {
    "^IRX": "13-week T-bill yield (%)",
    "^TNX": "10-year Treasury yield (%)",
    "^VIX": "VIX volatility index",
    "DX-Y.NYB": "US dollar index (DXY)",
    "CL=F": "WTI crude oil ($/bbl)",
    "HG=F": "Copper ($/lb)",
}


@dataclass
class Indicator:
    name: str
    unit: str
    value: float | None
    as_of: str
    chg_1m: float | None = None
    chg_3m: float | None = None
    chg_12m: float | None = None
    pct_changes: bool = False   # True: changes are % moves (prices); False: changes in the indicator's unit


@dataclass
class MacroSnapshot:
    indicators: list[Indicator] = field(default_factory=list)
    signals: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def get(self, name: str) -> Indicator | None:
        return next((i for i in self.indicators if i.name == name), None)

    @property
    def risk_free_rate(self) -> float:
        """Annual risk-free rate as a fraction (3-month T-bill from FRED, else Yahoo's 13-week T-bill, else fed funds)."""
        for name in ("3-month Treasury yield", "13-week T-bill yield (%)", "Fed funds rate (effective)"):
            ind = self.get(name)
            if ind and ind.value is not None:
                return ind.value / 100
        return 0.0

    def to_table(self) -> str:
        lines = ["indicator | latest | as of | chg 1m | chg 3m | chg 12m"]
        for i in self.indicators:
            def fmt(v):
                if v is None:
                    return "n/a"
                return f"{v:+.1f}%" if i.pct_changes else f"{v:+.2f}"
            val = "n/a" if i.value is None else f"{i.value:,.2f}{'' if i.unit in ('', '$') else ' ' + i.unit}"
            lines.append(f"{i.name} | {val} | {i.as_of} | {fmt(i.chg_1m)} | {fmt(i.chg_3m)} | {fmt(i.chg_12m)}")
        return "\n".join(lines)


def _fetch_fred(series_id: str, start: date, timeout: float = 30) -> pd.Series:
    resp = requests.get(FRED_CSV, params={"id": series_id, "cosd": start.isoformat()}, timeout=timeout,
                        verify=ca_bundle())
    resp.raise_for_status()
    df = pd.read_csv(io.StringIO(resp.text), na_values=["."])
    if df.shape[1] < 2:
        raise ValueError(f"unexpected FRED response for {series_id}")
    s = pd.Series(df.iloc[:, 1].to_numpy(dtype=float), index=pd.to_datetime(df.iloc[:, 0]), name=series_id)
    return s.dropna().sort_index()


def _value_ago(s: pd.Series, days: int) -> float | None:
    target = s.index[-1] - timedelta(days=days)
    if s.index[0] > target:
        return None
    return float(s.asof(target))


def _indicator_from_series(s: pd.Series, name: str, unit: str, transform: str) -> Indicator:
    if transform == "yoy":
        # convert an index level to YoY % before computing changes
        idx = s.copy()
        yoy = []
        for ts, v in idx.items():
            prev = idx.asof(ts - timedelta(days=365)) if idx.index[0] <= ts - timedelta(days=365) else None
            yoy.append(None if prev is None or pd.isna(prev) else (v / prev - 1) * 100)
        s = pd.Series(yoy, index=idx.index, dtype=float).dropna()
    if unit == "k":
        s = s / 1000
    if s.empty:
        return Indicator(name=name, unit=unit, value=None, as_of="n/a")
    latest = float(s.iloc[-1])

    def chg(days):
        prev = _value_ago(s, days)
        return None if prev is None else latest - prev

    return Indicator(name=name, unit=unit, value=latest, as_of=s.index[-1].date().isoformat(),
                     chg_1m=chg(30), chg_3m=chg(91), chg_12m=chg(365))


def _price_indicator(s: pd.Series, name: str) -> Indicator:
    s = s.dropna()
    latest = float(s.iloc[-1])

    def pct(days):
        prev = _value_ago(s, days)
        return None if not prev else (latest / prev - 1) * 100

    return Indicator(name=name, unit="", value=latest, as_of=s.index[-1].date().isoformat(),
                     chg_1m=pct(30), chg_3m=pct(91), chg_12m=pct(365), pct_changes=True)


def build_macro_snapshot(cache: DiskCache, prices: pd.DataFrame | None = None,
                         sector_tickers: list[str] | None = None) -> MacroSnapshot:
    snap = MacroSnapshot()
    start = date.today() - timedelta(days=365 * 3 + 60)  # 12m change of a YoY needs 2y+

    def one(sid: str, timeout: float = 30):
        try:
            return sid, cache.get_or_set(f"fred:{sid}:{start}", lambda: _fetch_fred(sid, start, timeout)), None
        except Exception as exc:
            return sid, None, exc

    # FRED sometimes blocks automated requests outright; probe once with a short timeout before trying all
    probe = one("DGS10", timeout=10)
    if probe[2] is not None:
        snap.errors.append(f"Economic data from FRED was unavailable ({type(probe[2]).__name__}); "
                           "interest rates come from Yahoo instead, and inflation and jobs data are missing.")
        log.warning("FRED unavailable, skipping it: %s", probe[2])
        results = []
    else:
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(one, [s_ for s_ in FRED_SERIES if s_ != "DGS10"]))
        results.append(probe)
    by_id = {sid: (series, exc) for sid, series, exc in results}
    for sid, (label, unit, transform) in FRED_SERIES.items():  # keeps FRED_SERIES order
        if sid not in by_id:
            continue
        series, exc = by_id[sid]
        if exc is not None:
            snap.errors.append(f"FRED {sid}: {exc}")
            log.warning("FRED %s unavailable: %s", sid, exc)
        else:
            snap.indicators.append(_indicator_from_series(series, label, unit, transform))

    try:
        from .market import download_prices
        gauges = cache.get_or_set("gauges:" + ",".join(MARKET_GAUGES),
                                  lambda: download_prices(list(MARKET_GAUGES), "2y"))
        for sym, label in MARKET_GAUGES.items():
            if sym in gauges.columns and gauges[sym].notna().any():
                snap.indicators.append(_price_indicator(gauges[sym], label))
    except Exception as exc:
        snap.errors.append(f"market gauges: {exc}")
        log.warning("market gauges unavailable: %s", exc)

    snap.signals = derive_signals(snap, prices, sector_tickers or [])
    return snap


def derive_signals(snap: MacroSnapshot, prices: pd.DataFrame | None, sector_tickers: list[str]) -> list[str]:
    """Plain-language facts computed in code so the LLM doesn't have to do arithmetic."""
    out: list[str] = []
    curve = snap.get("10y minus 2y yield spread")
    if curve and curve.value is not None:
        state = "inverted" if curve.value < 0 else "positively sloped"
        out.append(f"Yield curve (10y-2y) is {state} at {curve.value:+.2f} pp.")
    ff, cpi = snap.get("Fed funds rate (effective)"), snap.get("Core PCE inflation (YoY)")
    if ff and cpi and ff.value is not None and cpi.value is not None:
        out.append(f"Real policy rate (fed funds minus core PCE) is {ff.value - cpi.value:+.2f} pp.")
    if ff and ff.chg_12m is not None:
        direction = "cut" if ff.chg_12m < -0.1 else "raised" if ff.chg_12m > 0.1 else "held roughly flat"
        out.append(f"The Fed has {direction} rates over the last 12 months ({ff.chg_12m:+.2f} pp).")
    if not snap.get("10-year Treasury yield"):  # FRED missing: describe Yahoo's rates instead
        tnx, irx = snap.get("10-year Treasury yield (%)"), snap.get("13-week T-bill yield (%)")
        if tnx and tnx.value is not None and irx and irx.value is not None:
            slope = tnx.value - irx.value
            out.append(f"10-year Treasury yield is {tnx.value:.2f}% and the 3-month T-bill pays {irx.value:.2f}% "
                       f"(the curve is {'inverted' if slope < 0 else 'positively sloped'} at {slope:+.2f} pp).")
    vix = snap.get("VIX volatility index")
    if vix and vix.value is not None:
        level = "low (complacent)" if vix.value < 15 else "normal" if vix.value < 20 else \
            "elevated" if vix.value < 30 else "high (stress)"
        out.append(f"VIX at {vix.value:.1f} is {level}.")
    hy = snap.get("High-yield credit spread (OAS)")
    if hy and hy.value is not None:
        level = "tight" if hy.value < 3.5 else "normal" if hy.value < 5 else "wide (credit stress)"
        out.append(f"High-yield credit spreads at {hy.value:.2f}% are {level}.")
    if prices is not None and "SPY" in prices.columns:
        spy = prices["SPY"].dropna()
        if len(spy) >= 200:
            sma = spy.iloc[-200:].mean()
            above = spy.iloc[-1] > sma
            out.append(f"S&P 500 (SPY) is {'above' if above else 'below'} its 200-day average "
                       f"({(spy.iloc[-1] / sma - 1) * 100:+.1f}%).")
    if prices is not None and sector_tickers:
        cols = [t for t in sector_tickers if t in prices.columns and prices[t].dropna().shape[0] >= 200]
        if cols:
            n_above = sum(prices[t].dropna().iloc[-1] > prices[t].dropna().iloc[-200:].mean() for t in cols)
            out.append(f"Breadth: {n_above} of {len(cols)} sector ETFs are above their 200-day average.")
    return out
