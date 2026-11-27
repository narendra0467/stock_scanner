"""Leveraged / mislabelled funds and the portfolio: offline, with a stand-in provider."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from nrscanner import api, etf
from nrscanner.data.cache import DiskCache
from nrscanner.data.provider import SymbolNotFound, fix_quote_type, repair_splits
from nrscanner.fundkind import is_fund_name, is_leveraged, kind_label, leverage
from nrscanner.models import Trade
from nrscanner.peers.resolve import classify
from nrscanner.portfolio import PortfolioStore, build_portfolio, check_trades, replay
from nrscanner.timing.calls import TimingLedger
from nrscanner.watchlist import WatchStore, watch_row


# ------------------------------------------------------------------------------------------ recognising funds
@pytest.mark.parametrize("name, leveraged, factor", [
    ("BetaPro 3x Semiconductor Daily Leveraged Bull Alternative ETF", True, 3.0),
    ("Direxion Daily Semiconductor Bull 3X Shares", True, 3.0),
    ("Direxion Daily Semiconductor Bear 3X Shares", True, -3.0),
    ("ProShares UltraPro QQQ", True, 3.0),
    ("ProShares UltraPro Short QQQ", True, -3.0),
    ("ProShares UltraShort S&P500", True, -2.0),
    ("ProShares Ultra QQQ", True, 2.0),
    ("BetaPro S&P 500 -2x Daily Bear Alternative ETF", True, -2.0),
    ("GraniteShares 2x Long NVDA Daily ETF", True, 2.0),
    ("JPMorgan Ultra-Short Income ETF", False, None),
    ("iShares Ultra Short-Term Bond ETF", False, None),
    ("Vanguard Short-Term Bond Index Fund ETF", False, None),
    ("Vanguard S&P 500 Index ETF", False, None),
])
def test_leveraged_names(name, leveraged, factor):
    assert is_leveraged(name) is leveraged
    if leveraged:
        assert leverage(name) == factor


def test_inverse_category_and_labels():
    assert is_leveraged("ProShares Short S&P500", "Trading--Inverse Equity")
    assert leverage("ProShares Short S&P500", "Trading--Inverse Equity") == -1.0
    assert kind_label(3.0) == "3x leveraged ETF" and kind_label(-2.0) == "−2x inverse ETF" and kind_label(-1.0) == "Inverse ETF"


def test_mislabelled_fund_is_treated_as_a_fund():
    info = {"quoteType": "EQUITY", "longName": "BetaPro 3x Semiconductor Daily Leveraged Bull Alternative ETF",
            "exchange": "NEO", "regularMarketPrice": 8.0}
    fixed = fix_quote_type(info)
    assert fixed["quoteType"] == "ETF" and fixed["quoteTypeYahoo"] == "EQUITY" and info["quoteType"] == "EQUITY"
    assert classify("SOXL.NE", fixed) == "not_equity"                 # the scan routes it to the fund check
    company = {"quoteType": "EQUITY", "longName": "Advanced Micro Devices, Inc."}
    assert fix_quote_type(company) is company
    assert is_fund_name("iShares Core S&P 500 ETF") and not is_fund_name("Fund Corp of America")


# ------------------------------------------------------------------------------------------ split repair
def _frame(closes):
    idx = pd.bdate_range("2026-05-11", periods=len(closes))
    c = np.array(closes, dtype=float)
    return pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c, "AdjClose": c, "Volume": 100.0}, index=idx)


def test_unadjusted_split_is_repaired():
    frame = _frame([30, 30.3, 29.7, 30, 30, 10, 10.2, 9.9])
    fixed = repair_splits(frame, pd.Series({frame.index[5]: 3.0}))
    assert fixed["Close"].pct_change().abs().max() < 0.05
    assert fixed["Close"].iloc[0] == pytest.approx(10.0) and fixed["Volume"].iloc[0] == pytest.approx(300.0)
    assert frame["Close"].iloc[0] == 30.0                              # the input is not changed


def test_adjusted_history_and_reverse_split():
    adjusted = _frame([10, 10.1, 9.9, 10, 10, 10, 10.2, 9.9])
    assert repair_splits(adjusted, pd.Series({adjusted.index[5]: 3.0})) is adjusted
    reverse = _frame([1, 1, 1, 1, 1, 10, 10, 10])
    fixed = repair_splits(reverse, pd.Series({reverse.index[5]: 0.1}))
    assert fixed["Close"].iloc[0] == pytest.approx(10.0)


# ------------------------------------------------------------------------------------------ leveraged fund report
def test_leveraged_fund_report_shows_the_reset_cost():
    days = pd.bdate_range("2024-06-03", periods=520)
    moves = np.where(np.arange(len(days)) % 2 == 0, 0.06, -0.06)       # 3x of a choppy +-2% market
    fund = 20.0 * np.cumprod(1.0 + moves)
    bars = pd.DataFrame({"Open": fund, "High": fund, "Low": fund, "Close": fund, "AdjClose": fund, "Volume": 1e5}, index=days)
    info = {"longName": "BetaPro 3x Semiconductor Daily Leveraged Bull Alternative ETF", "currency": "CAD",
            "regularMarketPrice": float(fund[-1]), "exchange": "NEO"}
    report = etf.build_report("SOXL.NE", "SOXL.NE", info, {}, bars)
    assert report.fund_type == "leveraged" and report.leverage == 3.0
    assert report.warning and "3x daily" in report.warning
    assert report.answer == "Not for long-term investors"
    reset = next(c for c in report.checks if c.id == "reset")
    assert reset.status == "fail" and "the fund -" in reset.answer
    followed, naive, fund_return = etf.reset_cost(bars["AdjClose"], 3.0, 1)
    assert naive - fund_return > 0.15                                  # the reset cost a lot in a choppy market
    assert report.inception == days[0].date()                          # no inception date: its prices start there


# ------------------------------------------------------------------------------------------ trades
def _trade(symbol, side, shares, price, day, note=""):
    return Trade(id=f"{symbol}{day}{side}", symbol=symbol, side=side, shares=shares, price=price, date=date.fromisoformat(day), note=note)


def test_average_cost_and_realised_gain():
    trades = [_trade("X", "buy", 10, 100, "2024-01-02"), _trade("X", "buy", 10, 200, "2024-02-01"),
              _trade("X", "sell", 5, 300, "2024-03-01")]
    book = replay(trades, lambda ccy, d: 1.0, lambda s: "USD")["X"]
    assert book.shares == 15 and book.cost / book.shares == pytest.approx(150.0)
    assert book.realized_base == pytest.approx(5 * 300 - 5 * 150)
    with pytest.raises(ValueError, match="held 0 shares"):
        check_trades([_trade("Y", "sell", 1, 10, "2024-01-01"), _trade("Y", "buy", 1, 10, "2024-02-01")])


def test_store_validates_and_keeps_trades(tmp_path):
    store = PortfolioStore(tmp_path / "p.json")
    store.add("aapl", "buy", 10, 180, "2025-03-03", "  services   growing ")
    data = store.add("AAPL", "sell", 4, 200, "2025-06-02")
    assert [t.symbol for t in data.trades] == ["AAPL", "AAPL"] and data.trades[0].note == "services growing"
    with pytest.raises(ValueError, match="held 6 shares"):
        store.add("AAPL", "sell", 7, 200, "2025-07-01")
    with pytest.raises(ValueError, match="future"):
        store.add("AAPL", "buy", 1, 1, "2999-01-01")
    with pytest.raises(ValueError):
        store.add("AAPL", "buy", -1, 1, "2025-01-01")
    buy = data.trades[0]
    with pytest.raises(ValueError, match="sale"):
        store.delete(buy.id)                                           # the later sale depends on it
    assert store.set_base("usd").base == "USD"
    assert PortfolioStore(tmp_path / "p.json").load().base == "USD"


# ------------------------------------------------------------------------------------------ the portfolio view
def _path(index, young=False):
    values = pd.Series(110.0, index=index)
    values[index <= pd.Timestamp("2020-02-19")] = 100.0
    values[(index > pd.Timestamp("2020-02-19")) & (index <= pd.Timestamp("2020-03-23"))] = 66.0
    return values if not young else values[values.index >= pd.Timestamp("2025-01-01")]


class FakeProvider:
    infos = {
        "AAA": {"longName": "AAA Corp", "quoteType": "EQUITY", "currency": "USD", "sector": "Technology",
                "regularMarketPrice": 50.0, "regularMarketPreviousClose": 49.0},
        "BBB.TO": {"longName": "BBB Bank", "quoteType": "EQUITY", "currency": "CAD", "sector": "Financial Services",
                   "regularMarketPrice": 20.0, "regularMarketPreviousClose": 20.0},
        "FUND.TO": {"longName": "Test S&P 500 Index ETF", "quoteType": "ETF", "currency": "CAD",
                    "regularMarketPrice": 10.0, "regularMarketPreviousClose": 10.0},
        "LEV": {"longName": "Direxion Daily Semiconductor Bull 3X Shares", "quoteType": "ETF", "currency": "USD",
                "regularMarketPrice": 5.0, "regularMarketPreviousClose": 5.5},
    }
    profiles = {
        "FUND.TO": {"top_holdings": [{"symbol": "AAA", "name": "AAA Corp", "weight": 0.2},
                                     {"symbol": "CCC", "name": "CCC Inc", "weight": 0.1}],
                    "sectors": {"technology": 0.5, "financial_services": 0.5}, "asset_classes": {"stockPosition": 1.0}},
        "VOO": {"top_holdings": [], "sectors": {"technology": 0.3, "financial_services": 0.2, "healthcare": 0.5}},
    }

    def __init__(self):
        self.cache = DiskCache(enabled=False)

    def info(self, symbol):
        if symbol not in self.infos:
            raise SymbolNotFound(symbol)
        return self.infos[symbol]

    def try_info(self, symbol):
        return self.infos.get(symbol)

    def map(self, fn, items):
        out = []
        for item in items:
            try:
                out.append(fn(item))
            except Exception as exc:  # noqa: BLE001
                out.append(exc)
        return out

    def fx(self, a, b):
        if a == b:
            return 1.0, None
        rate = 1.25 if (a, b) == ("USD", "CAD") else 0.8
        return rate, pd.Series(rate, index=pd.bdate_range("2015-01-01", "2026-11-20"))

    def fund_profile(self, symbol):
        return self.profiles.get(symbol, {"top_holdings": [], "sectors": {}})

    def bars(self, symbol, period="10y"):
        index = pd.bdate_range("2016-11-21", "2026-11-20")
        values = pd.Series(100.0, index=index) if symbol in ("VFV.TO", "VOO") else _path(index, young=symbol == "LEV")
        return pd.DataFrame({"Close": values, "AdjClose": values})

    def monthly(self, symbol):
        index = pd.date_range("2000-01-01", "2026-11-01", freq="MS")
        values = pd.Series(120.0, index=index)
        values[index <= pd.Timestamp("2007-12-01")] = 100.0
        values[(index >= pd.Timestamp("2008-01-01")) & (index <= pd.Timestamp("2009-06-01"))] = 50.0
        return values[values.index >= pd.Timestamp("2025-01-01")] if symbol == "LEV" else values


def _portfolio(tmp_path):
    store = PortfolioStore(tmp_path / "p.json")
    store.add("AAA", "buy", 100, 40, "2024-01-02", "cloud demand")
    store.add("BBB.TO", "buy", 100, 10, "2024-01-02")
    store.add("FUND.TO", "buy", 100, 8, "2024-01-02")
    store.add("LEV", "buy", 10, 10, "2025-06-02")
    store.add("AAA", "sell", 20, 45, "2025-01-02")
    return store


def test_portfolio_view(tmp_path):
    view = build_portfolio(_portfolio(tmp_path).load(), FakeProvider(), today=date(2026, 11, 22))
    by = {p.symbol: p for p in view.positions}
    assert view.base == "CAD" and view.value == pytest.approx(5000 + 2000 + 1000 + 62.5)
    assert by["AAA"].shares == 80 and by["AAA"].avg_cost == pytest.approx(40.0) and by["AAA"].value_base == pytest.approx(5000)
    assert view.realized == pytest.approx(20 * 45 * 1.25 - 5000 * 0.2)
    assert by["LEV"].kind == "leveraged" and by["LEV"].leverage == 3.0 and by["FUND.TO"].kind == "etf"
    assert [p.symbol for p in view.positions][0] == "AAA"                       # largest first
    assert sum(p.weight for p in view.positions) == pytest.approx(1.0)

    aaa = next(c for c in view.companies if c.id == "AAA")
    assert aaa.direct == pytest.approx(5000 / view.value) and aaa.via_funds == pytest.approx(1000 / view.value * 0.2)
    tech = next(s for s in view.sectors if s.id == "technology")
    assert tech.benchmark == pytest.approx(0.3) and tech.weight > 0.6

    levels = [a.level for a in view.alerts]
    assert levels[0] == "fail" and "LEV" in view.alerts[0].title and "day-trading" in view.alerts[0].title
    titles = " | ".join(a.title for a in view.alerts)
    assert "AAA Corp is 6" in titles and "Technology is" in titles and "twice" in titles

    covid = next(s for s in view.scenarios if s.id == "2020")
    w_lev = by["LEV"].weight
    assert covid.sp500 == pytest.approx(-0.34) and covid.stand_ins == ["LEV"]
    assert covid.portfolio == pytest.approx((1 - w_lev) * -0.34 + w_lev * -0.99)
    crisis = next(s for s in view.scenarios if s.id == "2008")
    assert crisis.sp500 == pytest.approx(-0.5)

    # the same money in and out of a flat index fund: what was put in, less what came out
    invested = 100 * 40 * 1.25 + 100 * 10 + 100 * 8 + 10 * 10 * 1.25 - 20 * 45 * 1.25
    assert view.index.index_value == pytest.approx(invested) and view.index.difference == pytest.approx(view.value - invested)


def test_watchlist_flags_a_leveraged_fund():
    row = watch_row("LEV", FakeProvider(), today=date(2026, 11, 22))
    assert row.kind_label == "3x leveraged ETF" and any("day-trading" in a for a in row.alerts)


def test_portfolio_api(tmp_path):
    app = api.create_app(provider=FakeProvider(), timing_ledger=TimingLedger(tmp_path / "t.db"),
                         watch=WatchStore(tmp_path / "w.json"), portfolio=PortfolioStore(tmp_path / "p.json"))
    client = TestClient(app)
    assert client.get("/api/portfolio").json()["positions"] == []
    added = client.post("/api/portfolio/trades", json={"symbol": "aaa", "side": "buy", "shares": 10, "price": 40,
                                                      "date": "2025-01-02", "note": "test"})
    assert added.status_code == 200 and added.json()["trades"][0]["symbol"] == "AAA"
    assert client.post("/api/portfolio/trades", json={"symbol": "ZZZ", "side": "buy", "shares": 1, "price": 1,
                                                      "date": "2025-01-02"}).status_code == 422
    oversell = client.post("/api/portfolio/trades", json={"symbol": "AAA", "side": "sell", "shares": 11, "price": 50,
                                                         "date": "2025-02-03"})
    assert oversell.status_code == 422 and "held 10 shares" in oversell.json()["message"]
    view = client.get("/api/portfolio").json()
    assert view["positions"][0]["symbol"] == "AAA" and view["value"] == pytest.approx(10 * 50 * 1.25)
    assert client.post("/api/portfolio/base", json={"base": "USD"}).json()["base"] == "USD"
    assert client.get("/api/portfolio").json()["value"] == pytest.approx(500)
    quote = client.get("/api/quote?symbol=lev").json()
    assert quote["kind"] == "leveraged" and quote["kind_label"] == "3x leveraged ETF"
    assert client.get("/api/quote?symbol=nope").status_code == 404
    trade_id = view["trades"][0]["id"]
    assert client.delete(f"/api/portfolio/trades/{trade_id}").json()["trades"] == []


# ------------------------------------------------------------------------------------------ screener ranked by score
from nrscanner import rank, screener                                    # noqa: E402
from nrscanner.models import CompanyScore                               # noqa: E402


def test_score_company_matches_the_scoring_pipeline(company, market, industries):
    from nrscanner.fundamentals import build_facts, score_fundamentals
    from nrscanner.valuation import evaluate
    amd = company("AMD")
    industry = industries.get((amd.profile.industry_key, "us"))
    result = rank.score_company(amd, market, industry)
    facts = build_facts(amd, market)
    expected = score_fundamentals(amd, facts, evaluate(amd, facts, market, industry=industry, peer_facts=[]))
    assert result.score == pytest.approx(expected.score) and result.grade == expected.grade
    assert result.passed is (expected.score > 70) and result.template


def test_score_symbols_caches_and_reports_failures(tmp_path, monkeypatch, company, market):
    calls = []

    def fake_load(symbol, provider):
        calls.append(symbol)
        return company("AMD") if symbol == "AMD" else CompanyScore(symbol=symbol, error="SPY is an ETF, not a company.")
    monkeypatch.setattr(rank, "_load", fake_load)
    monkeypatch.setattr(rank, "load_market", lambda provider, companies: market)
    monkeypatch.setattr("nrscanner.engine._industry_for", lambda c, p: None)

    class P:
        cache = DiskCache(tmp_path / "cache")
    first = rank.score_symbols(["AMD", "SPY"], P())
    assert isinstance(first["AMD"].score, float) and first["SPY"].error and first["SPY"].score is None
    again = rank.score_symbols(["AMD", "SPY"], P())
    assert calls == ["AMD", "SPY"] and again["AMD"].score == first["AMD"].score      # second time from the cache


class ScreenProvider:
    def __init__(self, tmp_path, total=130):
        self.cache = DiskCache(tmp_path / "cache")
        self.total = total
        self.cache.set(rank.CACHE_PREFIX + "S2", CompanyScore(symbol="S2", score=88.0, grade="A").model_dump())
        self.cache.set(rank.CACHE_PREFIX + "S0", CompanyScore(symbol="S0", score=55.0, grade="C").model_dump())

    def screen_query(self, region, clauses, size=50, offset=0, sort_field="", sort_asc=False):
        assert sort_field == "intradaymarketcap"
        quotes = [{"symbol": f"S{i}", "shortName": f"Company {i}", "quoteType": "EQUITY", "exchange": "NMS",
                   "marketCap": 1e12 - i * 1e9, "regularMarketPrice": 10.0} for i in range(offset, min(offset + size, self.total))]
        return quotes, self.total


def test_screen_sorted_by_score_returns_the_largest_together(tmp_path):
    result = screener.run_screen(ScreenProvider(tmp_path), {"cap_min": 10}, sort="score")
    assert result.ranked and result.sort == "score" and len(result.rows) == screener.RANK_POOL
    assert [r.symbol for r in result.rows[:2]] == ["S2", "S0"]                 # scored ones first, best first
    assert "100 largest of the 130" in result.note
    following = screener.run_screen(ScreenProvider(tmp_path), {"cap_min": 10}, sort="score", offset=100)
    assert following.offset == 100 and [r.symbol for r in following.rows][:1] == ["S100"] and len(following.rows) == 30
    assert following.note == ""                                                # all 130 are now loaded
    small = screener.run_screen(ScreenProvider(tmp_path, total=12), {}, sort="score")
    assert len(small.rows) == 12 and small.note == ""
    assert all(p.sort == "score" for p in screener.PRESETS) and next(iter(screener.SORTS)) == "score"


def test_screener_scores_api(tmp_path, monkeypatch):
    import time
    seen = []

    def fake_scores(symbols, provider):
        seen.append(list(symbols))
        return {s: CompanyScore(symbol=s, score=60.0 + len(s), grade="B") for s in symbols}
    monkeypatch.setattr(rank, "score_symbols", fake_scores)
    app = api.create_app(provider=FakeProvider(), timing_ledger=TimingLedger(tmp_path / "t.db"),
                         watch=WatchStore(tmp_path / "w.json"), portfolio=PortfolioStore(tmp_path / "p.json"))
    client = TestClient(app)
    first = client.post("/api/screener/scores", json={"symbols": ["aaa", "BBB.TO", "bad symbol!"]}).json()
    assert first["pending"] == 2 and first["scores"] == {}
    for _ in range(50):
        out = client.post("/api/screener/scores", json={"symbols": ["AAA", "BBB.TO"]}).json()
        if out["pending"] == 0:
            break
        time.sleep(0.05)
    assert out["pending"] == 0 and out["scores"]["BBB.TO"]["score"] == 66.0
    assert sum(len(b) for b in seen) == 2                                       # each company scored once
    assert client.post("/api/screener/scores", json={"symbols": "AAA"}).status_code == 422
