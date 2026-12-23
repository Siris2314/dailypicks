import numpy as np
import pandas as pd
import pytest

from etf_research.forecast import (Exposure, apply_scenario, exposure_of, normalize_odds, plan_exposures,
                                   portfolio_makeup, scenario_return, simulate)
from etf_research.overlap import Profile

CORE = {"us": "VTI", "intl": "VXUS", "bonds": "BND"}
TECHY = Profile("QQQ", "fund", {}, {}, {"technology": 0.6, "communication_services": 0.4})


def _prices(n=520):
    rng = np.random.default_rng(5)
    idx = pd.bdate_range("2024-12-02", periods=n)
    us, intl = rng.normal(0.0004, 0.01, n), rng.normal(0.0003, 0.011, n)
    cols = {"VTI": us, "VXUS": intl, "BND": rng.normal(0.0001, 0.003, n), "EWJ": 0.2 * us + 0.95 * intl}
    return pd.DataFrame({k: 100 * np.exp(np.cumsum(v)) for k, v in cols.items()}, index=idx)


def test_exposures():
    p = _prices()
    assert exposure_of("VMFXX", "", 100, "cash", None, p, CORE).kind == "cash"
    assert exposure_of("BND", "", 100, "bonds", None, p, CORE).kind == "bonds"
    assert exposure_of("GLD", "SPDR Gold Shares", 100, "satellite", Profile("GLD", "bond_or_other"), p, CORE).kind == "commodities"
    e = exposure_of("QQQ", "", 100, "satellite", TECHY, p, CORE)
    assert e.kind == "stocks" and e.region == "us" and e.sectors == {"technology": 0.6, "communication_services": 0.4}
    j = exposure_of("EWJ", "", 100, "satellite", Profile("EWJ", "fund", {}, {}, {"industrials": 1.0}), p, CORE)
    assert j.region == "intl", "moves with international stocks"


def test_scenario_math():
    s = {"us_stocks_pct": -10, "intl_stocks_pct": -6, "bonds_pct": 2, "commodities_pct": 5,
         "sector_tilts": [{"sector": "technology", "tilt_pct": -10}]}
    tech = Exposure("QQQ", 1000, "stocks", "us", {"technology": 0.6, "communication_services": 0.4})
    assert scenario_return(tech, s) == pytest.approx(-16)
    assert scenario_return(Exposure("X", 1, "stocks", "intl", {}), s) == -6
    assert scenario_return(Exposure("C", 1, "cash"), s) == 0
    r = apply_scenario([tech, Exposure("BND", 1000, "bonds"), Exposure("C", 500, "cash")], s)
    assert r["change"] == pytest.approx(-160 + 20) and r["value_after"] == pytest.approx(2360)
    assert r["drivers"][0] == {"ticker": "QQQ", "change": -160.0}


def test_odds_are_normalized():
    sc = [{"odds_pct": 30}, {"odds_pct": 60}, {"odds_pct": 30}]
    normalize_odds(sc)
    assert [s["odds_pct"] for s in sc] == [25, 50, 25]


def test_plan_exposures_follow_targets():
    tgt = {"us": 47.6, "intl": 20.4, "bonds": 17.0, "satellite": 15.0}
    sat = [Exposure("QQQ", 300, "stocks", "us", {"technology": 1.0}), Exposure("XLE", 100, "stocks", "us", {"energy": 1.0})]
    plan = plan_exposures(tgt, 10_000, CORE, {}, sat)
    by = {e.ticker: e.value for e in plan}
    assert by["VTI"] == pytest.approx(4760) and by["BND"] == pytest.approx(1700)
    assert by["QQQ"] == pytest.approx(1125) and by["XLE"] == pytest.approx(375)
    assert sum(by.values()) == pytest.approx(10_000)
    mk = portfolio_makeup(plan)
    assert mk["kinds"]["bonds"] == 17.0


def test_simulation_is_centered_on_long_run_returns():
    p = _prices()
    exps = [Exposure("VTI", 8000, "stocks", "us"), Exposure("BND", 2000, "bonds")]
    sim = simulate(exps, p, CORE, risk_free=0.04)
    b = sim["bands"]
    assert b[0]["p50"] == 10_000 and len(b) == 13
    assert all(m["p10"] < m["p50"] < m["p90"] for m in b[1:])
    assert b[-1]["p90"] - b[-1]["p10"] > b[1]["p90"] - b[1]["p10"], "the range widens with time"
    assert sim["assumed_return"] == pytest.approx(0.8 * 0.06 + 0.2 * 0.04)
    assert b[-1]["p50"] == pytest.approx(10_000 * (1 + sim["assumed_return"]), rel=0.03)
    assert 0 < sim["loss_chance_1y"] < 0.5
    assert simulate(exps, p, CORE, risk_free=0.04) == sim, "same seed, same result"
