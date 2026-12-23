"""The forecast section: your portfolio (or a $10,000 example of your plan), its statistical range, and the
scenario analyst's three news-driven scenarios applied to it and to your target plan."""
from __future__ import annotations

import logging
from typing import Any, Callable

import pandas as pd

from .agents.scenarios import ScenarioAnalyst
from .allocation import PlanSettings, load_settings, targets
from .config import Config
from .data.cache import DiskCache
from .data.news import Headline
from .forecast import LONG_RUN, apply_scenario, exposure_of, normalize_odds, plan_exposures, portfolio_makeup, simulate
from .llm import LLM, LLMError
from .overlap import fetch_profiles
from .schemas import NewsBrief

log = logging.getLogger(__name__)
EXAMPLE_TOTAL = 10_000.0
PROFILE_TTL_HOURS = 24 * 7


def build_outlook(cfg: Config, llm: LLM | None, prices: pd.DataFrame, risk_free: float, brief: NewsBrief | None,
                  headlines: list[Headline], portfolio: dict[str, Any] | None, today: str, as_of: str,
                  progress: Callable[[str], None] = log.info) -> dict[str, Any]:
    settings = load_settings(cfg.base_dir, PlanSettings(cfg.plan.risk, cfg.plan.satellite_pct))
    tgt = targets(settings)
    core = cfg.plan.core
    cache = DiskCache(cfg.path(cfg.data.cache_dir), PROFILE_TTL_HOURS)
    held = [h for h in (portfolio or {}).get("holdings", []) if (h.get("value") or 0) > 0]
    notes: list[str] = []

    if held:
        profiles = fetch_profiles(sorted({h["ticker"] for h in held if not h.get("cash")} | set(core.values())), cache)
        mine = [exposure_of(h["ticker"], h.get("name", ""), h["value"], "cash" if h.get("cash") else h.get("role", "satellite"),
                            profiles.get(h["ticker"]), prices, core) for h in held]
        satellite = [e for e, h in zip(mine, held) if h.get("role") == "satellite" and not h.get("cash")]
        total = sum(e.value for e in mine)
        illustrative = False
    else:
        profiles = fetch_profiles(sorted(core.values()), cache)
        total = EXAMPLE_TOTAL
        mine = plan_exposures(tgt, total, core, profiles, [])
        satellite = []
        illustrative = True
    plan = plan_exposures(tgt, total, core, profiles, satellite)

    sim = simulate(mine, prices, core, risk_free)
    if not sim:
        notes.append("Not enough price history to simulate a range.")

    scenarios: list[dict[str, Any]] = []
    if brief is not None and llm is not None:
        progress("Scenario analyst is sketching three scenarios...")
        try:
            out = ScenarioAnalyst(llm).run(brief, headlines, portfolio_makeup(mine), today, as_of)
            from .pipeline import _clean_text  # strips headline ids like (N7, N18) from reader-facing text
            scenarios = [s.model_dump() for s in out.scenarios]
            for sc in scenarios:
                for k in ("name", "story", "watch_for"):
                    sc[k] = _clean_text(sc[k])
            normalize_odds(scenarios)
            for s in scenarios:
                s["yours"] = apply_scenario(mine, s)
                s["plan"] = apply_scenario(plan, s)
        except LLMError as exc:
            log.warning("%s", exc)
            notes.append(f"The scenario analyst failed ({exc}); only the statistical range is shown.")
    elif brief is None:
        notes.append("No news analysis today, so no news-driven scenarios.")

    return {"total": round(total, 2), "illustrative": illustrative, "horizon_months": 3, "sim": sim,
            "scenarios": scenarios, "makeup": portfolio_makeup(mine),
            "plan": {"risk": settings.risk, "satellite_pct": settings.satellite_pct},
            "assumptions": {**{k: v for k, v in LONG_RUN.items()}, "cash": round(risk_free, 4)}, "notes": notes}
