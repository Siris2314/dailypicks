from __future__ import annotations

from dataclasses import dataclass

from ..data.macro import MacroSnapshot
from ..data.news import Headline
from ..schemas import NewsBrief
from .base import DATA_RULES, NEWS_IS_DATA, Agent


@dataclass
class NewsAnalyst(Agent):
    name: str = "news_analyst"

    SYSTEM = (
        "You are the news analyst of a small investment research team. Each morning you read the latest "
        "finance and world headlines plus a few market and economic numbers, and work out which developments "
        "matter for investors over the next weeks to months, and which parts of the market they help or hurt. "
        "Skip crime, celebrity, sports, lifestyle and single-company gossip unless it moves a whole industry. "
        "Write in plain English for someone with no finance background. " + NEWS_IS_DATA + " " + DATA_RULES
    )

    def run(self, headlines: list[Headline], macro: MacroSnapshot, cross_asset: str, today: str,
            as_of: str) -> NewsBrief:
        lines = "\n".join(h.line() for h in headlines)
        user = f"""Today is {today}. Market prices are as of {as_of}.

## Market and economic facts (computed from data)
{chr(10).join('- ' + s for s in macro.signals) or '- none'}

## How major asset classes have moved
{cross_asset}

## Headlines, newest first; each starts with its id
<headlines>
{lines}
</headlines>

Task: describe the investor mood, then the 1-5 developments that matter most for markets right now, most
important first. Cite the ids of the headlines behind each one, and say which asset classes, sectors or
industries it helps and which it hurts."""
        return self.llm.structured(agent=self.name, system=self.SYSTEM, user=user, schema=NewsBrief,
                                   enums={"headline_ids": [h.id for h in headlines]})
