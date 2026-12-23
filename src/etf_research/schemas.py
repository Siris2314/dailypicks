"""Structured outputs the agents must return. These become JSON schemas Ollama enforces while generating.
Fields named `ticker` are restricted to the ETFs shown, and `headline_ids` to the headlines shown."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Theme(BaseModel):
    title: str = Field(description="Short name for the development, e.g. 'Fed signals rate cuts'")
    explanation: str = Field(description="2-3 plain-English sentences: what happened and why it matters for "
                                         "investors over the next weeks to months")
    headline_ids: list[str] = Field(min_length=1, max_length=5, description="Ids of the headlines behind it")
    helps: list[str] = Field(max_length=4, description="Asset classes, sectors or industries it likely helps")
    hurts: list[str] = Field(max_length=4, description="Asset classes, sectors or industries it likely hurts")
    importance: int = Field(ge=1, le=5, description="5 = moves whole markets, 1 = minor")


class NewsBrief(BaseModel):
    mood: Literal["risk_on", "neutral", "risk_off"] = Field(description="Overall investor mood the news suggests")
    summary: str = Field(description="2-3 plain-English sentences on what's going on in the world and markets")
    themes: list[Theme] = Field(min_length=1, max_length=5, description="Most market-relevant developments, "
                                                                        "most important first")


class Pick(BaseModel):
    ticker: str
    headline: str = Field(description="One short sentence on why to buy THIS fund today, naming what it holds, "
                                      "e.g. 'Defense companies should benefit from Europe's new military spending'")
    why_today: str = Field(description="2-3 plain-English sentences: the news behind this pick and what the "
                                       "ETF's numbers show. No jargon.")
    what_it_is: str = Field(description="One plain sentence: what this ETF owns")
    risk: str = Field(description="One plain sentence naming a concrete way this could lose money")
    horizon: Literal["weeks", "months", "years"] = Field(description="How long the idea needs to play out")
    conviction: int = Field(ge=1, le=5, description="1 = weak idea, 5 = very strong")
    headline_ids: list[str] = Field(max_length=4, description="Ids of the headlines behind this pick (may be "
                                                              "empty for a broad 'steady' pick)")


class Picks(BaseModel):
    picks: list[Pick] = Field(min_length=1, max_length=3)


class PickCheck(BaseModel):
    ticker: str
    verdict: Literal["keep", "drop"]
    reason: str = Field(description="One sentence citing the numbers or the news")


class SkepticReview(BaseModel):
    checks: list[PickCheck]


class OverlapAdvice(BaseModel):
    tickers: list[str] = Field(min_length=1, max_length=4, description="The holdings this advice is about")
    action: Literal["consolidate", "trim", "diversify", "keep"] = Field(
        description="consolidate = keep one of near-duplicates; trim = reduce a concentration; diversify = add "
                    "what's missing; keep = fine as is")
    advice: str = Field(description="1-2 plain-English sentences: what to do and why, citing the numbers")


class OverlapReview(BaseModel):
    summary: str = Field(description="2-3 plain-English sentences: how diversified these holdings really are")
    advice: list[OverlapAdvice] = Field(max_length=4, description="Most important first")


SectorKey = Literal["technology", "financial_services", "healthcare", "consumer_cyclical", "consumer_defensive",
                    "communication_services", "industrials", "energy", "utilities", "realestate", "basic_materials"]


class SectorTilt(BaseModel):
    sector: SectorKey
    tilt_pct: float = Field(ge=-20, le=20, description="How many percentage points better (+) or worse (-) this "
                                                       "sector does than the overall stock market")


class Scenario(BaseModel):
    name: str = Field(description="2-5 words, e.g. 'Soft landing' or 'Tech sell-off'")
    story: str = Field(description="2-3 plain-English sentences: what happens in the next 3 months and why, "
                                   "tied to today's news")
    odds_pct: int = Field(ge=5, le=80, description="Rough chance this scenario plays out, in percent")
    us_stocks_pct: float = Field(ge=-30, le=25, description="US stock market change over 3 months, %")
    intl_stocks_pct: float = Field(ge=-30, le=25, description="International stocks change over 3 months, %")
    bonds_pct: float = Field(ge=-8, le=8, description="Broad bond market change over 3 months, %")
    commodities_pct: float = Field(ge=-30, le=30, description="Gold and commodities change over 3 months, %")
    sector_tilts: list[SectorTilt] = Field(max_length=4, description="Sectors that do clearly better or worse")
    watch_for: str = Field(description="One sentence: the early sign that this scenario is happening")
    headline_ids: list[str] = Field(max_length=3, description="Headlines behind this scenario")


class Scenarios(BaseModel):
    scenarios: list[Scenario] = Field(min_length=3, max_length=3, description="Downside, base case, upside")


# ---------------------------------------------------------------- news briefings (morning and end of day)

BriefSection = Literal["markets", "economy", "world", "business"]


class BriefPoint(BaseModel):
    section: BriefSection = Field(description="markets = stock, bond, commodity and currency moves; economy = "
                                              "jobs, inflation, central banks, government budgets and debt; world = "
                                              "wars, elections, diplomacy, trade, disasters; business = companies "
                                              "and whole industries")
    title: str = Field(description="A short headline for this point, under 10 words")
    text: str = Field(description="1-2 plain sentences: what happened and why it matters to investors")
    headline_ids: list[str] = Field(min_length=1, max_length=4,
                                    description="Ids of the headlines this point is based on")


class CitedLine(BaseModel):
    text: str = Field(description="One plain sentence")
    headline_ids: list[str] = Field(min_length=1, max_length=3, description="Ids of the headlines behind it")


class Briefing(BaseModel):
    headline: str = Field(description="The main story in one sentence, under 20 words")
    summary: str = Field(description="2-3 plain sentences covering the biggest finance and world news")
    headline_ids: list[str] = Field(min_length=1, max_length=5, description="Ids of the headlines the summary uses")
    points: list[BriefPoint] = Field(min_length=3, max_length=10,
                                     description="The stories that matter, most important first within each section")
    for_investors: list[CitedLine] = Field(min_length=1, max_length=3,
                                           description="What the news means for someone who owns ETFs: name the "
                                                       "kinds of funds it could help or hurt (e.g. chip stock "
                                                       "funds, bond funds, international funds) and why. Not "
                                                       "things to watch, and no buy or sell instructions.")
    watch_next: list[CitedLine] = Field(min_length=1, max_length=3,
                                        description="Scheduled events or open questions to watch next")
