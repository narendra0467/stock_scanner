"""Timing (cycle + seasonal), the method tests, ownership, screener, watchlists and timing calls — offline."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from nrscanner import api, screener
from nrscanner.models import ScanPick, SeasonalWindow, TimingScan
from nrscanner.ownership import _cluster, analyze_ownership, classify, trades
from nrscanner.timing import analyze_timing, attach_evidence
from nrscanner.timing.calls import TimingLedger, review_timing
from nrscanner.timing.cycle import analyze_cycle, entries, oscillator, swing_lengths
from nrscanner.timing.evidence import cycle_evidence, seasonal_evidence
from nrscanner.timing.seasonal import analyze_seasonal, status, window_table
from nrscanner.watchlist import WatchStore

TODAY = date(2026, 11, 22)


def monthly(returns, start="1996-01-01") -> pd.Series:
    index = pd.date_range(start, periods=len(returns) + 1, freq="MS")
    return pd.Series(100 * np.cumprod(np.r_[1.0, 1 + np.asarray(returns)]), index=index)


def seasonal_stock(seed: int, months: int = 371, boost_month: int = 11, boost: float = 0.06) -> pd.Series:
    """A random stock that rises in one calendar month every year."""
    rng = np.random.default_rng(seed)
    returns = rng.normal(0.004, 0.05, months)
    index = pd.date_range("1996-02-01", periods=months, freq="MS")
    returns[index.month == boost_month] = boost + rng.normal(0, 0.01, (index.month == boost_month).sum())
    return monthly(returns)


def random_stock(seed: int, months: int = 371) -> pd.Series:
    return monthly(np.random.default_rng(seed).normal(0.006, 0.06, months))


# ------------------------------------------------------------------------------------------ seasonal
def test_a_real_season_is_found_and_dated():
    report = analyze_seasonal(seasonal_stock(1), TODAY)
    assert report.available and report.years >= 25
    nov = next(w for w in report.windows if w.start_month == 11)
    assert nov.hit_rate >= 0.95 and nov.strength == "strong" and nov.hit_rate - nov.base_rate > 0.3
    assert nov.status == "ending" and nov.ends == "2026-11-30" and "November" in nov.status_text
    assert len(nov.history) == nov.years and "rose in" in nov.text
    months = {m.month: m for m in report.months}
    assert months[11].avg > 0.05 and months[11].hit_rate == 1.0


def test_random_prices_rarely_show_a_season():
    found = [bool(analyze_seasonal(random_stock(seed), TODAY).windows) for seed in range(60)]
    assert sum(found) <= 6                      # calibrated to about 1 made-up stock in 20


def test_short_history_is_refused():
    report = analyze_seasonal(random_stock(3, months=80), TODAY)
    assert not report.available and "at least 10" in report.reason


@pytest.mark.parametrize("start,length,today,expected,ends", [
    (12, 3, date(2027, 1, 15), "open", "2027-02-28"),        # Dec to Feb, seen in January
    (12, 3, date(2027, 2, 10), "ending", "2027-02-28"),
    (12, 3, date(2026, 11, 22), "next", "2027-02-28"),
    (3, 2, date(2026, 11, 22), "later", "2027-04-30"),
])
def test_window_status_across_year_end(start, length, today, expected, ends):
    where = status(start, length, today)
    assert where["status"] == expected and where["ends"] == ends


def test_market_comparison_is_reported():
    stock = seasonal_stock(5)
    report = analyze_seasonal(stock, TODAY, market=random_stock(9))
    nov = next(w for w in report.windows if w.start_month == 11)
    assert nov.market_years >= 10 and nov.beat_market is not None and "S&P 500" in nov.text


# ------------------------------------------------------------------------------------------ cycle
def wave(period: int = 48, months: int = 360, noise: float = 0.0, seed: int = 0) -> pd.Series:
    t = np.arange(months)
    rng = np.random.default_rng(seed)
    log_price = 0.004 * t + 0.35 * np.sin(2 * np.pi * t / period) + rng.normal(0, noise, months)
    return pd.Series(100 * np.exp(log_price), index=pd.date_range("1996-01-01", periods=months, freq="MS"))


def test_a_regular_swing_is_measured():
    prices = wave()
    report = analyze_cycle(prices)
    assert report.available and report.cycles_seen >= 4
    assert report.typical_months == pytest.approx(48, abs=4)
    # the phase walks round the circle in order
    frame = oscillator(prices).dropna(subset=["level"])
    order = ["trough", "early_rise", "mid", "late", "peak", "falling"]
    seq = [p for p in frame["phase"] if p in order]
    steps = [(order.index(b) - order.index(a)) % 6 for a, b in zip(seq, seq[1:]) if a != b]
    assert steps and np.mean([s in (1, 2) for s in steps]) > 0.9


def test_phase_matches_the_wave():
    prices = wave(noise=0.0)
    frame = oscillator(prices)
    t = np.arange(len(prices))
    bottoms = [i for i in range(120, len(prices)) if (t[i] % 48) == 36]           # sine minimum
    assert all(frame["phase"].iloc[i] in ("trough", "early_rise", "falling") for i in bottoms)
    tops = [i for i in range(120, len(prices)) if (t[i] % 48) == 12]
    assert all(frame["phase"].iloc[i] in ("peak", "late", "falling") for i in tops)


def test_signals_do_not_overlap():
    frame = oscillator(wave(noise=0.04, seed=3))
    events = entries(frame)
    for phase, group in events.groupby("phase"):
        gaps = np.diff([frame.index.get_loc(ts) for ts in group.index])
        assert (gaps >= 6).all(), phase


def test_swing_lengths_zigzag():
    level = pd.Series(np.sin(2 * np.pi * np.arange(200) / 40) * 2)
    lengths = swing_lengths(level)
    assert lengths and all(abs(x - 40) <= 1 for x in lengths)


def test_too_little_history_for_a_cycle():
    assert not analyze_cycle(random_stock(1, months=60)).available


def test_timing_summary_and_evidence_note():
    report = analyze_timing("X", seasonal_stock(2), TODAY)
    assert report.summary.endswith(".") and report.cycle.available and report.seasonal.windows
    attach_evidence(report, None)
    assert "timing scan" in report.method_test
    attach_evidence(report, {"cycle_verdict": "fails", "seasonal": {"verdict": "fails"}, "stocks": 900})
    assert report.method_verdict == "fails" and "coin toss" in report.method_test


# ------------------------------------------------------------------------------------------ method tests
def test_method_tests_say_no_on_random_prices():
    stocks = {f"R{i}": random_stock(100 + i) for i in range(40)}
    evidence, verdict, text = cycle_evidence({s: oscillator(c) for s, c in stocks.items()})
    assert verdict in ("fails", "weak") and evidence and "Tested on" in text
    beat = [e.beat_rate for e in evidence if e.events > 50]
    assert all(0.4 < b < 0.6 for b in beat)
    seasonal = seasonal_evidence({s: window_table(c, TODAY) for s, c in stocks.items()}, 2025)
    assert seasonal.verdict in ("fails", "unknown")


def test_seasonal_method_test_finds_a_real_effect():
    tables = {f"S{i}": window_table(seasonal_stock(200 + i, boost=0.05), TODAY) for i in range(30)}
    tables.update({f"R{i}": window_table(random_stock(300 + i), TODAY) for i in range(30)})
    result = seasonal_evidence(tables, 2025)
    assert result.verdict == "works" and result.picked_hit_rate > result.baseline_hit_rate
    assert result.beat_rate > 0.55 and len(result.by_year) == 10


# ------------------------------------------------------------------------------------------ ownership
def test_trade_kinds():
    assert classify("Purchase at price 12.50 per share.") == "buy"
    assert classify("Sale at price 85.82 - 86.06 per share.") == "sell"
    assert classify("Stock Award(Grant) at price 0.00 per share.") == "award"
    assert classify("Conversion of Exercise of derivative security at price 3.10 per share.") == "exercise"
    assert classify("Stock Gift at price 0.00 per share.") == "gift"
    assert classify("") == "other"


def insider_frame(rows):
    return pd.DataFrame([{"Shares": sh, "Value": v, "URL": "", "Text": text_, "Insider": who, "Position": "Director",
                          "Transaction": "", "Start Date": pd.Timestamp(day), "Ownership": "D"}
                         for who, day, text_, sh, v in rows])


def test_cluster_buying_and_selling(company):
    amd = company("AMD")
    report = analyze_ownership(amd, today=date(2026, 11, 20))
    assert report.signal == "selling" and report.sellers > 0 and report.trades
    assert report.holders and "largest fund holders" in report.holders_text and report.institutions_pct
    assert report.filings_url and "type=4" in report.filings_url

    frame = insider_frame([("A", "2026-10-01", "Purchase at price 10 per share.", 5000, 50000),
                           ("B", "2026-10-20", "Purchase at price 10 per share.", 5000, 50000),
                           ("C", "2026-11-05", "Purchase at price 11 per share.", 5000, 55000),
                           ("D", "2026-06-01", "Sale at price 12 per share.", 1000, 12000)])
    recent = trades(frame, date(2026, 11, 20))
    assert _cluster([t for t in recent if t.kind == "buy"]) and recent[0].price == 11.0
    clustered = analyze_ownership(type(amd)(**{**amd.__dict__, "insider_transactions": frame}), today=date(2026, 11, 20))
    assert clustered.signal == "cluster_buying" and clustered.tone == "positive" and clustered.buyers == 3


# ------------------------------------------------------------------------------------------ screener
def test_screener_clauses_use_yahoo_units():
    query, words = screener.clauses({"cap_min": 10, "drop_min": 25, "pe_max": 20}, "us")
    dumped = [(q.to_dict()["operator"].lower(), q.to_dict()["operands"]) for q in query]
    assert ("gte", ["intradaymarketcap", 10e9]) in dumped
    assert ("lte", ["fiftytwowkpercentchange", -25.0]) in dumped
    assert ("gt", ["peratio.lasttwelvemonths", 0]) in dumped                         # no loss-makers
    assert any("down from a year ago by at least 25%" in w for w in words)
    assert {p.id for p in screener.spec().presets} >= {"quality", "dividend", "fallen"}


# ------------------------------------------------------------------------------------------ watchlists
def test_watch_store(tmp_path):
    store = WatchStore(tmp_path / "lists.json")
    assert [w.name for w in store.lists()] == ["Watchlist"]
    store.add("Watchlist", " aapl ")
    store.add("Watchlist", "AAPL")
    store.create("Canada")
    store.add("Canada", "RY.TO")
    assert store.get("Watchlist").symbols == ["AAPL"] and store.get("Canada").symbols == ["RY.TO"]
    with pytest.raises(ValueError):
        store.add("Watchlist", "not a ticker!")
    with pytest.raises(ValueError):
        store.create("canada")
    store.remove("Watchlist", "aapl")
    store.delete("Canada")
    assert [(w.name, w.symbols) for w in WatchStore(tmp_path / "lists.json").lists()] == [("Watchlist", [])]


# ------------------------------------------------------------------------------------------ timing calls
def window(start_month: int, starts: str, ends: str) -> SeasonalWindow:
    return SeasonalWindow(start_month=start_month, months=2, label="Nov to Dec", years=20, hits=17, hit_rate=0.85,
                          base_rate=0.6, avg_return=0.04, median_return=0.04, worst=-0.05, worst_year=2008, best=0.1,
                          p_value=0.001, status="open", starts=starts, ends=ends)


def test_timing_calls_are_recorded_once_and_graded(tmp_path):
    ledger = TimingLedger(tmp_path / "timing.db")
    scan = TimingScan(as_of="2026-11-03T12:00:00+00:00",
                      seasonal_open=[ScanPick(symbol="AAA", price=100.0, window=window(11, "2026-11-01", "2026-12-31")),
                                     ScanPick(symbol="BBB", price=50.0, window=window(10, "2026-10-01", "2026-12-31"))],
                      cycle_picks=[ScanPick(symbol="CCC", price=20.0, phase="trough", phase_label="Trough",
                                            episodes=10, episodes_up=6)])
    assert ledger.record(scan, today=date(2026, 11, 3)) == 2           # BBB's window started last month: not recorded
    assert ledger.record(scan, today=date(2026, 11, 4)) == 0           # same window, open cycle call: nothing new
    days = pd.bdate_range("2026-10-01", "2027-06-30")
    rising = pd.DataFrame({"Close": np.linspace(100, 130, len(days)), "AdjClose": np.linspace(100, 130, len(days))}, index=days)
    flat = pd.DataFrame({"Close": 1000.0, "AdjClose": 1000.0}, index=days)
    record = review_timing(ledger, lambda s: flat if s.startswith("^") else rising, today=date(2027, 6, 1))
    assert record.calls == 2 and record.graded == 2 and record.hits == 2 and record.hit_rate == 1.0
    assert "2 of 2" in record.headline and "Too few" in record.headline
    early = review_timing(ledger, lambda s: rising, today=date(2026, 12, 1))
    assert early.graded == 0 and "none has closed" in early.headline


# ------------------------------------------------------------------------------------------ API
class Provider:
    def __init__(self):
        from nrscanner.data.cache import DiskCache
        self.cache = DiskCache(enabled=False)

    def bars(self, symbol, period="10y"):
        return pd.DataFrame(columns=["Close", "AdjClose"])

    def map(self, fn, items):
        return [fn(i) for i in items]

    def info(self, symbol):
        return {"longName": f"{symbol} Inc.", "currency": "USD", "quoteType": "EQUITY", "regularMarketPrice": 10.0,
                "regularMarketPreviousClose": 9.5}

    def monthly(self, symbol):
        return seasonal_stock(7)

    def ownership_frame(self, symbol, name):
        return None


def test_api_lists_screener_and_timing(tmp_path, monkeypatch):
    app = api.create_app(provider=Provider(), timing_ledger=TimingLedger(tmp_path / "t.db"),
                         watch=WatchStore(tmp_path / "w.json"))
    client = TestClient(app)
    assert client.post("/api/lists", json={"name": "Tech"}).status_code == 200
    body = client.post("/api/lists/Tech/symbols", json={"symbol": "msft"}).json()
    assert {"name": "Tech", "symbols": ["MSFT"]} in body
    assert client.post("/api/lists/Tech/symbols", json={"symbol": "??"}).status_code == 422
    view = client.get("/api/lists/Tech/view").json()
    assert view["rows"][0]["symbol"] == "MSFT" and view["rows"][0]["phase"] and view["rows"][0]["change_pct"] > 0
    assert client.get("/api/lists/Nope/view").status_code == 404
    assert client.get("/api/screener/spec").json()["presets"]
    assert client.get("/api/screener?roe_min=abc").status_code == 422
    assert "No timing calls" in client.get("/api/timing-record").json()["headline"]

    import nrscanner.timing.scan as scan_module
    from datetime import datetime, timezone
    monkeypatch.setattr(scan_module, "run_timing_scan",
                        lambda provider, progress=None, **k: TimingScan(as_of=datetime.now(timezone.utc).isoformat(), analysed=3))
    first = client.get("/api/timing-scan").json()
    assert first["state"] in ("running", "ready")
    import time
    for _ in range(50):
        state = client.get("/api/timing-scan").json()
        if state["state"] == "ready":
            break
        time.sleep(0.05)
    assert state["state"] == "ready" and state["result"]["analysed"] == 3
