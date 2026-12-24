"""Today's finance and world headlines from free RSS feeds (no API keys).

Feed text is untrusted: it's parsed with defusedxml, stripped of HTML, length-limited, and only ever shown
to the model as quoted data. Every headline gets a short id (N1, N2, ...) that the agents must cite.
"""
from __future__ import annotations

import html
import logging
import re
import ssl
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from defusedxml import ElementTree as ET

log = logging.getLogger(__name__)

USER_AGENT = "Mozilla/5.0 (compatible; etf-research news reader)"
MAX_FEED_BYTES = 3_000_000


@dataclass
class Headline:
    id: str
    title: str
    summary: str
    source: str
    published: datetime   # timezone-aware, UTC
    link: str

    def line(self) -> str:
        when = self.published.strftime("%b %d %H:%M UTC")
        s = f"[{self.id}] ({self.source}, {when}) {self.title}"
        return s + (f": {self.summary}" if self.summary else "")


_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


def _clean(text: str | None, limit: int) -> str:
    text = html.unescape(_TAG.sub(" ", html.unescape(text or "")))
    text = _WS.sub(" ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _child_text(el, *names: str) -> str:
    """The first non-empty child among names, in the order given (not document order: MarketWatch puts a
    non-URL <guid> before <link>)."""
    kids = list(el)
    for name in names:
        for c in kids:
            if _local(c.tag) == name:
                if name == "link" and c.get("href"):
                    return c.get("href")
                text = (c.text or "").strip()
                if text:
                    return text
    return ""


def _parse_date(text: str) -> datetime | None:
    text = (text or "").strip()
    if not text:
        return None
    try:
        d = parsedate_to_datetime(text)           # RSS: "Fri, 18 Dec 2026 23:36:00 GMT"
    except (TypeError, ValueError, IndexError):
        try:
            d = datetime.fromisoformat(text.replace("Z", "+00:00"))  # Atom: ISO 8601
        except ValueError:
            return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def parse_feed(xml: bytes, source: str) -> list[dict]:
    """RSS 2.0 or Atom -> list of {title, summary, link, published, source}. Bad items are skipped."""
    root = ET.fromstring(xml)
    items = [el for el in root.iter() if _local(el.tag) in ("item", "entry")]
    out = []
    for it in items:
        title = _clean(_child_text(it, "title"), 220)
        if not title:
            continue
        published = _parse_date(_child_text(it, "pubdate", "published", "updated", "date"))
        if published is None:
            continue
        link = _child_text(it, "link", "guid")
        out.append({
            "title": title,
            "summary": _clean(_child_text(it, "description", "summary"), 200),
            "link": link if link.startswith(("http://", "https://")) else "",
            "published": published,
            "source": source,
        })
    return out


def _fetch(source: str, url: str, timeout: float) -> list[dict]:
    # urllib + the default SSL context verifies certificates against the operating system's trust
    # store. (requests uses its own bundled list, which some security software's certificates aren't on.)
    if not url.startswith("https://"):
        raise ValueError("only https feeds are allowed")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"})
    with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()) as resp:
        body = resp.read(MAX_FEED_BYTES + 1)
    if len(body) > MAX_FEED_BYTES:
        raise ValueError("feed too large")
    return parse_feed(body, source)


def _norm(title: str) -> str:
    # Google News appends " - Publisher"; compare titles without it
    return re.sub(r"[^a-z0-9 ]", "", title.lower().rsplit(" - ", 1)[0])[:80]


def select_headlines(raw: list[dict], now: datetime, max_age_hours: float, max_total: int,
                     max_per_source: int) -> list[Headline]:
    """Recent and de-duplicated; takes the newest items from each source in turn so that one busy feed
    can't crowd out the others. Returned newest first, with ids N1..Nk."""
    cutoff = now - timedelta(hours=max_age_hours)
    seen: set[str] = set()
    by_source: dict[str, list[dict]] = {}
    for h in sorted(raw, key=lambda x: x["published"], reverse=True):
        if h["published"] < cutoff or h["published"] > now + timedelta(hours=1):
            continue
        key = _norm(h["title"])
        if key in seen:
            continue
        seen.add(key)
        if _norm(h["summary"]).startswith(key[:40]):
            h = {**h, "summary": ""}  # the summary only repeats the title (Google News does this)
        by_source.setdefault(h["source"], []).append(h)
    picked: list[dict] = []
    for rank in range(max_per_source):
        for items in by_source.values():
            if rank < len(items) and len(picked) < max_total:
                picked.append(items[rank])
    picked.sort(key=lambda x: x["published"], reverse=True)
    return [Headline(id=f"N{i}", **h) for i, h in enumerate(picked, 1)]


def fetch_news(feeds: dict[str, str], max_age_hours: float = 36, max_total: int = 60,
               max_per_source: int = 10, timeout: float = 15,
               now: datetime | None = None) -> tuple[list[Headline], list[str]]:
    """Headlines plus a list of feeds that failed. Never raises for a single bad feed."""
    now = now or datetime.now(timezone.utc)
    errors: list[str] = []

    def one(item):
        source, url = item
        try:
            return _fetch(source, url, timeout)
        except Exception as exc:
            errors.append(f"{source}: {type(exc).__name__}")
            log.warning("news feed %s failed: %s", source, exc)
            return []

    with ThreadPoolExecutor(max_workers=8) as pool:
        raw = [h for batch in pool.map(one, feeds.items()) for h in batch]
    return select_headlines(raw, now, max_age_hours, max_total, max_per_source), errors
