"""ETF checks and the market-mood meter, offline on synthetic data."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from nrscanner import etf
from nrscanner.market_mood import SECTOR_FUNDS, compute_mood, label_for, rolling_percentile


def bars(closes, start="2020-01-02"):
    closes = np.asarray(closes, dtype=float)
    index = pd.bdate_range(start, periods=len(closes))
    return pd.DataFrame({"Open": closes, "High": closes * 1.01, "Low": closes * 0.99, "Close": closes,
                         "AdjClose": closes, "Volume": 1e6}, index=index)


# ---------------------------------------------------------------------------------------------- mood
def market(final_move: float, days: int = 900) -> dict[str, pd.DataFrame]:
    """A steadily rising market whose last 40 days move by ``final_move`` in total."""
    rng = np.random.default_rng(7)
    base = 100 * np.cumprod(1 + 0.0004 + rng.normal(0, 0.008, days))
    tail = np.linspace(1.0, 1.0 + final_move, 40)
    path = np.concatenate([base[:-40], base[-41] * tail])
    vix = np.clip(18 - 300 * np.diff(np.log(path), prepend=np.log(path[0])) + rng.normal(0, 0.5, days), 9, 80)
    vix[-30:] = 18 + (-final_move) * 120 if final_move < 0 else 12
    series = {"^GSPC": bars(path), "SPY": bars(path), "^VIX": bars(vix), "^VIX3M": bars(np.full(days, 19.0)),
              "TLT": bars(100 - 0.2 * (path - path.mean())), "HYG": bars(path * 0.3 + 70), "IEF": bars(np.full(days, 100.0))}
    for i, symbol in enumerate(SECTOR_FUNDS):
        series[symbol] = bars(path * (1 + 0.01 * i))
    return series


def test_mood_bands_and_percentile():
    assert [label_for(v) for v in (0, 24.9, 25, 50, 56, 80, 100)] == \
        ["Extreme fear", "Extreme fear", "Fear", "Neutral", "Greed", "Extreme greed", "Extreme greed"]
    ranks = rolling_percentile(pd.Series(np.arange(600, dtype=float)), window=504, min_periods=10)
    assert ranks.iloc[-1] == pytest.approx(100 - 50 / 504, abs=0.2)          # a new high ranks at the top


def test_crash_reads_as_fear_and_rally_as_greed():
    fear, greed = compute_mood(market(-0.18)), compute_mood(market(+0.12))
    assert fear.score < 30 and fear.label in ("Fear", "Extreme fear") and fear.tone == "negative"
    assert greed.score > 60 and greed.label in ("Greed", "Extreme greed") and greed.tone == "positive"
    assert len(fear.components) == 7 and all(c.reading and c.explanation for c in fear.components)
    assert [c.label for c in fear.compare] == ["1 week ago", "1 month ago", "1 year ago"]
    assert 45 <= len(fear.history) <= 53 and fear.history[-1].date == fear.as_of
    assert "VIX" in fear.vix_text and fear.meaning and fear.notes


def test_mood_without_data_says_so():
    empty = compute_mood({})
    assert empty.score is None and empty.label == "Unknown" and "unavailable" in empty.headline
    partial = compute_mood({"^GSPC": market(0.0)["^GSPC"]})                   # one reading is not enough
    assert partial.score is None


# ----------------------------------------------------------------------------------------------- ETF
def info(**overrides):
    base = {"longName": "Test Fund", "currency": "USD", "exchange": "PCX", "regularMarketPrice": 100.0,
            "previousClose": 99.0, "totalAssets": 5e9, "yield": 0.012, "averageDailyVolume3Month": 2e6,
            "fundInceptionDate": 1_300_000_000, "beta3Year": 1.0}
    base.update(overrides)
    return base


def profile(**overrides):
    base = {"expense_ratio": 0.0009, "turnover": 0.03, "asset_classes": {"stockPosition": 0.99, "cashPosition": 0.01},
            "sectors": {"technology": 0.30, "financial_services": 0.15, "healthcare": 0.12},
            "top_holdings": [{"symbol": f"S{i}", "name": f"Company {i}", "weight": 0.04 - 0.002 * i} for i in range(10)],
            "bond_ratings": {}, "holdings_pe": 21.0}
    base.update(overrides)
    return base


HISTORY = bars(100 * np.cumprod(np.r_[np.full(300, 1.0005), np.full(120, 0.997), np.full(900, 1.0006)]))


def test_broad_low_cost_index_fund_is_a_core_holding():
    report = etf.build_report("IDX", "IDX", info(longName="Test S&P 500 Index ETF"), profile(), HISTORY)
    checks = {c.id: c for c in report.checks}
    assert report.fund_type == "broad_index" and report.answer == "A solid, low-cost core holding"
    assert report.answer_tone == "positive" and "0.09% a year" in report.answer_reason
    assert checks["cost"].status == "pass" and "$9 a year" in checks["cost"].detail
    assert checks["structure"].status == "pass" and checks["spread"].status == "pass"
    assert report.yahoo_url == "https://finance.yahoo.com/quote/IDX/" and report.holdings_url.endswith("/holdings/")
    assert [r.label for r in report.returns][:2] == ["Last 12 months", "3 years, per year"]
    assert report.worst_drop is not None and report.worst_drop < -0.2 and "deepest fall" in report.worst_drop_text
    assert report.chart is not None and report.chart.candles and "SMA 200" in report.chart.overlays
    assert report.holdings[0].url == "https://finance.yahoo.com/quote/S0/"


def test_wrapper_fund_is_looked_through():
    wrapper = profile(top_holdings=[{"symbol": "VOO", "name": "Vanguard S&P 500 ETF", "weight": 1.0}], sectors={})
    inner = profile()
    report = etf.build_report("VFV.TO", "VFV.TO", info(longName="Vanguard S&P 500 Index ETF", currency="CAD", exchange="TOR"),
                              wrapper, HISTORY, parent=("VOO", inner))
    assert report.look_through_of == "VOO" and len(report.look_through) == 10 and report.holdings[0].is_fund
    assert "VOO" in report.holdings_note and report.sectors                 # sectors borrowed from the inner fund
    assert report.top10_weight == pytest.approx(sum(h["weight"] for h in inner["top_holdings"]))
    currency = next(c for c in report.checks if c.id == "currency")
    assert "US companies" in currency.answer


def test_leveraged_fund_is_not_for_long_term_investors():
    report = etf.build_report("TQQQ", "TQQQ", info(longName="ProShares UltraPro QQQ", category="Trading--Leveraged Equity",
                                                   beta3Year=3.0), profile(expense_ratio=0.0084), HISTORY)
    assert report.fund_type == "leveraged" and report.answer == "Not for long-term investors"
    assert report.answer_tone == "negative"
    assert next(c for c in report.checks if c.id == "structure").status == "fail"
    assert not any(c.id == "spread" for c in report.checks)                  # swaps and cash, not a portfolio


def test_bond_portfolio_and_problem_funds():
    bond = etf.build_report("AGG", "AGG", info(longName="Aggregate Bond Index ETF"),
                            profile(asset_classes={"bondPosition": 0.99}, top_holdings=[], sectors={},
                                    bond_ratings={"aaa": 0.6, "aa": 0.2, "a": 0.1, "bbb": 0.1}), HISTORY)
    assert bond.fund_type == "bond" and bond.answer == "A sound, low-cost bond fund"
    assert next(c for c in bond.checks if c.id == "spread").status == "pass" and "credit ratings" in bond.holdings_note

    funds = [{"symbol": s, "name": f"iShares {s} ETF", "weight": w} for s, w in (("A.TO", 0.45), ("B.TO", 0.3), ("C", 0.25))]
    allin = etf.build_report("XEQT.TO", "XEQT.TO", info(longName="iShares Core Equity ETF Portfolio", currency="CAD"),
                             profile(expense_ratio=0.002, top_holdings=funds), HISTORY)
    assert allin.fund_type == "portfolio" and allin.answer == "A simple all-in-one holding"

    tiny = etf.build_report("TINY", "TINY", info(longName="Tiny Robotics Innovation ETF", totalAssets=8e6,
                                                 averageDailyVolume3Month=300),
                            profile(expense_ratio=0.0125, turnover=1.5), HISTORY)
    statuses = {c.id: c.status for c in tiny.checks}
    assert tiny.fund_type == "sector" and tiny.answer == "Use with care" and tiny.answer_tone == "negative"
    assert statuses["cost"] == statuses["size"] == statuses["trading"] == "fail" and statuses["turnover"] == "warn"


@pytest.mark.parametrize("name,category,expected", [
    ("JPMorgan Equity Premium Income ETF", "Derivative Income", "option_income"),
    ("iShares Gold Trust", None, "commodity"),
    ("Purpose High Interest Savings Fund", None, "money_market"),
    ("Technology Select Sector SPDR Fund", None, "sector"),
    ("Vanguard Total Stock Market ETF", None, "broad_index"),
])
def test_fund_types(name, category, expected):
    assets = {"cashPosition": 1.0} if expected == "money_market" else {"otherPosition": 1.0} if expected == "commodity" \
        else {"stockPosition": 1.0}
    assert etf.classify(name, category, 1.0, assets, {"technology": 0.3}, []) == expected
