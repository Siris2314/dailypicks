"""Daily picks: market data + today's news -> news analyst -> picker -> skeptic -> 1-2 ETFs to buy today.

Every number is computed in code; the agents read it, explain it and decide. Code then enforces the rules:
only listed, affordable ETFs; no two picks that move together; and a plain broad-market fallback when no
news-driven idea survives the skeptic.
"""
from __future__ import annotations

import logging
import math
import re
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable

import pandas as pd

from .agents import NewsAnalyst, Picker, Skeptic
from .agents.base import TABLE_COLUMNS, metrics_table
from .config import Config, Universe, load_universe
from .data.cache import DiskCache
from .data.macro import MacroSnapshot, build_macro_snapshot
from .data.market import MarketData, fetch_market_data
from .data.news import Headline, fetch_news
from .history import TrackRow, recent_tickers, track_record
from .holdings import Holdings
from .allocation import core_equivalents
from .overlap import duplicates_of_holdings
from .llm import LLM, LLMError, model_name
from .metrics import compute_metrics, correlation_matrix
from .schemas import NewsBrief, Pick
from .scoring import score

log = logging.getLogger(__name__)
OVERLAP_CORR = 0.90   # two picks this correlated are really one bet
_ID_PAREN = re.compile(r"\s*\((?:headlines?\s+)?N\d+(?:\s*(?:,|and|&)\s*N\d+)*\)", re.I)
_ID_WORDS = re.compile(r"\bheadlines?\s+N\d+(?:\s*(?:,|and|&)\s*N\d+)*", re.I)


def _headline(p: Pick, name: str) -> str:
    """The card's one-line reason. If the model only wrote the fund's name (or a few words), use the first
    sentence of its reasoning instead."""
    h = _clean_text(p.headline)

    def norm(x: str) -> str:
        return " ".join(re.sub(r"[^a-z0-9]+", " ", x.lower()).split())

    words = set(norm(h).split()) - {"etf", "fund", "the", "a"}
    just_the_name = words <= set(norm(name).split()) | set(norm(p.ticker).split())
    if len(norm(h).split()) < 5 or just_the_name or norm(h) in norm(p.what_it_is):
        first = re.split(r"(?<=[.!?])\s+", _clean_text(p.why_today), maxsplit=1)[0]
        return first or h
    return h


def _why(why_today: str, headline: str) -> str:
    """The explanation under the headline, without repeating the headline as its first sentence."""
    why = _clean_text(why_today)
    first, _, rest = why.partition(". ")
    def norm(x: str) -> str:
        return " ".join(re.sub(r"[^a-z0-9]+", " ", x.lower()).split())
    return rest.strip() if rest and norm(first) == norm(headline) else why


_ABOUT_YOU = re.compile(r"\b(you|your|you've|you're)\b.{0,40}\b(own|owns|hold|holds|holding|holdings|portfolio|"
                        r"already have|exposure)\b|\b(own|hold)\b.{0,15}\b(heavily|already)\b", re.I)


def public_text(text: str, held: list[str], ticker: str = "") -> str:
    """The explanation without sentences about the investor's own holdings, for emails and shared PDFs."""
    names = [t for t in held if t and t != ticker]
    held_re = re.compile(r"\b(" + "|".join(map(re.escape, names)) + r")\b") if names else None
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    keep = [p for p in parts if not _ABOUT_YOU.search(p) and not (held_re and held_re.search(p))]
    return " ".join(keep).strip()


def _clean_text(s: str) -> str:
    """Remove headline ids (N12) the model sometimes leaks into reader-facing text."""
    return _ID_WORDS.sub("today's headlines", _ID_PAREN.sub("", s)).strip()
SCORE_PROFILE = "moderate"


@dataclass
class DataBundle:
    universe: Universe
    market: MarketData
    macro: MacroSnapshot
    metrics: pd.DataFrame     # every downloaded ticker, benchmarks included
    scored: pd.DataFrame      # eligible ETFs only, best quant score first
    skipped_for_fees: list[str] = field(default_factory=list)

    @property
    def as_of(self) -> str:
        return self.market.as_of.date().isoformat()

    def price(self, t: str) -> float | None:
        return float(self.metrics.loc[t, "price"]) if t in self.metrics.index else None


def load_data(cfg: Config, extra_tickers: list[str] | None = None, refresh: bool = False,
              progress: Callable[[str], None] = log.info) -> DataBundle:
    universe = load_universe(cfg.path(cfg.data.universe_file))
    cache = DiskCache(cfg.path(cfg.data.cache_dir), cfg.data.cache_ttl_hours, enabled=not refresh)
    tickers = universe.tickers + universe.benchmarks + ["SPY"] + list(extra_tickers or [])
    progress(f"Downloading prices for {len(set(tickers))} ETFs...")
    market = fetch_market_data(tickers, cfg.data.history_period, cache)
    progress("Downloading economic data (interest rates, inflation, jobs, VIX)...")
    sectors = next((b.tickers for b in universe.buckets if b.key == "us_sectors"), [])
    macro = build_macro_snapshot(cache, market.prices, sectors)
    metrics = compute_metrics(market.prices, market.info, macro.risk_free_rate)
    eligible, pricey = [], []
    for t in universe.tickers:
        if t not in metrics.index:
            continue
        fee = metrics.loc[t, "expense_pct"]
        (pricey if not math.isnan(fee) and fee > cfg.picks.max_fee_pct else eligible).append(t)
    if not eligible:
        raise ValueError("No ETFs left after the fee limit; check universe.toml and picks.max_fee_pct.")
    scored = score(metrics.loc[eligible], SCORE_PROFILE, macro.risk_free_rate)
    return DataBundle(universe=universe, market=market, macro=macro, metrics=metrics, scored=scored,
                      skipped_for_fees=pricey)


# ---------------------------------------------------------------- result

@dataclass
class PickOut:
    ticker: str
    name: str
    group: str
    headline: str
    why_today: str
    what_it_is: str
    risk: str
    horizon: str
    conviction: int
    headline_ids: list[str]
    price: float | None
    numbers: dict[str, float | None]
    basis: str = "news"   # news (cites headlines) | market (fits today's market) | numbers | default
    chart: list[list] = field(default_factory=list)   # [[iso date, close], ...] for the last ~3 months
    why_public: str = ""      # why_today without anything about your holdings, for emails and shared PDFs
    fit: dict | None = None   # how it fits what you own (see fit.py); None without holdings


@dataclass
class DailyPicks:
    day: str
    as_of: str
    model: str
    brief: NewsBrief | None
    picks: list[PickOut]
    dropped: list[dict[str, str]]
    headlines: list[Headline]
    feed_errors: list[str]
    macro: MacroSnapshot
    scored: pd.DataFrame
    track: list[TrackRow]
    track_summary: dict[str, Any]
    portfolio: dict[str, Any] | None = None      # holdings + overlap report + review, when holdings exist
    outlook: dict[str, Any] | None = None        # statistical range + news-driven scenarios
    spy_price: float | None = None
    notes: list[str] = field(default_factory=list)
    calls: list = field(default_factory=list)
    seconds: float = 0.0


NUMBER_COLS = ["ret_1w", "ret_1m", "ret_12m", "vol_12m", "vs_sma200", "rsi14", "expense_pct", "yield_pct",
               "quant_score"]


def _numbers(scored: pd.DataFrame, metrics: pd.DataFrame, t: str) -> dict[str, float | None]:
    src = scored if t in scored.index else metrics
    out = {}
    for c in NUMBER_COLS:
        v = src.loc[t, c] if (t in src.index and c in src.columns) else None
        out[c] = None if v is None or (isinstance(v, float) and math.isnan(v)) else float(v)
    return out


def _chart(prices: pd.DataFrame, t: str, days: int = 63) -> list[list]:
    if t not in prices.columns:
        return []
    s = prices[t].dropna().iloc[-days:]
    return [[d.date().isoformat(), round(float(v), 2)] for d, v in s.items()]


def _fallback_pick(cfg: Config, data: DataBundle) -> Pick | None:
    t = next((t for t in cfg.picks.fallback if t in data.metrics.index), None)
    if t is None:
        return None
    return Pick(
        ticker=t, headline="No news-driven idea passed today's checks, so today's pick is the broad US stock market.",
        why_today="When there's no clear opportunity in the news, adding to a low-cost fund that owns hundreds "
                  "of large US companies is the steady default.",
        what_it_is=str(data.metrics.loc[t, "name"] or t),
        risk="It moves with the whole stock market and can fall 20% or more in a bad year.",
        horizon="years", conviction=3, headline_ids=[])


def _by_numbers(data: DataBundle, t: str) -> Pick:
    """A pick the code makes from the numbers alone, described honestly as such."""
    m = data.scored.loc[t]
    name = str(m["name"] or t)
    vol = m["vol_12m"] * 100 if not math.isnan(m["vol_12m"]) else None
    trend = "above" if m["vs_sma200"] >= 0 else "below"
    return Pick(
        ticker=t, headline=f"A steady second pick: {name} is one of today's strongest funds by the numbers.",
        why_today=(f"No second news-driven idea passed today's checks, so this pick comes from the numbers. "
                   f"It's up {m['ret_3m'] * 100:+.1f}% over 3 months and {m['ret_12m'] * 100:+.1f}% over a year, "
                   f"trades {trend} its long-term average, and charges {m['expense_pct']:.2f}% a year."),
        what_it_is=name,
        risk=(f"Its price typically swings about {vol:.0f}% in a year, so a loss of that size in a bad year is "
              f"possible." if vol else "Its price can fall with its market."),
        horizon="months", conviction=2, headline_ids=[])


def _without_overlaps(picks: list[Pick], prices: pd.DataFrame, notes: list[str]) -> list[Pick]:
    if len(picks) < 2:
        return picks
    corr = correlation_matrix(prices, [p.ticker for p in picks])
    kept: list[Pick] = []
    for p in picks:
        clash = next((k for k in kept if p.ticker in corr.columns and k.ticker in corr.columns
                      and corr.loc[p.ticker, k.ticker] >= OVERLAP_CORR), None)
        if clash:
            notes.append(f"Dropped {p.ticker}: it moves almost exactly like {clash.ticker} "
                         f"(correlation {corr.loc[p.ticker, clash.ticker]:.2f}), so it would be the same bet twice.")
        else:
            kept.append(p)
    return kept


def run_picks(cfg: Config, llm: LLM, data: DataBundle | None = None, headlines: list[Headline] | None = None,
              history: dict[str, Any] | None = None, today: date | None = None, refresh: bool = False,
              holdings: Holdings | None = None,
              progress: Callable[[str], None] = log.info) -> DailyPicks:
    started = time.monotonic()
    cfg.validate()
    today = today or date.today()
    history = history or {"picks": [], "last_run": None}
    held = holdings.tickers if holdings else []
    core_funds = list(cfg.plan.core.values())
    data = data or load_data(cfg, [p["ticker"] for p in history["picks"]] + held + core_funds, refresh=refresh,
                             progress=progress)
    as_of, notes = data.as_of, []
    if data.market.missing:
        notes.append(f"No price data for: {', '.join(data.market.missing)}.")
    notes += [f"Data issue: {e}" for e in data.macro.errors]

    feed_errors: list[str] = []
    if headlines is None:
        progress(f"Reading the news from {len(cfg.news.feeds)} sources...")
        headlines, feed_errors = fetch_news(cfg.news.feeds, cfg.news.max_age_hours, cfg.news.max_headlines,
                                            cfg.news.max_per_source)
    if feed_errors:
        notes.append(f"Some news feeds didn't answer: {', '.join(feed_errors)}.")
    hmap = {h.id: h for h in headlines}

    # 1. what's going on
    brief: NewsBrief | None = None
    if headlines:
        progress(f"News analyst is reading {len(headlines)} headlines...")
        bench = [t for t in data.universe.benchmarks if t in data.metrics.index]
        cols = [c for c in TABLE_COLUMNS if c[0] in ("ret_1m", "ret_3m", "ret_12m", "vs_sma200")]
        cross = metrics_table(data.metrics.loc[bench], columns=cols, with_flags=False) if bench else "n/a"
        try:
            brief = NewsAnalyst(llm).run(headlines, data.macro, cross, today.isoformat(), as_of)
            brief.themes.sort(key=lambda t: -t.importance)  # most important first, whatever order it wrote
        except LLMError as exc:
            log.warning("%s", exc)
            notes.append(f"The news analyst failed ({exc}); picks are based on market numbers only.")
    else:
        notes.append("No headlines could be read today; picks are based on market numbers only.")

    # your holdings: check them for overlap, and tell the picker what you already own
    portfolio = None
    owned_text = ""
    if holdings and held:
        from .portfolio import full_check, holdings_table
        progress("Overlap analyst is checking your holdings...")
        try:
            portfolio = full_check(cfg, llm, holdings, data.market.prices)
            owned_text = holdings_table(holdings, portfolio["report"]["total"], amounts=getattr(llm, "local", True))
        except Exception as exc:  # holdings trouble must never block the picks
            log.warning("holdings check failed: %s", exc)
            notes.append(f"Couldn't check your holdings today ({type(exc).__name__}).")

    # where the money could go: statistical range + the scenario analyst's three scenarios
    outlook = None
    try:
        from .outlook import build_outlook
        outlook = build_outlook(cfg, llm, data.market.prices, data.macro.risk_free_rate, brief, headlines,
                                portfolio, today.isoformat(), as_of, progress)
        notes += outlook.pop("notes", [])
    except Exception as exc:  # the forecast must never block the picks
        log.warning("forecast failed: %s", exc, exc_info=True)
        notes.append(f"Couldn't build today's forecast ({type(exc).__name__}).")

    # picks are ideas for the satellite slice: funds that just copy a core fund don't belong there
    core_like = core_equivalents(list(data.scored.index), cfg.plan.core, data.market.prices)

    # how each fund fits what you own: duplicates and heavy overlaps are kept out, and with two picks a day
    # at least one must diversify; adding to a fund you own stays allowed
    from .fit import BLOCKING
    fits: dict = {}
    fit_summary = ""
    if holdings and held:
        progress("Checking how each fund fits what you own...")
        try:
            from .fit import assess_candidates
            fits, fit_summary = assess_candidates(cfg, holdings, data.market.prices, list(data.scored.index))
        except Exception as exc:  # never block the picks
            log.warning("portfolio fit failed: %s", exc, exc_info=True)
            notes.append(f"Couldn't check how today's funds fit your portfolio ({type(exc).__name__}).")
    blocked = {t: f.reason for t, f in fits.items() if f.label in BLOCKING}
    if fits and len([t for t in data.scored.index if t not in blocked and t not in core_like]) < 3 * cfg.picks.per_day:
        blocked = {t: r for t, r in blocked.items() if fits[t].label == "duplicate"}  # you hold nearly everything

    def diversifies(t: str) -> bool:
        return t in fits and fits[t].label == "diversifies"

    must_diversify = bool(fits) and cfg.picks.per_day > 1 and any(
        diversifies(t) for t in data.scored.index if t not in core_like)
    need_diversifier = False

    # 2-3. pick, challenge, and ask again for any slot the skeptic emptied
    want = cfg.picks.per_day
    recent = recent_tickers(history, today)
    dropped: list[dict[str, str]] = []
    avoid: dict[str, str] = {}
    final: list[Pick] = []
    basis: dict[str, str] = {}
    for round_ in (1, 2):
        need = want - len(final)
        if need <= 0:
            break
        taken = set(avoid) | {p.ticker for p in final} | core_like | set(blocked)
        table = data.scored.drop(index=[t for t in taken if t in data.scored.index])
        if need_diversifier:
            table = table.loc[[t for t in table.index if diversifies(t)]]
        if fits:
            table = table.assign(fit=[fits[t].short() if t in fits else "unknown" for t in table.index])
        if table.empty:
            break
        progress("Picker is choosing today's ETFs..." if round_ == 1 else f"Picker is finding {need} more...")
        try:
            new = Picker(llm).run(brief, table, need, today.isoformat(), as_of, list(hmap), recent, avoid,
                                  already=[p.ticker for p in final], owned=owned_text, portfolio_note=fit_summary,
                                  must_diversify=must_diversify, only_diversifying=need_diversifier).picks[:need]
        except LLMError as exc:
            log.warning("%s", exc)
            notes.append(f"The picker failed ({exc}).")
            break
        new = _without_overlaps(final + new, data.market.prices, notes)[len(final):]
        dups = duplicates_of_holdings([p.ticker for p in new], held, data.market.prices)
        for p in [p for p in new if p.ticker in dups]:
            reason = f"It moves almost exactly like {dups[p.ticker]}, which you already own."
            dropped.append({"ticker": p.ticker, "idea": p.headline, "reason": reason})
            avoid[p.ticker] = reason
        new = [p for p in new if p.ticker not in dups]
        for p in [p for p in new if p.ticker in blocked]:  # only if the screen was relaxed above
            dropped.append({"ticker": p.ticker, "idea": p.headline, "reason": blocked[p.ticker]})
            avoid[p.ticker] = blocked[p.ticker]
        new = [p for p in new if p.ticker not in blocked]
        if must_diversify and not any(diversifies(p.ticker) for p in final + new) and len(final) + len(new) >= want:
            keep = new[:max(0, want - 1 - len(final))]   # keep the best idea; the last slot must diversify
            for p in new[len(keep):]:
                reason = ("Your other pick already overlaps with what you own, so this slot goes to a fund "
                          "that adds something new.")
                dropped.append({"ticker": p.ticker, "idea": p.headline, "reason": reason})
                avoid[p.ticker] = reason
            new = keep
        if not new:
            need_diversifier = must_diversify and not any(diversifies(p.ticker) for p in final)
            continue
        progress("Skeptic is checking the picks...")
        try:
            review = Skeptic(llm).run(new, data.scored, hmap, today.isoformat(), as_of)
        except LLMError as exc:
            log.warning("%s", exc)
            notes.append(f"The skeptic failed ({exc}); some picks weren't double-checked.")
            final += new
            continue
        verdicts = {c.ticker: c for c in review.checks}
        for p in new:
            if verdicts[p.ticker].verdict == "drop":
                dropped.append({"ticker": p.ticker, "idea": p.headline, "reason": verdicts[p.ticker].reason})
                avoid[p.ticker] = verdicts[p.ticker].reason
            else:
                final.append(p)
        need_diversifier = must_diversify and not any(diversifies(p.ticker) for p in final)

    # 4. never leave a slot empty: the broad market first, then the strongest non-overlapping fund
    if not final:
        fb = _fallback_pick(cfg, data)
        if fb is not None and fb.ticker in blocked:
            fb = None   # it would duplicate what you own; fill the slot by the numbers below instead
        if fb is not None:
            final.append(fb)
            basis[fb.ticker] = "default"
    for t in data.scored.index:
        if len(final) >= want:
            break
        if t in avoid or t in core_like or t in {p.ticker for p in final} or data.scored.loc[t, "rsi14"] >= 70:
            continue
        if held and duplicates_of_holdings([t], held, data.market.prices):
            continue
        if t in blocked or (must_diversify and len(final) == want - 1 and not diversifies(t)
                            and not any(diversifies(p.ticker) for p in final)):
            continue
        if len(_without_overlaps(final + [_by_numbers(data, t)], data.market.prices, [])) > len(final):
            final.append(_by_numbers(data, t))
            basis[t] = "numbers"
    if not final and (fb := _fallback_pick(cfg, data)) is not None:
        final.append(fb)   # last resort, even if you already own something like it
        basis[fb.ticker] = "default"
    if not final:
        raise ValueError("No pick could be made: no fallback fund has price data.")

    out = []
    for p in final:
        b = data.universe.bucket_of(p.ticker)
        ids = [i for i in p.headline_ids if i in hmap]
        kind = basis.get(p.ticker) or ("news" if ids else "market")
        name = str(data.metrics.loc[p.ticker, "name"] or "") if p.ticker in data.metrics.index else ""
        out.append(PickOut(
            ticker=p.ticker, name=name,
            group=b.name if b else "", headline=(h := _headline(p, name)), why_today=_why(p.why_today, h),
            what_it_is=_clean_text(p.what_it_is), risk=_clean_text(p.risk), horizon=p.horizon,
            conviction=p.conviction,
            headline_ids=ids, price=data.price(p.ticker),
            numbers=_numbers(data.scored, data.metrics, p.ticker), basis=kind,
            chart=_chart(data.market.prices, p.ticker),
            why_public=public_text(_why(p.why_today, h), held, p.ticker) or h,
            fit=fits[p.ticker].to_dict() if p.ticker in fits else None))

    prices_now = {t: float(v) for t, v in data.metrics["price"].items()}
    track, summary = track_record(history, prices_now, data.price("SPY"), today, as_of)
    return DailyPicks(
        day=today.isoformat(), as_of=as_of, model=model_name(cfg), brief=brief, picks=out, dropped=dropped,
        headlines=headlines, feed_errors=feed_errors, macro=data.macro, scored=data.scored, track=track,
        track_summary=summary, portfolio=portfolio, outlook=outlook, spy_price=data.price("SPY"), notes=notes, calls=list(getattr(llm, "calls", [])),
        seconds=round(time.monotonic() - started, 1))
