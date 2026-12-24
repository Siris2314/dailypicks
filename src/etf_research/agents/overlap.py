from __future__ import annotations

import re
from dataclasses import dataclass

from ..overlap import OverlapReport
from ..schemas import OverlapReview
from .base import DATA_RULES, Agent


@dataclass
class OverlapAnalyst(Agent):
    name: str = "overlap_analyst"

    SYSTEM = (
        "You review an everyday investor's holdings for hidden overlap: funds that are near-duplicates, "
        "the same companies owned through several funds, and too much money in one sector. The numbers and "
        "findings below were computed exactly by code; explain what they mean in plain English and give "
        "practical advice. Prefer simple fixes: keep the cheaper of two near-duplicate funds, direct new money "
        "to what's missing instead of selling, and remind the investor that selling in a taxable account can "
        "trigger capital-gains tax. Label each piece of advice with the action it recommends: consolidate when "
        "you suggest selling or merging one of several overlapping funds, trim when you suggest reducing one, "
        "diversify when you suggest adding something missing, keep only when nothing should change. If the "
        "holdings are well diversified, say so. " + DATA_RULES
    )

    def run(self, report: OverlapReport, holdings_table: str, amounts: bool = True) -> OverlapReview:
        findings = "\n".join(f"- [{f.severity}] {f.title}: {f.detail}" for f in report.findings) or "- none"
        if not amounts:   # an online AI service sees shares, never dollar amounts
            findings = re.sub(r"\$[\d,]+(?:\.\d+)?,?\s*", "", findings).replace("()", "").replace("( ", "(")
        stocks = "\n".join(f"- {s['name']} ({s['ticker']}): {s['pct'] * 100:.1f}% via {', '.join(s['via'])}"
                           for s in report.stocks[:8])
        sectors = "\n".join(f"- {s['name']}: {s['pct'] * 100:.0f}%" for s in report.sectors)
        header = (f"## Holdings (total ${report.total:,.0f}; ${report.cash:,.0f} in cash)" if amounts else
                  f"## Holdings ({report.cash / report.total * 100 if report.total else 0:.1f}% in cash; "
                  "dollar amounts are not shared, so refer to shares in percent)")
        user = f"""{header}
{holdings_table}

## Findings computed by code
{findings}

## Largest companies owned through the funds (lower bound: only each fund's top 10 holdings are known)
{stocks or '- n/a'}

## Sector mix of the stock holdings ({report.coverage * 100:.0f}% of invested money has known sectors)
{sectors or '- n/a'}

Task: summarize how diversified these holdings really are, then give up to 4 pieces of advice, most important
first. Only mention the tickers listed above."""
        review = self.llm.structured(agent=self.name, system=self.SYSTEM, user=user, schema=OverlapReview,
                                     enums={"tickers": list(report.weights)})
        for a in review.advice:  # keep the label consistent with what the advice actually says
            text = a.advice.lower()
            if a.action == "keep" and re.search(r"\b(sell|selling|consolidat\w*|merge|switch|replace)\b", text):
                a.action = "consolidate"
            elif a.action == "keep" and re.search(r"\b(reduc\w*|trim\w*|lower)\b", text):
                a.action = "trim"
        return review
