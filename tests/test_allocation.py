import numpy as np
import pandas as pd
import pytest

from etf_research.allocation import (PlanSettings, compare, core_equivalents, load_settings, role_of,
                                     save_settings, targets)

CORE = {"us": "VTI", "intl": "VXUS", "bonds": "BND"}


def test_targets_add_up_and_follow_risk():
    for risk in ("low", "medium", "high"):
        for sat in (0, 15, 30):
            t = targets(PlanSettings(risk, sat))
            assert sum(t.values()) == pytest.approx(100, abs=0.2) and t["satellite"] == sat
    t = targets(PlanSettings("medium", 15))
    assert t == {"us": 47.6, "intl": 20.4, "bonds": 17.0, "satellite": 15}
    assert targets(PlanSettings("low", 15))["bonds"] > targets(PlanSettings("high", 15))["bonds"]


def test_settings_roundtrip_and_validation(tmp_path):
    assert load_settings(tmp_path) == PlanSettings()
    save_settings(tmp_path, PlanSettings("high", 20))
    assert load_settings(tmp_path) == PlanSettings("high", 20)
    with pytest.raises(ValueError):
        save_settings(tmp_path, PlanSettings("yolo", 10))
    with pytest.raises(ValueError):
        save_settings(tmp_path, PlanSettings("low", 50))
    (tmp_path / "plan.json").write_text("not json")
    assert load_settings(tmp_path, PlanSettings("low", 5)) == PlanSettings("low", 5)


def _prices():
    rng = np.random.default_rng(3)
    idx = pd.bdate_range("2025-06-02", periods=300)
    us, intl, other = rng.normal(0, 0.01, 300), rng.normal(0, 0.01, 300), rng.normal(0, 0.01, 300)
    cols = {"VTI": us, "VXUS": intl, "BND": rng.normal(0, 0.003, 300),
            "MYUSFUND": us + rng.normal(0, 0.0004, 300), "XLE": 0.4 * us + 0.9 * other}
    return pd.DataFrame({k: 100 * np.exp(np.cumsum(v)) for k, v in cols.items()}, index=idx)


def test_roles_by_name_list_bond_words_and_correlation():
    p = _prices()
    assert role_of("VOO", "", CORE, p) == "us" and role_of("VTIAX", "", CORE, p) == "intl"
    assert role_of("VBTLX", "", CORE, p) == "bonds"
    assert role_of("VGIT", "Vanguard Intermediate-Term Treasury ETF", CORE, p, is_bond_fund=True) == "bonds"
    assert role_of("MYUSFUND", "", CORE, p) == "us", "moves like VTI, so it does the US-core job"
    assert role_of("XLE", "", CORE, p) == "satellite"
    assert core_equivalents(["SPY", "XLE", "MYUSFUND", "SCHD"], CORE, p) == {"SPY", "MYUSFUND"}


def test_compare_flags_gaps_and_satellite_over_cap():
    holdings = [{"ticker": "VOO", "value": 5000, "role": "us"}, {"ticker": "VXUS", "value": 1000, "role": "intl"},
                {"ticker": "QQQ", "value": 3000, "role": "satellite"}, {"ticker": "VMFXX", "value": 1000, "cash": True}]
    c = compare(holdings, PlanSettings("medium", 15))
    rows = {r["role"]: r for r in c["rows"]}
    assert c["total"] == 10000 and c["satellite_over_cap"] and c["satellite_pct_now"] == 30.0
    assert rows["us"]["status"] == "on target" and rows["us"]["now_pct"] == 50.0
    assert rows["bonds"]["status"] == "under" and rows["bonds"]["gap_value"] == 1700.0
    assert rows["satellite"]["status"] == "over" and rows["satellite"]["funds"] == ["QQQ"]
    assert rows["cash"]["status"] == "cash" and rows["cash"]["now_value"] == 1000


def test_small_targets_get_small_tolerance():
    c = compare([{"ticker": "VTI", "value": 100, "role": "us"}], PlanSettings("high", 30))
    bonds = next(r for r in c["rows"] if r["role"] == "bonds")
    assert bonds["target_pct"] == 3.5 and bonds["status"] == "under"
