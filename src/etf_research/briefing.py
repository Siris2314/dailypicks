"""The news, synthesized: a morning briefing and an end-of-day wrap of finance and world news.

The news editor agent groups the day's headlines into a few points and must cite the headlines behind each.
Code turns those citations into numbered source links and drops any point that cites nothing it was shown,
so every line on the page can be traced to a real article. Market moves are computed from prices, not
written by the model.
"""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from .agents.editor import NewsEditor
from .config import Config
from .data.news import Headline, fetch_news
from .llm import LLM
from .pipeline import _clean_text
from .schemas import Briefing

log = logging.getLogger(__name__)

EDITION_NAMES = {"morning": "Morning briefing", "evening": "End of day"}
EDITION_PHRASE = {"morning": "morning briefing", "evening": "end-of-day wrap"}
SECTION_NAMES = {"markets": "Markets", "economy": "Economy and central banks", "world": "World",
                 "business": "Companies and industries"}
# headlines newer than this (hours) make up an edition, when there are enough of them
WINDOW_HOURS = {"morning": 16, "evening": 14}
MIN_HEADLINES = 12

MOVERS = [("SPY", "S&P 500"), ("QQQ", "Nasdaq 100"), ("DIA", "Dow"), ("IWM", "Small companies"),
          ("VXUS", "International stocks"), ("EEM", "Emerging markets"), ("BND", "US bonds"), ("GLD", "Gold"),
          ("USO", "Oil"), ("DX-Y.NYB", "US dollar"), ("^TNX", "10-year Treasury yield"), ("^VIX", "Fear index (VIX)")]
SECTORS = [("XLK", "Technology"), ("XLC", "Communication"), ("XLY", "Consumer discretionary"),
           ("XLP", "Consumer staples"), ("XLF", "Financials"), ("XLV", "Health care"), ("XLI", "Industrials"),
           ("XLE", "Energy"), ("XLB", "Materials"), ("XLU", "Utilities"), ("XLRE", "Real estate")]
MOVE_TICKERS = [t for t, _ in MOVERS + SECTORS]
FILE_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}-(morning|evening)\.(json|md)$")
_BRACKET_IDS = re.compile(r"\s*\[N\d+(?:\s*(?:,|and|&)\s*N\d+)*\]", re.I)


class BriefingError(RuntimeError):
    pass


def _clean(s: str) -> str:
    return _clean_text(_BRACKET_IDS.sub("", s or ""))


# ---------------------------------------------------------------- market moves

def with_intraday(daily: pd.DataFrame, intraday: pd.DataFrame) -> pd.DataFrame:
    """Yahoo often publishes a day's daily bar hours after the close; fill the gap with that day's last
    intraday price."""
    if intraday is None or intraday.empty:
        return daily
    idx = intraday.index
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_convert("America/New_York").tz_localize(None)
    last = intraday.set_axis(idx).groupby(idx.normalize()).last()  # last non-empty value per column and day
    out = daily.copy()
    for d, row in last.iterrows():
        for t, v in row.items():
            if t in out.columns and pd.notna(v) and (d not in out.index or pd.isna(out.at[d, t])):
                out.loc[d, t] = float(v)
    return out.sort_index()


def download_moves(tickers: list[str] = MOVE_TICKERS) -> pd.DataFrame:
    from .data.certs import yf_session
    from .data.market import download_prices
    import yfinance as yf

    daily = download_prices(tickers, "1mo")
    try:
        raw = yf.download(tickers, period="5d", interval="30m", auto_adjust=True, progress=False,
                          group_by="column", session=yf_session())
        if raw is not None and not raw.empty:
            daily = with_intraday(daily, raw["Close"] if isinstance(raw.columns, pd.MultiIndex) else raw)
    except Exception as exc:
        log.warning("intraday prices failed: %s", exc)
    return daily


def market_moves(prices: pd.DataFrame, today: datetime | None = None, completed_only: bool = False) -> dict | None:
    """One-day moves of the main markets and the 11 stock sectors. With completed_only (the morning edition),
    a row dated today is ignored, since the trading day is still under way or hasn't started."""
    if prices is None or prices.empty:
        return None
    if completed_only and today is not None:
        prices = prices[prices.index.date < today.date()]

    def last_two(t: str):
        if t not in prices.columns:
            return None
        s = prices[t].dropna()
        return (s.index[-1], float(s.iloc[-1]), float(s.iloc[-2])) if len(s) >= 2 else None

    items, sectors = [], []
    for t, label in MOVERS:
        r = last_two(t)
        if not r:
            continue
        d, last, prev = r
        item = {"ticker": t, "label": label, "date": d.date().isoformat(), "last": round(last, 2)}
        if t == "^TNX":
            item.update(kind="yield", change=round(last - prev, 3))       # percentage points
        elif t == "^VIX":
            item.update(kind="level", change=round(last - prev, 2))
        else:
            item.update(kind="price", change_pct=round((last / prev - 1) * 100, 2))
        items.append(item)
    for t, label in SECTORS:
        r = last_two(t)
        if r:
            sectors.append({"ticker": t, "label": label, "change_pct": round((r[1] / r[2] - 1) * 100, 2)})
    if not items:
        return None
    sectors.sort(key=lambda x: -x["change_pct"])
    dates = [i["date"] for i in items if i["kind"] == "price"] or [items[0]["date"]]
    return {"session": max(dates), "items": items, "sectors": sectors}


def moves_text(m: dict | None, today: str | None = None) -> str:
    if not m:
        return ""
    when = "" if today is None else (" (today)" if m["session"] == today else
                                     " (the latest trading day with prices; today's aren't in yet, or markets "
                                     "were closed today)")
    lines = [f"Trading day: {m['session']}{when}"]
    for i in m["items"]:
        if i["kind"] == "yield":
            bp = round(i["change"] * 100)
            lines.append(f"- {i['label']}: {i['last']:.2f}% ({f'{bp:+d} basis points' if bp else 'unchanged'})")
        elif i["kind"] == "level":
            lines.append(f"- {i['label']}: {i['last']:.1f} ({i['change']:+.1f})")
        else:
            fund = f" ({i['ticker']})" if i["ticker"].isalpha() else ""
            lines.append(f"- {i['label']}{fund}: {i['change_pct']:+.2f}%")
    if m["sectors"]:
        lines.append("- Sectors, best to worst: " + ", ".join(f"{s['label']} {s['change_pct']:+.1f}%"
                                                           for s in m["sectors"]))
    return "\n".join(lines)


# ---------------------------------------------------------------- headlines for an edition

def recent(headlines: list[Headline], edition: str, now: datetime) -> list[Headline]:
    """The edition's own window of news when it has enough headlines, otherwise everything read."""
    cutoff = now - timedelta(hours=WINDOW_HOURS[edition])
    fresh = [h for h in headlines if h.published >= cutoff]
    return fresh if len(fresh) >= MIN_HEADLINES else headlines


# ---------------------------------------------------------------- citations

def assemble(b: Briefing, headlines: list[Headline], edition: str, now: datetime,
             moves: dict | None) -> dict[str, Any]:
    """The model's briefing with its headline ids turned into numbered sources. Anything citing no headline
    it was shown is dropped."""
    hmap = {h.id: h for h in headlines}
    sources: list[dict[str, Any]] = []
    number: dict[str, int] = {}
    dropped = 0

    def cite(ids: list[str]) -> list[int]:
        out = []
        for i in dict.fromkeys(ids):
            h = hmap.get(i)
            if h is None:
                continue
            if i not in number:
                number[i] = len(sources) + 1
                sources.append({"n": number[i], "source": h.source, "title": h.title, "link": h.link,
                                "published": h.published.isoformat()})
            out.append(number[i])
        return out

    def lines(items) -> list[dict[str, Any]]:
        nonlocal dropped
        out = []
        for x in items:
            c, text = cite(x.headline_ids), _clean(x.text)
            if c and text:
                out.append({"text": text, "cites": c})
            else:
                dropped += 1
        return out

    summary_cites = cite(b.headline_ids)
    sections = []
    for key, name in SECTION_NAMES.items():
        points = []
        for p in b.points:
            if p.section != key:
                continue
            c = cite(p.headline_ids)
            if not c or not _clean(p.text):
                dropped += 1
                continue
            points.append({"title": _clean(p.title).rstrip(" .:;,"), "text": _clean(p.text), "cites": c})
        if points:
            sections.append({"key": key, "name": name, "points": points})
    return {
        "edition": edition, "label": EDITION_NAMES[edition], "date": now.date().isoformat(),
        "generated": now.isoformat(timespec="seconds"),
        "headline": _clean(b.headline), "summary": _clean(b.summary), "summary_cites": summary_cites,
        "sections": sections, "for_investors": lines(b.for_investors), "watch_next": lines(b.watch_next),
        "sources": sources, "moves": moves, "dropped": dropped,
        "read": {"headlines": len(headlines), "sources": len({h.source for h in headlines})},
    }


# ---------------------------------------------------------------- one edition, end to end

def build_briefing(cfg: Config, llm: LLM, edition: str, *, headlines: list[Headline] | None = None,
                   prices: pd.DataFrame | None = None, now: datetime | None = None,
                   progress: Callable[[str], None] = log.info) -> dict[str, Any]:
    if edition not in EDITION_NAMES:
        raise ValueError("edition must be morning or evening")
    started = time.monotonic()
    now = now or datetime.now().astimezone()
    notes: list[str] = []
    if headlines is None:
        progress(f"Reading the news from {len(cfg.news.feeds)} sources...")
        headlines, errors = fetch_news(cfg.news.feeds, cfg.news.max_age_hours, cfg.news.max_headlines,
                                       cfg.news.max_per_source)
        if errors:
            notes.append(f"Some news feeds didn't answer: {', '.join(errors)}.")
    headlines = recent(headlines, edition, now)
    if not headlines:
        raise BriefingError("No headlines could be read, so there is nothing to summarize.")

    progress("Checking how markets moved...")
    moves = None
    try:
        if prices is None:
            prices = download_moves()
        moves = market_moves(prices, now, completed_only=edition == "morning")
    except Exception as exc:  # the briefing is still useful without the numbers
        log.warning("market moves failed: %s", exc)
    if moves is None:
        notes.append("Market moves couldn't be downloaded; the briefing covers the news only.")

    progress(f"News editor is writing the {EDITION_PHRASE[edition]} from {len(headlines)} headlines...")
    b = NewsEditor(llm).run(edition, headlines, moves_text(moves, now.date().isoformat()),
                            now.strftime("%A, %B %d, %Y, %I:%M %p"))
    data = assemble(b, headlines, edition, now, moves)
    if data["dropped"]:
        notes.append(f"{data['dropped']} point(s) without a source were left out.")
    data["notes"] = notes
    data["model"] = getattr(getattr(llm, "cfg", None), "model", None)
    data["seconds"] = round(time.monotonic() - started, 1)
    return data


# ---------------------------------------------------------------- files

def briefings_dir(cfg: Config) -> Path:
    return cfg.base_dir / "briefings"


def save_briefing(cfg: Config, data: dict[str, Any]) -> Path:
    d = briefings_dir(cfg)
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{data['date']}-{data['edition']}.json"
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    path.with_suffix(".md").write_text(render_markdown(data), encoding="utf-8")
    return path


def load_briefing(cfg: Config, edition: str, day: str | None = None) -> dict[str, Any] | None:
    """The given day's edition, or the newest one."""
    d = briefings_dir(cfg)
    if not d.exists():
        return None
    files = [d / f"{day}-{edition}.json"] if day else sorted(d.glob(f"*-{edition}.json"), reverse=True)
    for p in files:
        if p.is_file() and FILE_NAME.match(p.name):
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
    return None


def _md_cites(data: dict[str, Any], cites: list[int]) -> str:
    by_n = {s["n"]: s for s in data["sources"]}
    parts = []
    for n in cites:
        s = by_n.get(n)
        if s:
            parts.append(f"[{s['source']}]({s['link']})" if s["link"] else s["source"])
    return f" ({', '.join(parts)})" if parts else ""


def render_markdown(data: dict[str, Any]) -> str:
    when = datetime.fromisoformat(data["generated"]).strftime("%A, %B %d, %Y, %I:%M %p")
    out = [f"# {data['label']}: {when}", "", f"**{data['headline']}**", "",
           data["summary"] + _md_cites(data, data["summary_cites"]), ""]
    m = data.get("moves")
    if m:
        out += [f"## How markets moved ({m['session']})", "", moves_text(m).split("\n", 1)[-1], ""]
    for s in data["sections"]:
        out += [f"## {s['name']}", ""]
        out += [f"- **{p['title']}.** {p['text']}{_md_cites(data, p['cites'])}" for p in s["points"]]
        out.append("")
    for title, key in (("What it means for ETF investors", "for_investors"), ("Watch next", "watch_next")):
        if data[key]:
            out += [f"## {title}", ""] + [f"- {x['text']}{_md_cites(data, x['cites'])}" for x in data[key]] + [""]
    out += ["## Sources", ""]
    out += [f"{s['n']}. {s['source']}: [{s['title']}]({s['link']})" if s["link"] else f"{s['n']}. {s['source']}: {s['title']}"
            for s in data["sources"]]
    return "\n".join(out) + "\n"


def notification_text(data: dict[str, Any]) -> tuple[str, str]:
    """Title and body for the desktop notification."""
    body = data["headline"]
    m = data.get("moves") or {}
    bits = []
    for i in m.get("items", []):
        if i["ticker"] in ("SPY", "QQQ"):
            bits.append(f"{i['label']} {i['change_pct']:+.1f}%")
        elif i["ticker"] == "^TNX":
            bits.append(f"10-yr yield {i['last']:.2f}%")
    if bits:
        body += "\n" + " · ".join(bits)
    return f"Daily Picks · {data['label']}", body
