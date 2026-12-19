"""ETF prices, fund facts and headlines from Yahoo Finance (via yfinance)."""
from __future__ import annotations

import logging
import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import pandas as pd

from .cache import DiskCache
from .certs import yf_session

log = logging.getLogger(__name__)


@dataclass
class FundInfo:
    ticker: str
    name: str = ""
    category: str = ""
    expense_ratio_pct: float | None = None   # e.g. 0.09 means 0.09 % per year
    aum_usd: float | None = None
    yield_pct: float | None = None
    pe: float | None = None




@dataclass
class MarketData:
    prices: pd.DataFrame                     # adjusted closes, index = date, columns = tickers
    info: dict[str, FundInfo]
    missing: list[str] = field(default_factory=list)

    @property
    def as_of(self) -> pd.Timestamp:
        return self.prices.index[-1]


def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


def download_prices(tickers: list[str], period: str, threads: bool = True) -> pd.DataFrame:
    import yfinance as yf

    raw = yf.download(
        tickers, period=period, interval="1d", auto_adjust=True,
        progress=False, threads=threads, group_by="column", session=yf_session(),
    )
    if raw is None or raw.empty:
        raise RuntimeError("Yahoo Finance returned no price data (network blocked or rate limited?)")
    if isinstance(raw.columns, pd.MultiIndex):
        close = raw["Close"]
    else:  # single ticker, flat columns
        close = raw[["Close"]].rename(columns={"Close": tickers[0]})
    close = close.copy()
    close.index = pd.to_datetime(close.index).tz_localize(None)
    close = close.dropna(how="all").sort_index()
    return close.astype(float)


def _fund_info(ticker: str) -> FundInfo:
    import yfinance as yf

    try:
        info = yf.Ticker(ticker, session=yf_session()).info or {}
    except Exception as exc:  # network errors, delisted symbols, rate limits
        log.warning("no fund info for %s: %s", ticker, exc)
        return FundInfo(ticker=ticker)
    expense = _num(info.get("netExpenseRatio"))  # already in percent units
    if expense is None and _num(info.get("annualReportExpenseRatio")) is not None:
        expense = _num(info.get("annualReportExpenseRatio")) * 100  # fraction -> percent
    y = _num(info.get("yield"))
    return FundInfo(
        ticker=ticker,
        name=info.get("longName") or info.get("shortName") or "",
        category=info.get("category") or "",
        expense_ratio_pct=expense,
        aum_usd=_num(info.get("totalAssets")),
        yield_pct=None if y is None else y * 100,
        pe=_num(info.get("trailingPE")),
    )


def fetch_market_data(tickers: list[str], period: str, cache: DiskCache) -> MarketData:
    tickers = sorted(set(tickers))
    key = f"prices:{period}:{','.join(tickers)}"
    prices = cache.get_or_set(key, lambda: download_prices(tickers, period))

    def absent(df: pd.DataFrame) -> list[str]:
        return [t for t in tickers if t not in df.columns or df[t].notna().sum() == 0]

    if absent(prices):
        # parallel downloads occasionally drop a ticker (e.g. yfinance's cache file is briefly locked);
        # retry those one at a time. Not cached, so a gap in a cached download is filled on the next run.
        try:
            extra = download_prices(absent(prices), period, threads=False)
            got = [t for t in extra.columns if extra[t].notna().any()]
            if got:
                prices = prices.drop(columns=[t for t in got if t in prices.columns]).join(extra[got], how="outer")
                log.info("recovered prices for %s on retry", ", ".join(got))
        except Exception as exc:
            log.info("retry of missing tickers failed: %s", exc)
    missing = absent(prices)
    present = [t for t in tickers if t not in missing]
    if missing:
        log.warning("no price history for: %s (they will be skipped)", ", ".join(missing))
    prices = prices[present]

    def load_info() -> dict[str, FundInfo]:
        with ThreadPoolExecutor(max_workers=6) as pool:
            return {fi.ticker: fi for fi in pool.map(_fund_info, present)}

    info = cache.get_or_set(f"info:{','.join(present)}", load_info)
    return MarketData(prices=prices, info=info, missing=missing)
