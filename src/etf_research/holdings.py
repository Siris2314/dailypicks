"""Your current investments: imported from a broker's CSV download (Vanguard or others) or typed in.

Only ticker, name, shares and value are kept. Account numbers and transaction history in the file are
ignored and never stored. Saved to holdings.json, which git ignores.
"""
from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

HOLDINGS_FILE = "holdings.json"
MAX_CSV_BYTES = 5_000_000

SYMBOL_COLS = ("symbol", "ticker", "ticker symbol", "security symbol")
SHARES_COLS = ("shares", "quantity", "qty", "units", "share quantity")
VALUE_COLS = ("total value", "market value", "current value", "value", "position value", "market value ($)")
NAME_COLS = ("investment name", "description", "security name", "name", "security description", "fund name")
PRICE_COLS = ("share price", "price", "last price", "current price", "nav")


@dataclass
class Position:
    ticker: str
    name: str = ""
    shares: float | None = None
    value: float | None = None
    cash: bool = False        # money market / sweep: counted in the total, left out of overlap


@dataclass
class Holdings:
    positions: list[Position] = field(default_factory=list)
    source: str = ""
    imported: str = ""

    @property
    def tickers(self) -> list[str]:
        return [p.ticker for p in self.positions if not p.cash]

    def total(self) -> float:
        return sum(p.value or 0 for p in self.positions)


def _num(s: str | None) -> float | None:
    if s is None:
        return None
    s = s.strip().replace("$", "").replace(",", "")
    if s.startswith("(") and s.endswith(")"):  # accounting negative
        s = "-" + s[1:-1]
    try:
        return float(s)
    except ValueError:
        return None


def _col(header: list[str], names: tuple[str, ...]) -> int | None:
    norm = [h.strip().lower() for h in header]
    for n in names:
        if n in norm:
            return norm.index(n)
    return None


TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")


def is_cash(ticker: str, name: str) -> bool:
    n = name.lower()
    return ("money market" in n or "cash" in n or "sweep" in n or
            (len(ticker) == 5 and ticker.endswith("XX")))  # e.g. VMFXX, SPAXX, SWVXX


def parse_csv(text: str) -> list[Position]:
    """Find every block in the file whose header has a symbol column plus shares or value columns
    (a Vanguard download has a holdings block followed by a transactions block, which is skipped
    because it has trade dates), and read its rows. Positions in several accounts are added up."""
    rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
    found: dict[str, Position] = {}
    i = 0
    while i < len(rows):
        header = rows[i]
        sym, shares, value = _col(header, SYMBOL_COLS), _col(header, SHARES_COLS), _col(header, VALUE_COLS)
        is_transactions = any(h.strip().lower() in ("trade date", "transaction type", "settlement date") for h in header)
        if sym is None or (shares is None and value is None) or is_transactions:
            i += 1
            continue
        name, price = _col(header, NAME_COLS), _col(header, PRICE_COLS)
        i += 1
        while i < len(rows) and any(c.strip() for c in rows[i]):
            r = rows[i]
            if _col(r, SYMBOL_COLS) is not None:   # another header row: let the outer loop handle it
                break
            get = (lambda k: r[k] if k is not None and k < len(r) else None)
            t = (get(sym) or "").strip().upper()
            if TICKER_RE.match(t):
                sh, val = _num(get(shares)), _num(get(value))
                px = _num(get(price))
                if val is None and sh is not None and px is not None:
                    val = sh * px
                nm = (get(name) or "").strip()
                p = found.get(t)
                if p is None:
                    found[t] = Position(ticker=t, name=nm, shares=sh, value=val, cash=is_cash(t, nm))
                else:  # same fund in another account
                    p.shares = (p.shares or 0) + (sh or 0) if (p.shares is not None or sh is not None) else None
                    p.value = (p.value or 0) + (val or 0) if (p.value is not None or val is not None) else None
            i += 1
    return [p for p in found.values() if (p.shares or 0) > 0 or (p.value or 0) > 0]


def fill_values(h: Holdings, prices: dict[str, float]) -> list[str]:
    """Positions entered as shares only get a value from the latest price. Returns tickers with no price."""
    missing = []
    for p in h.positions:
        if p.value is None and p.shares is not None:
            if p.cash:
                p.value = p.shares
            elif p.ticker in prices:
                p.value = round(p.shares * prices[p.ticker], 2)
            else:
                missing.append(p.ticker)
    return missing


def from_manual(rows: list[dict]) -> list[Position]:
    out: dict[str, Position] = {}
    for r in rows:
        t = str(r.get("ticker", "")).strip().upper()
        if not TICKER_RE.match(t):
            raise ValueError(f"not a ticker: {r.get('ticker')!r}")
        sh, val = _num(str(r.get("shares") or "")), _num(str(r.get("value") or ""))
        if (sh or 0) <= 0 and (val or 0) <= 0:
            raise ValueError(f"{t}: give a number of shares or a dollar value")
        out[t] = Position(ticker=t, shares=sh, value=val, cash=is_cash(t, ""))
    return list(out.values())


def holdings_path(base_dir: Path) -> Path:
    return Path(base_dir) / HOLDINGS_FILE


def load_holdings(base_dir: Path) -> Holdings | None:
    p = holdings_path(base_dir)
    if not p.exists():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return Holdings(positions=[Position(**x) for x in d.get("positions", [])],
                        source=d.get("source", ""), imported=d.get("imported", ""))
    except (OSError, ValueError, TypeError):
        return None


def save_holdings(base_dir: Path, h: Holdings) -> None:
    h.imported = h.imported or datetime.now().isoformat(timespec="seconds")
    p = holdings_path(base_dir)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(h), indent=2), encoding="utf-8")
    tmp.replace(p)


def clear_holdings(base_dir: Path) -> None:
    holdings_path(base_dir).unlink(missing_ok=True)
