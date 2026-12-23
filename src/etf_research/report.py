"""Markdown and JSON reports of a day's picks."""
from __future__ import annotations

import json
import math
import re
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from .agents.base import PICK_COLUMNS, metrics_table
from .history import clean
from .pipeline import DailyPicks

DISCLAIMER = (
    "> **Not financial advice.** These picks are generated automatically by an AI model on your computer "
    "from free news feeds and market data, which can be late or wrong, and the model makes mistakes. "
    "News-driven ideas are short-term bets; most investors do best with low-cost broad funds held for years. "
    "Only invest money you can leave alone through a downturn."
)
HORIZON = {"weeks": "a few weeks", "months": "a few months", "years": "years"}


def _pct(v):
    return "n/a" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{v * 100:+.1f}%"


def _md_table(header: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    out += ["| " + " | ".join(str(c).replace("|", "/") for c in r) + " |" for r in rows]
    return "\n".join(out)


def _pipe_to_md(text: str) -> str:
    lines = [l.split(" | ") for l in text.splitlines()]
    return _md_table(lines[0], lines[1:]) if lines else ""


def render_markdown(r: DailyPicks) -> str:
    hmap = {h.id: h for h in r.headlines}
    parts = [f"# Today's ETF picks, {datetime.now():%A %B %d, %Y}", DISCLAIMER]
    for i, p in enumerate(r.picks, 1):
        price = f"${p.price:,.2f}" if p.price else "n/a"
        parts.append(f"## {i}. Buy {p.ticker}: {p.headline}")
        parts.append(f"{p.why_today}\n\n- **What it is:** {p.what_it_is} ({p.name})\n- **Risk:** {p.risk}\n"
                     f"- **Give it:** {HORIZON.get(p.horizon, p.horizon)} · conviction {p.conviction}/5 · "
                     f"price {price} · fee {p.numbers.get('expense_pct') or 0:.2f}%/yr"
                     + (f"\n- **Fit with what you own:** {p.fit['label_text']}. {p.fit['reason']}" if p.fit else ""))
        cited = [hmap[i_] for i_ in p.headline_ids if i_ in hmap]
        if cited:
            parts.append("**Based on:**\n" + "\n".join(
                f"- [{h.title}]({h.link}) ({h.source})" if h.link else f"- {h.title} ({h.source})" for h in cited))
    if r.brief:
        parts += ["## What's going on", f"**Mood:** {r.brief.mood.replace('_', '-')}. {r.brief.summary}"]
        parts.append("\n".join(f"- **{t.title}** ({t.importance}/5): {t.explanation} Helps: "
                               f"{', '.join(t.helps) or 'n/a'}. Hurts: {', '.join(t.hurts) or 'n/a'}."
                               for t in r.brief.themes))
    if r.dropped:
        parts += ["## Ideas the skeptic rejected",
                  "\n".join(f"- **{d['ticker']}**: {d['idea']} Rejected: {d['reason']}" for d in r.dropped)]
    o = r.outlook
    if o and (o.get("scenarios") or o.get("sim")):
        parts.append("## Where your money could go" + (" (a $10,000 example of your plan)" if o["illustrative"] else ""))
        sim = o.get("sim") or {}
        if sim:
            b = sim["bands"][-1]
            parts.append(f"In 1 year, the middle outcome is ${b['p50']:,.0f}; 8 in 10 simulated outcomes land between "
                         f"${b['p10']:,.0f} and ${b['p90']:,.0f}. Chance of being down after a year: "
                         f"{sim['loss_chance_1y'] * 100:.0f}%. (Simulated from 2 years of real daily moves, centered on "
                         "long-run average returns. Not a prediction.)")
        for sc in o.get("scenarios", []):
            y = sc["yours"]
            parts.append(f"- **{sc['name']}** (~{sc['odds_pct']}% chance, next 3 months): {y['ret_pct']:+.1f}% "
                         f"(${y['change']:+,.0f}); your plan {sc['plan']['ret_pct']:+.1f}%. {sc['story']} "
                         f"*Watch for:* {sc['watch_for']}")
    s = r.track_summary
    parts.append("## How past picks did")
    if s.get("count"):
        parts.append(f"{s['count']} past picks: average {_pct(s['avg_ret'])} vs the S&P 500's "
                     f"{_pct(s['avg_spy'])} over the same days; {s['beat_rate'] * 100:.0f}% beat it.")
        parts.append(_md_table(["Picked", "ETF", "Since", "S&P 500", "Idea"],
                               [[t.date, t.ticker, _pct(t.ret), _pct(t.spy_ret), t.headline] for t in r.track[:30]]))
    else:
        parts.append(f"{s.get('pending', 0)} past picks are waiting for the next trading day." if s.get("pending")
                     else "No past picks yet. The record starts tomorrow.")
    if r.notes:
        parts += ["## Notes", "\n".join(f"- {n}" for n in r.notes)]
    parts += [
        "## Details",
        "### Market and economy", "\n".join(f"- {x}" for x in r.macro.signals),
        "### Top ETFs by the numbers", _pipe_to_md(metrics_table(r.scored.head(15), columns=PICK_COLUMNS)),
        f"### All {len(r.headlines)} headlines read",
        "\n".join(f"- {h.id} [{h.title}]({h.link}) ({h.source})" if h.link else f"- {h.id} {h.title} ({h.source})"
                  for h in r.headlines) or "- none",
    ]
    if r.calls:
        parts += ["### Agent calls", _md_table(
            ["Agent", "Seconds", "Prompt tokens", "Output tokens", "Attempts"],
            [[c.agent, c.seconds, c.prompt_tokens, c.output_tokens, c.attempts] for c in r.calls])]
    parts.append(f"*Model `{r.model}` · market data as of {r.as_of} · {r.seconds:.0f}s*")
    return "\n\n".join(parts) + "\n"


def to_json(r: DailyPicks) -> dict:
    return {
        "generated": datetime.now().isoformat(timespec="seconds"),
        "day": r.day, "as_of": r.as_of, "model": r.model, "seconds": r.seconds,
        "picks": [asdict(p) for p in r.picks],
        "brief": r.brief.model_dump() if r.brief else None,
        "dropped": r.dropped,
        "headlines": [{"id": h.id, "title": h.title, "summary": h.summary, "source": h.source,
                       "published": h.published.isoformat(), "link": h.link} for h in r.headlines],
        "feed_errors": r.feed_errors,
        "track": [{k: clean(v) for k, v in asdict(t).items()} for t in r.track],
        "track_summary": {k: clean(v) for k, v in r.track_summary.items()},
        "signals": r.macro.signals,
        "leaderboard": [{"ticker": t, "name": r.scored.loc[t, "name"],
                         **{c: clean(float(r.scored.loc[t, c])) for c in ("quant_score", "ret_1w", "ret_1m",
                                                                         "ret_12m", "expense_pct")}}
                        for t in r.scored.index[:15]],
        "portfolio": r.portfolio,
        "outlook": r.outlook,
        "notes": r.notes,
        "calls": [asdict(c) for c in r.calls],
    }


REPORT_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{4}_[a-z]+\.(md|json)$")


def write_reports(r: DailyPicks, directory: Path) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    stem = f"{datetime.now():%Y-%m-%d_%H%M}_picks"
    md, js = directory / f"{stem}.md", directory / f"{stem}.json"
    md.write_text(render_markdown(r), encoding="utf-8")
    js.write_text(json.dumps(to_json(r), indent=2, default=str), encoding="utf-8")
    return md, js
