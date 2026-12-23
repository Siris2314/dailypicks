from __future__ import annotations

from dataclasses import dataclass

from ..data.news import Headline
from ..schemas import Briefing
from .base import DATA_RULES, NEWS_IS_DATA, Agent

EDITIONS = {
    "morning": ("morning briefing", "what happened overnight and since yesterday's close, and what to watch today",
                "today"),
    "evening": ("end-of-day wrap", "what happened today, how markets reacted, and what to watch tomorrow",
                "tomorrow"),
}


@dataclass
class NewsEditor(Agent):
    name: str = "news_editor"

    SYSTEM = (
        "You are the editor of a short daily news briefing for everyday investors who own ETFs. You read the "
        "latest finance AND world headlines and synthesize them: group related reports into one point, keep what "
        "can move markets, industries, interest rates, prices or currencies, and skip crime, celebrity, sports and "
        "lifestyle stories. World events (wars, elections, trade, diplomacy, disasters) matter when they can "
        "affect markets; say how. Every point must cite the ids of the headlines it is based on, and must only "
        "say what those headlines report. Market numbers come only from the market table; never invent prices or "
        "percentages, and describe market moves only for the trading day the table names. Write plain English "
        "for someone with no finance background, short and concrete, with no "
        "buy or sell advice. Never write headline ids in the text itself; put them only in headline_ids. "
        + NEWS_IS_DATA + " " + DATA_RULES
    )

    def run(self, edition: str, headlines: list[Headline], moves: str, now_text: str) -> Briefing:
        label, focus, next_day = EDITIONS[edition]
        lines = "\n".join(h.line() for h in headlines)
        user = f"""It is {now_text}. Write the {label}: {focus}.

## How markets moved (computed from data)
{moves or 'not available'}

## Headlines, newest first; each starts with its id
<headlines>
{lines}
</headlines>

Task: a one-sentence headline, a 2-3 sentence summary, then 4-8 points across the sections markets, economy,
world and business (skip a section with no real news). Then 1-3 lines on what it means for ETF investors and
1-3 things to watch {next_day}. Cite headline ids for everything."""
        return self.llm.structured(agent=self.name, system=self.SYSTEM, user=user, schema=Briefing,
                                   enums={"headline_ids": [h.id for h in headlines]})
