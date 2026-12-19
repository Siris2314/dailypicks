"""Deterministic per-ETF metrics. All the arithmetic happens here, never in the LLM."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from .data.market import FundInfo

TRADING_DAYS = 252
D1M, D3M, D6M, D12M = 21, 63, 126, 252


def _ret(s: pd.Series, n: int) -> float:
    return float(s.iloc[-1] / s.iloc[-1 - n] - 1) if len(s) > n else math.nan


def _rsi(s: pd.Series, n: int = 14) -> float:
    if len(s) <= n + 1:
        return math.nan
    d = s.diff().dropna()
    gain = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean().iloc[-1]
    loss = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean().iloc[-1]
    if loss == 0:
        return 100.0
    return float(100 - 100 / (1 + gain / loss))


def compute_metrics(prices: pd.DataFrame, info: dict[str, FundInfo], risk_free: float,
                    market: str = "SPY") -> pd.DataFrame:
    """One row per ticker. Returns and volatilities are fractions (0.05 = 5 %)."""
    rets_all = np.log(prices / prices.shift(1))
    mkt = rets_all[market].iloc[-D12M:] if market in rets_all.columns else None
    rows = []
    for t in prices.columns:
        s = prices[t].dropna()
        if len(s) < D3M:  # too little history to say anything
            continue
        r = np.log(s / s.shift(1)).dropna()
        last12 = s.iloc[-(D12M + 1):]
        this_year = s[s.index.year == s.index[-1].year]
        vol3 = float(r.iloc[-D3M:].std() * math.sqrt(TRADING_DAYS))
        vol12 = float(r.iloc[-D12M:].std() * math.sqrt(TRADING_DAYS)) if len(r) >= D6M else vol3
        ret12 = _ret(s, D12M)
        beta = math.nan
        if mkt is not None and t != market:
            joined = pd.concat([r.iloc[-D12M:], mkt], axis=1, join="inner").dropna()
            if len(joined) > 60 and joined.iloc[:, 1].var() > 0:
                beta = float(joined.cov().iloc[0, 1] / joined.iloc[:, 1].var())
        elif t == market:
            beta = 1.0
        fi = info.get(t) or FundInfo(ticker=t)
        rows.append({
            "ticker": t,
            "name": fi.name,
            "price": float(s.iloc[-1]),
            "ret_1d": _ret(s, 1),
            "ret_1w": _ret(s, 5),
            "ret_1m": _ret(s, D1M),
            "ret_3m": _ret(s, D3M),
            "ret_6m": _ret(s, D6M),
            "ret_12m": ret12,
            "ret_ytd": float(s.iloc[-1] / this_year.iloc[0] - 1) if len(this_year) > 1 else math.nan,
            "mom_12_1": float(s.iloc[-1 - D1M] / s.iloc[-1 - D12M] - 1) if len(s) > D12M else math.nan,
            "vol_3m": vol3,
            "vol_12m": vol12,
            "max_dd_12m": float((last12 / last12.cummax() - 1).min()),
            "dd_from_high": float(s.iloc[-1] / last12.max() - 1),
            "vs_sma50": float(s.iloc[-1] / s.iloc[-50:].mean() - 1) if len(s) >= 50 else math.nan,
            "vs_sma200": float(s.iloc[-1] / s.iloc[-200:].mean() - 1) if len(s) >= 200 else math.nan,
            "sharpe_12m": (ret12 - risk_free) / vol12 if vol12 and not math.isnan(ret12) else math.nan,
            "beta": beta,
            "rsi14": _rsi(s),
            "expense_pct": fi.expense_ratio_pct if fi.expense_ratio_pct is not None else math.nan,
            "aum_bn": fi.aum_usd / 1e9 if fi.aum_usd else math.nan,
            "yield_pct": fi.yield_pct if fi.yield_pct is not None else math.nan,
            "history_days": len(s),
        })
    return pd.DataFrame(rows).set_index("ticker")


def correlation_matrix(prices: pd.DataFrame, tickers: list[str], days: int = D12M) -> pd.DataFrame:
    cols = [t for t in tickers if t in prices.columns]
    r = np.log(prices[cols] / prices[cols].shift(1)).iloc[-days:]
    return r.corr()


def high_correlation_pairs(corr: pd.DataFrame, threshold: float = 0.85) -> list[tuple[str, str, float]]:
    pairs = []
    cols = list(corr.columns)
    for i, a in enumerate(cols):
        for b in cols[i + 1:]:
            v = corr.loc[a, b]
            if not math.isnan(v) and v >= threshold:
                pairs.append((a, b, float(v)))
    return sorted(pairs, key=lambda p: -p[2])
