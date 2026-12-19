from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from ..data.news import Headline
from ..schemas import Pick, PickCheck, SkepticReview
from .base import DATA_RULES, NEWS_IS_DATA, PICK_COLUMNS, TABLE_LEGEND, Agent, metrics_table


@dataclass
class Skeptic(Agent):
    name: str = "skeptic"

    SYSTEM = (
        "You are the skeptic on an investment research team. A colleague picked ETFs for a hands-off "
        "investor to buy today, based on the news. Challenge each pick: Does the news really affect what "
        "this ETF holds? Has it already jumped (overbought, or up sharply this week), so the investor would be "
        "buying after the move? Is it in a downtrend that the news doesn't change? Is it too volatile for a "
        "casual investor? Keep picks that hold up and drop those that don't; dropping a weak idea is better "
        "than passing it on. A broad, low-cost fund picked as a steady default should normally be kept. "
        + NEWS_IS_DATA + " " + DATA_RULES
    )

    def run(self, picks: list[Pick], table: pd.DataFrame, headlines: dict[str, Headline], today: str,
            as_of: str) -> SkepticReview:
        tickers = [p.ticker for p in picks]
        cited = sorted({i for p in picks for i in p.headline_ids}, key=lambda s: int(s[1:]))
        pick_text = "\n".join(
            f"- {p.ticker} (conviction {p.conviction}/5, horizon {p.horizon}): {p.headline} {p.why_today} "
            f"Cites: {', '.join(p.headline_ids) or 'none'}" for p in picks)
        news = "\n".join(headlines[i].line() for i in cited if i in headlines) or "- none cited"
        user = f"""Today is {today}. Prices are as of {as_of}.

## Today's picks
{pick_text}

## The headlines they cite
<headlines>
{news}
</headlines>

## The picked ETFs' numbers
{TABLE_LEGEND}

{metrics_table(table.loc[tickers], columns=PICK_COLUMNS)}

Task: for each pick ({', '.join(tickers)}), decide keep or drop, with a one-sentence reason."""
        review = self.llm.structured(agent=self.name, system=self.SYSTEM, user=user, schema=SkepticReview,
                                     allowed_tickers=tickers)
        by = {c.ticker: c for c in review.checks}
        missing = [t for t in tickers if t not in by]
        if missing:  # an unchecked pick is kept; the skeptic only removes what it explicitly rejects
            review.checks += [PickCheck(ticker=t, verdict="keep", reason="Not reviewed.") for t in missing]
        return review
