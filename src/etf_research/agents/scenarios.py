from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..data.news import Headline
from ..llm import dumps
from ..schemas import NewsBrief, Scenarios
from .base import DATA_RULES, NEWS_IS_DATA, Agent


@dataclass
class ScenarioAnalyst(Agent):
    name: str = "scenario_analyst"

    SYSTEM = (
        "You are the scenario analyst of an investment research team. From today's news themes you sketch three "
        "plausible paths for markets over the next 3 months: a downside case, a base case and an upside case. "
        "For each, give a short story tied to the news, rough odds, and how broad markets and sectors would "
        "move. Keep moves realistic for 3 months: the US stock market usually moves between -10% and +8% in a "
        "quarter, a drop worse than -15% is rare, bonds usually move between -3% and +3%. The base case should "
        "be close to normal long-run returns (stocks about +1% to +2% a quarter). Odds should add up to about "
        "100, with the base case most likely. You don't calculate anyone's portfolio result: code applies your "
        "moves to the investor's holdings. " + NEWS_IS_DATA + " " + DATA_RULES
    )

    def run(self, brief: NewsBrief, headlines: list[Headline], makeup: dict[str, Any], today: str,
            as_of: str) -> Scenarios:
        cited = sorted({i for t in brief.themes for i in t.headline_ids}, key=lambda s: int(s[1:]))
        hmap = {h.id: h for h in headlines}
        lines = "\n".join(hmap[i].line() for i in cited if i in hmap) or "- none"
        kinds = ", ".join(f"{k} {v:.0f}%" for k, v in makeup["kinds"].items())
        sectors = ", ".join(f"{k} {v:.0f}%" for k, v in list(makeup["sectors"].items())[:8]) or "n/a"
        user = f"""Today is {today}. Prices are as of {as_of}.

## Today's news, analyzed
{dumps(brief)}

## The headlines behind it
<headlines>
{lines}
</headlines>

## What the investor's portfolio is made of
By type: {kinds}
Stock sectors (share of the whole portfolio): {sectors}

Task: write exactly three scenarios for the next 3 months, in this order: downside, base case, upside. Use
sector tilts for sectors the news clearly affects, especially ones this portfolio is heavy in."""
        return self.llm.structured(agent=self.name, system=self.SYSTEM, user=user, schema=Scenarios,
                                   enums={"headline_ids": [h.id for h in headlines]})
