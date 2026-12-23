from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from ..llm import dumps
from ..schemas import NewsBrief, Picks
from .base import DATA_RULES, NEWS_IS_DATA, PICK_COLUMNS, TABLE_LEGEND, Agent, metrics_table


@dataclass
class Picker(Agent):
    name: str = "picker"

    SYSTEM = (
        "You pick ETFs for a hands-off investor who wants one or two clear ideas a day: what to buy today "
        "and why, in plain English. You get today's news themes and current numbers for every ETF you may "
        "choose. A good pick connects a news theme to an ETF whose numbers agree with the story: its trend "
        "is up or turning up (see the signals column), it isn't overbought or up sharply this week (then the "
        "news may already be in the price), and its fee is reasonable. When no theme gives a clear, "
        "well-supported idea, a broad low-cost fund is a perfectly good pick; say so honestly. Never pick two "
        "ETFs that hold nearly the same thing. The risk sentence must name a concrete way the investor could "
        "lose money with this ETF; never just call it low risk. For a news-driven pick, cite the 1-3 "
        "headlines that directly support it (none for a broad 'steady' pick), and never write headline ids like N12 in the text; they go "
        "only in headline_ids. Write for someone with no finance background: "
        "no jargon, short sentences. " + NEWS_IS_DATA + " " + DATA_RULES
    )

    def run(self, brief: NewsBrief | None, table: pd.DataFrame, max_picks: int, today: str, as_of: str,
            headline_ids: list[str], recent: list[str], avoid: dict[str, str] | None = None,
            already: list[str] | None = None, owned: str = "", portfolio_note: str = "",
            must_diversify: bool = False, only_diversifying: bool = False) -> Picks:
        tickers = list(table.index)
        news = dumps(brief) if brief else "No news was available today. Base the pick on the market numbers."
        recent_text = ", ".join(recent) if recent else "none yet"
        avoid_text = ""
        if avoid:
            avoid_text = ("\n## Already rejected today by the team's skeptic (pick something else)\n"
                          + "\n".join(f"- {t}: {why}" for t, why in avoid.items()) + "\n")
        already_text = ""
        if already:
            already_text = (f"\n## Already picked today: {', '.join(already)}\n"
                            "Pick something different that doesn't move like it.\n")
        owned_text = ""
        if owned:
            if only_diversifying:
                rule = ("Every ETF in the table above adds something their portfolio lacks; the other pick already "
                        "overlaps with what they own.")
            else:
                rule = ("The fit column says how each ETF fits what they own: 'diversifies' adds something they "
                        "don't have, 'partly' overlaps somewhat, 'owned' means adding to a fund they already hold "
                        "(r = correlation with their whole portfolio over the past year, '% owned' = share of the "
                        "fund's largest holdings that they already own, 'adds' = a sector they're already heavy in). "
                        "Funds that duplicate or heavily overlap their holdings were already removed. Prefer funds "
                        "that diversify." + (" At least one of today's picks must be marked 'diversifies'."
                                             if must_diversify and max_picks > 1 else "")
                        + " Adding to a fund they already own is fine when it's clearly the best idea; then say so.")
            rule += (" Keep the headline and why_today about the fund and the news: don't name the investor's "
                     "own holdings there, since the app shows how each pick fits their portfolio separately and "
                     "the explanation may be shared with other people.")
            owned_text = ("\n## What the investor already owns\n" + owned + "\n"
                          + (portfolio_note + "\n" if portfolio_note else "") + rule + "\n")
        user = f"""Today is {today}. Prices are as of {as_of}.

## Today's news, analyzed
{news}

## ETFs you may choose from
{TABLE_LEGEND}

{metrics_table(table, columns=PICK_COLUMNS)}

## Recent picks (context only; repeating one is fine if it's still the best idea)
{recent_text}
{owned_text}{avoid_text}{already_text}
Task: pick exactly {max_picks} ETF{'s' if max_picks > 1 else ''} to buy today, best first, each a different kind
of idea (not two funds that move together). For each, cite the ids of the headlines behind it."""
        picks = self.llm.structured(agent=self.name, system=self.SYSTEM, user=user, schema=Picks,
                                    allowed_tickers=tickers, enums={"headline_ids": headline_ids})
        seen: set[str] = set()
        picks.picks = [p for p in picks.picks if not (p.ticker in seen or seen.add(p.ticker))][:max_picks]
        return picks
