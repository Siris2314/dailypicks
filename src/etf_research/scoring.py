"""Transparent quant factor scores, weighted by risk profile."""
from __future__ import annotations

import numpy as np
import pandas as pd

# factor weights per risk profile (each row sums to 1)
PROFILE_WEIGHTS: dict[str, dict[str, float]] = {
    "conservative": {"momentum": 0.20, "trend": 0.15, "risk": 0.45, "cost": 0.10, "liquidity": 0.10},
    "moderate":     {"momentum": 0.35, "trend": 0.20, "risk": 0.25, "cost": 0.10, "liquidity": 0.10},
    "aggressive":   {"momentum": 0.50, "trend": 0.25, "risk": 0.10, "cost": 0.075, "liquidity": 0.075},
}

# max weight of a single ETF in the final portfolio, and min number of holdings
PROFILE_LIMITS: dict[str, dict[str, float]] = {
    "conservative": {"max_weight": 25.0, "min_holdings": 4},
    "moderate":     {"max_weight": 25.0, "min_holdings": 4},
    "aggressive":   {"max_weight": 35.0, "min_holdings": 3},
}

FACTORS = ["momentum", "trend", "risk", "cost", "liquidity"]


def _z(s: pd.Series) -> pd.Series:
    s = s.astype(float)
    sd = s.std()
    if not sd or np.isnan(sd):
        return pd.Series(0.0, index=s.index)
    return ((s - s.mean()) / sd).clip(-3, 3).fillna(0.0)


VOL_FLOOR = 0.03  # keeps cash-like ETFs (vol ~0.3 %) from getting absurd risk-adjusted momentum


def factor_scores(m: pd.DataFrame, risk_free: float = 0.0) -> pd.DataFrame:
    """Cross-sectional z-scores; higher is always better. Missing data scores neutral (0).
    Momentum is return in excess of T-bills per unit of risk, so cash scores ~0, not best."""
    vol12 = m["vol_12m"].clip(lower=VOL_FLOOR)
    vol3 = m["vol_3m"].clip(lower=VOL_FLOOR)
    momentum = pd.concat([
        _z((m["ret_3m"] - risk_free * 0.25) / vol3),
        _z((m["ret_6m"] - risk_free * 0.5) / vol12),
        _z((m["mom_12_1"] - risk_free * 11 / 12) / vol12),
    ], axis=1).mean(axis=1)
    trend = pd.concat([_z(m["vs_sma200"]), _z(m["vs_sma50"])], axis=1).mean(axis=1)
    risk = -pd.concat([_z(m["vol_12m"]), _z(-m["max_dd_12m"])], axis=1).mean(axis=1)
    cost = -_z(m["expense_pct"].fillna(m["expense_pct"].median()))
    liquidity = _z(np.log(m["aum_bn"].clip(lower=0.01)).fillna(np.log(m["aum_bn"].median() or 1)))
    return pd.DataFrame({"momentum": momentum, "trend": trend, "risk": risk,
                         "cost": cost, "liquidity": liquidity}).fillna(0.0)


def score(metrics: pd.DataFrame, profile: str, risk_free: float = 0.0, income_tilt: float = 0.0) -> pd.DataFrame:
    """Metrics plus factor z-scores, a composite and a 0-100 percentile score.
    income_tilt (0-1) moves that share of the weight onto a dividend/interest-yield factor."""
    weights = dict(PROFILE_WEIGHTS[profile])
    f = factor_scores(metrics, risk_free)
    if income_tilt > 0:
        f["income"] = _z(metrics["yield_pct"].fillna(0.0))
        weights = {k: w * (1 - income_tilt) for k, w in weights.items()}
        weights["income"] = income_tilt
    composite = sum(f[k] * w for k, w in weights.items())
    out = metrics.join(f.add_prefix("f_"))
    out["composite"] = composite
    out["quant_score"] = (composite.rank(pct=True) * 100).round(0)
    return out.sort_values("composite", ascending=False)
