"""Holdings import and the overlap finder, with made-up holdings and fund data (no network)."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from etf_research.holdings import Holdings, Position, fill_values, from_manual, load_holdings, parse_csv, save_holdings
from etf_research.overlap import Profile, analyze, duplicates_of_holdings

VANGUARD_CSV = """\ufeffAccount Number,Investment Name,Symbol,Shares,Share Price,Total Value,
11111111,VANGUARD S&P 500 ETF,VOO,10,500.00,5000.00,
11111111,VANGUARD FEDERAL MONEY MARKET FUND,VMFXX,250.5,1.00,250.50,
22222222,VANGUARD S&P 500 ETF,VOO,2,500.00,1000.00,
22222222,"VANGUARD TOTAL STOCK MKT IDX ADM",VTSAX,20,140.00,2800.00,


Account Number,Trade Date,Settlement Date,Transaction Type,Transaction Description,Investment Name,Symbol,Shares,Share Price,Principal Amount,
11111111,2026-12-01,2026-12-02,Buy,Buy,VANGUARD S&P 500 ETF,VOO,1,500.00,-500.00,
"""


def test_parse_vanguard_download_ignores_accounts_and_transactions():
    pos = {p.ticker: p for p in parse_csv(VANGUARD_CSV)}
    assert set(pos) == {"VOO", "VMFXX", "VTSAX"}
    assert pos["VOO"].shares == 12 and pos["VOO"].value == 6000, "same fund in two accounts is added up"
    assert pos["VMFXX"].cash and not pos["VOO"].cash
    assert not any("11111111" in str(vars(p)) for p in pos.values()), "account numbers are never kept"


def test_parse_other_broker_layouts():
    csv1 = "Ticker,Description,Quantity,Price,Market Value\nSCHD,Schwab Dividend,10,$27.00,\"$270.00\"\nCASH,Cash,,,(5.00)\n"
    assert [(p.ticker, p.value) for p in parse_csv(csv1)] == [("SCHD", 270.0)]
    csv2 = "Symbol,Quantity\nqqq,3\n"   # shares only: priced later
    assert [(p.ticker, p.shares, p.value) for p in parse_csv(csv2)] == [("QQQ", 3.0, None)]
    assert parse_csv("Date,Amount\n2026-01-01,5\n") == []


def test_manual_entry_and_values(tmp_path):
    with pytest.raises(ValueError):
        from_manual([{"ticker": "not a ticker!", "shares": 1}])
    with pytest.raises(ValueError):
        from_manual([{"ticker": "VTI"}])
    h = Holdings(from_manual([{"ticker": "vti", "shares": "2"}, {"ticker": "GLD", "value": "1,000"}]), source="hand")
    assert fill_values(h, {"VTI": 300.0}) == []
    assert {p.ticker: p.value for p in h.positions} == {"VTI": 600.0, "GLD": 1000.0}
    save_holdings(tmp_path, h)
    assert load_holdings(tmp_path).positions == h.positions


def _prices():
    rng = np.random.default_rng(1)
    idx = pd.bdate_range("2025-06-02", periods=300)
    m = rng.normal(0, 0.01, 300)
    other = rng.normal(0, 0.01, 300)
    cols = {"VOO": m, "VTSAX": m + rng.normal(0, 0.0005, 300), "QQQ": 0.9 * m + 0.3 * rng.normal(0, 0.01, 300),
            "SCHD": 0.3 * m + 0.9 * other, "BND": rng.normal(0, 0.003, 300), "AAPL": 0.6 * m + 0.8 * rng.normal(0, 0.01, 300)}
    return pd.DataFrame({k: 100 * np.exp(np.cumsum(v)) for k, v in cols.items()}, index=idx)


TECH = {"technology": 0.32, "financial_services": 0.13, "healthcare": 0.10, "consumer_cyclical": 0.10,
        "communication_services": 0.09, "industrials": 0.09, "consumer_defensive": 0.06, "energy": 0.04,
        "utilities": 0.02, "realestate": 0.02, "basic_materials": 0.02}
PROFILES = {
    "VOO": Profile("VOO", "fund", {"AAPL": 0.07, "NVDA": 0.07, "MSFT": 0.06}, {"AAPL": "Apple"}, TECH),
    "VTSAX": Profile("VTSAX", "fund", {"AAPL": 0.06, "NVDA": 0.06, "MSFT": 0.05}, {"AAPL": "Apple"}, TECH),
    "QQQ": Profile("QQQ", "fund", {"AAPL": 0.09, "NVDA": 0.09, "MSFT": 0.08}, {"AAPL": "Apple"},
                   {"technology": 0.6, "communication_services": 0.2, "consumer_cyclical": 0.2}),
    "SCHD": Profile("SCHD", "fund", {"PG": 0.04, "HD": 0.04}, {}, {"consumer_defensive": 0.4, "energy": 0.3, "healthcare": 0.3}),
    "BND": Profile("BND", "bond_or_other"),
    "AAPL": Profile("AAPL", "stock", {"AAPL": 1.0}, {"AAPL": "Apple"}, {"technology": 1.0}),
}


def holdings(**vals):
    return Holdings([Position(t, value=v) for t, v in vals.items()] + [Position("VMFXX", value=500, cash=True)])


def test_finds_duplicates_shared_companies_and_sectors():
    r = analyze(holdings(VOO=10000, VTSAX=5000, QQQ=4000, SCHD=2500, BND=2000, AAPL=1000), PROFILES, _prices())
    verdict = {(p.a, p.b): p.verdict for p in r.pairs}
    assert verdict[("VOO", "VTSAX")] == "near_duplicate"
    assert verdict[("VOO", "QQQ")] == "heavy"
    assert verdict[("VOO", "SCHD")] == "ok"
    assert not any("BND" in (p.a, p.b) for p in r.pairs), "bond funds are left out of stock overlap"
    kinds = [f.kind for f in r.findings]
    assert kinds[0] == "duplicate" and "stock" in kinds and "sector" in kinds
    apple = next(f for f in r.findings if f.kind == "stock")
    assert "You own Apple directly and through VOO, VTSAX and QQQ" in apple.detail
    assert r.cash == 500 and r.invested == 24500 and r.stocks[0]["ticker"] == "AAPL"
    assert r.sectors[0]["sector"] == "technology"


def test_well_diversified_has_no_findings():
    r = analyze(holdings(VOO=5000, SCHD=4000, BND=6000), PROFILES, _prices())
    assert [f for f in r.findings if f.kind in ("duplicate", "overlap")] == []


def test_duplicates_of_holdings_for_picks():
    p = _prices()
    assert duplicates_of_holdings(["VTSAX", "SCHD", "VOO"], ["VOO"], p) == {"VTSAX": "VOO"}


def test_advice_label_matches_what_it_says():
    from etf_research.agents.overlap import OverlapAnalyst
    from etf_research.schemas import OverlapAdvice, OverlapReview

    class LLM:
        def structured(self, **kw):
            return OverlapReview(summary="s", advice=[
                OverlapAdvice(tickers=["VOO"], action="keep", advice="Sell VOO and keep VTI."),
                OverlapAdvice(tickers=["QQQ"], action="keep", advice="Consider reducing QQQ over time."),
                OverlapAdvice(tickers=["BND"], action="keep", advice="Keep BND as your bonds.")])

    r = analyze(holdings(VOO=10000, VTSAX=5000, QQQ=4000, BND=2000), PROFILES, _prices())
    out = OverlapAnalyst(LLM()).run(r, "table")
    assert [a.action for a in out.advice] == ["consolidate", "trim", "keep"]
