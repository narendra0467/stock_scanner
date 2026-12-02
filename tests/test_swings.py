"""Quick swings through 2x funds: the test arithmetic, the scan, paper trades, the portfolio tracker, the API.
Offline: prices are made up here."""

from __future__ import annotations

import time
from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from nrscanner import api
from nrscanner.data import provider as provider_module
from nrscanner.data.cache import DiskCache
from nrscanner.swing import core
from nrscanner.swing.calls import SwingLedger, grade, review_swings, swing_status
from nrscanner.swing.core import Plan
from nrscanner.swing.scan import is_stale, run_swing_scan, test_plan as run_plan_test, yearly


# ------------------------------------------------------------------------------------------ made-up prices
def walk(n: int, seed: int, drift: float = 0.0004, vol: float = 0.02, start: str = "2019-01-01") -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 50.0 * np.exp(np.cumsum(rng.normal(drift, vol, n)))
    prev = np.concatenate([[close[0]], close[:-1]])
    open_ = prev * np.exp(rng.normal(0, 0.006, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.006, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.006, n)))
    return pd.DataFrame({"Open": open_, "High": high, "Low": low, "Close": close, "Volume": 1e6},
                        index=pd.bdate_range(start, periods=n))


@pytest.fixture(scope="module")
def frames() -> dict[str, pd.DataFrame]:
    return {f"S{i}": walk(1500, seed=i, drift=0.0001 + 0.0002 * i) for i in range(10)}


@pytest.fixture(scope="module")
def panel(frames) -> core.Panel:
    return core.build_panel(frames)


def plain_trades(panel: core.Panel, j: int, table: np.ndarray, plan: Plan) -> list[float]:
    """The same rules as core.run_exits, written as a day-by-day loop."""
    o, h, l, c = (x[:, j].astype(float) for x in (panel.fund_o, panel.fund_h, panel.fund_l, panel.fund_c))  # noqa: E741
    up5, flag = panel.back_up[:, j], table[:, j]
    out, t, n = [], 0, len(o)
    while t < n:
        e = t + 1
        if not flag[t] or e + plan.days >= n or not np.isfinite(o[e:e + plan.days + 1]).all() or not np.isfinite(c[e:e + plan.days]).all():
            t += 1
            continue
        buy, sold, day = o[e], None, None
        for k in range(plan.days):
            d = e + k
            if plan.stop is not None and l[d] <= buy * (1 - plan.stop):
                sold, day = min(o[d], buy * (1 - plan.stop)), d
                break
            if plan.target is not None and h[d] >= buy * (1 + plan.target):
                sold, day = max(o[d], buy * (1 + plan.target)), d
                break
            if k == plan.days - 1:
                sold, day = c[d], d
                break
            if plan.bounce and up5[d]:
                sold, day = o[d + 1], d + 1
                break
        out.append(sold * (1 - core.COST) / (buy * (1 + core.COST)) - 1)
        t = day
    return out


# ------------------------------------------------------------------------------------------ the arithmetic
@pytest.mark.parametrize("plan", [core.TESTED, core.QUICK, core.TIGHT, Plan(None, None, 5, False), Plan(0.2, None, 20, True),
                                  Plan(None, 0.08, 10, False)])
@pytest.mark.parametrize("trigger", ["dip", "breakout"])
def test_exits_match_a_day_by_day_loop(panel, plan, trigger):
    found = core.trades(panel, plan, trigger)
    table = panel.dip if trigger == "dip" else panel.breakout
    total = 0
    for j in range(len(panel.symbols)):
        mine = found[found["symbol"] == j]["ret"].to_numpy()
        theirs = np.array(plain_trades(panel, j, table, plan))
        assert len(mine) == len(theirs)
        assert np.allclose(mine, theirs, atol=1e-6)
        total += len(mine)
    assert total > 30                                        # the made-up prices do produce setups


def test_signals_use_nothing_from_later_days(frames, panel):
    cut = 1100
    early = core.build_panel({s: f.iloc[:cut] for s, f in frames.items()})
    for name in ("momentum", "dip", "breakout", "back_up", "ready"):
        assert np.array_equal(getattr(early, name), getattr(panel, name)[:cut]), name
    assert np.allclose(early.fund_c, panel.fund_c[:cut], equal_nan=True)


def test_the_2x_position_is_twice_the_stock_less_the_running_cost(frames, panel):
    j = panel.index["S3"]
    stock = frames["S3"]["Close"].pct_change().to_numpy()[1:]
    fund = panel.fund_c[1:, j] / panel.fund_c[:-1, j] - 1
    assert np.allclose(fund, 2 * stock - core.DRAG / 252, atol=1e-5)


def test_orders_fill_at_their_price_or_at_a_worse_open_and_a_tie_goes_to_the_stop():
    flat = np.full(8, 100.0)
    up5 = np.zeros(8, dtype=bool)
    decide = np.array([0])                                   # bought at the open of day 1 (100)
    gross = lambda ret: (ret + 1) * (1 + core.COST) / (1 - core.COST) - 1    # noqa: E731
    # the stop is 95; day 2 opens at 90, already through it: the sale is at 90, not 95
    o, l = flat.copy(), flat.copy()                         # noqa: E741
    o[2], l[2] = 90.0, 88.0
    e, x, ret, why = core.run_exits(o, flat, l, flat, up5, decide, Plan(0.10, 0.05, 5))
    assert (x[0], why[0]) == (2, core.STOPPED) and gross(ret[0]) == pytest.approx(-0.10)
    # the target is 110; day 2 opens at 115: the sale is at 115
    o, h = flat.copy(), flat.copy()
    o[2], h[2] = 115.0, 118.0
    e, x, ret, why = core.run_exits(o, h, flat, flat, up5, decide, Plan(0.10, 0.05, 5))
    assert why[0] == core.TARGET and gross(ret[0]) == pytest.approx(0.15)
    # target and stop inside the same day: assume the stop came first
    h, l = flat.copy(), flat.copy()                         # noqa: E741
    h[3], l[3] = 112.0, 94.0
    e, x, ret, why = core.run_exits(flat, h, l, flat, up5, decide, Plan(0.10, 0.05, 5))
    assert why[0] == core.STOPPED and gross(ret[0]) == pytest.approx(-0.05)
    # nothing hit: sold at the close of the last day; a bounce sells at the next open
    c = flat.copy()
    c[5] = 103.0
    e, x, ret, why = core.run_exits(flat, flat, flat, c, up5, decide, Plan(0.10, 0.05, 5))
    assert (x[0], why[0]) == (5, core.TIMED) and gross(ret[0]) == pytest.approx(0.03)
    o, up = flat.copy(), up5.copy()
    o[3], up[2] = 104.0, True
    e, x, ret, why = core.run_exits(o, flat, flat, flat, up, decide, Plan(None, None, 5, True))
    assert (x[0], why[0]) == (3, core.BOUNCED) and gross(ret[0]) == pytest.approx(0.04)


def test_one_position_per_stock_and_plan_bounds():
    assert core.no_overlap(np.array([1, 2, 6, 6]), np.array([5, 4, 8, 9])).tolist() == [True, False, True, False]
    plan = core.clean_plan(9.0, 2.0, 500, 1)
    assert (plan.target, plan.stop, plan.days, plan.bounce) == (5.0, 0.95, 60, True)
    assert core.clean_plan(0, None, 0, False) == Plan(None, None, core.MAX_DAYS, False)
    assert "no stop" in Plan(0.1, None, 10).label and "first bounce" in core.TESTED.label


def test_summary_account_and_curves(panel):
    stats = core.evaluate(panel, core.TESTED)
    assert stats["trades"] > 0 and 0 <= stats["win_rate"] <= 1 and stats["worst"] <= stats["avg"] <= stats["best"]
    assert stats["any_day_avg"] is not None and stats["early_trades"] + stats["late_trades"] == stats["trades"]
    one = core.evaluate_symbol(panel, "S9", core.TESTED)
    assert 0 < one["trades"] < stats["trades"] and core.evaluate_symbol(panel, "NOPE", core.TESTED) == {"trades": 0}
    curve = core.account(panel, core.TESTED)
    assert curve.iloc[0] == 1.0 and curve.attrs["trades"] > 0 and len(curve) <= len(panel.dates)
    again = core.account(panel, core.TESTED, pick="random", seed=4)
    assert again.attrs["trades"] > 0
    info = core.curve_stats(curve)
    assert info["deepest_fall"] <= 0 and info["years"] > 1
    assert core.curve_stats(curve.iloc[:5]) == {}
    assert core.normal_range(panel, 0) > 0


def test_bad_prints_are_ignored(frames):
    spoiled = {s: f.copy() for s, f in frames.items()}
    spoiled["S1"].iloc[700, spoiled["S1"].columns.get_loc("High")] *= 3          # a high three times the close
    spoiled["S1"].iloc[701, spoiled["S1"].columns.get_loc("Low")] *= 0.2
    built = core.build_panel(spoiled)
    j = built.index["S1"]
    assert built.bad_prints == 2
    assert built.fund_h[700, j] <= max(built.fund_o[700, j], built.fund_c[700, j]) * 1.0001


# ------------------------------------------------------------------------------------------ the scan
def dipping(n: int = 900) -> pd.DataFrame:
    """A stock that rises steadily and then falls three days in a row at the very end."""
    close = 40.0 * np.cumprod(np.concatenate([np.full(n - 3, 1.005), np.full(3, 0.97)]))
    prev = np.concatenate([[close[0]], close[:-1]])
    return pd.DataFrame({"Open": prev, "High": np.maximum(prev, close) * 1.002, "Low": np.minimum(prev, close) * 0.998,
                         "Close": close, "Volume": 2e6}, index=pd.bdate_range("2023-06-01", periods=n))


class FakeProvider:
    def __init__(self, fund_volume: float = 100.0):          # shares a day: a thinly traded fund by default
        self.cache = DiskCache(enabled=False)
        self.frames = {f"S{i:02d}": walk(900, seed=40 + i, drift=0.0002, start="2023-06-01") for i in range(24)}
        self.frames["UPUP"] = dipping()
        self.frames["SPY"] = walk(900, seed=99, drift=0.0004, vol=0.01, start="2023-06-01")
        fund = self.frames["UPUP"].copy()
        fund["Volume"] = fund_volume
        self.frames["UPX"] = fund
        self.session = self.frames["SPY"].index[-1].date()
        self.daily_calls = 0

    def universe(self, region, cap):
        return [{"symbol": s, "name": f"{s} Corp", "sector": "Technology", "market_cap": 1e10 + i}
                for i, s in enumerate(k for k in self.frames if k not in ("SPY", "UPX"))]

    def daily_many(self, symbols, *, start="2010-01-01", tag="swing", progress=None, now=None):
        self.daily_calls += 1
        if progress:
            progress(len(symbols), len(symbols))
        return {s: self.frames[s] for s in symbols if s in self.frames}

    def leveraged_funds(self, symbol):
        return [{"symbol": "UPX", "name": "Test 2X Long UPUP Daily ETF"}] if symbol == "UPUP" else []

    def map(self, fn, items):
        return [fn(item) for item in items]

    def try_info(self, symbol):
        soon = datetime.combine(self.session, datetime.min.time(), tzinfo=timezone.utc).timestamp() + 5 * 86400
        return {"earningsTimestamp": soon}

    def bars(self, symbol, period="10y"):
        return self.frames[symbol]


def test_scan_finds_the_dip_its_fund_and_tests_the_plans():
    provider = FakeProvider()
    seen = []
    scan, data = run_swing_scan(provider, progress=lambda label, pct: seen.append(pct))
    assert seen[-1] == 100 and seen == sorted(seen)
    assert scan.session == provider.session.isoformat() and scan.universe == 25
    assert [r.symbol for r in scan.setups] == ["UPUP"] and scan.rows[0].symbol == "UPUP"       # strongest first
    setup = scan.setups[0]
    assert setup.fund.symbol == "UPX" and setup.fund.thin and setup.fall_3d == pytest.approx(0.97 ** 3 - 1, abs=1e-4)
    assert setup.earnings_soon and "reports results" in setup.text and "buy UPX at the next open" in setup.text
    assert "thinly traded" in setup.text and setup.record is not None
    assert scan.with_fund == 1 and scan.momentum_count == len(scan.rows) >= 1
    assert all(r.fund is None for r in scan.rows[1:])
    assert [e.id for e in scan.evidence][:3] == ["dip_tested", "dip_no_stop", "dip_quick"] and len(scan.evidence) == 6
    assert scan.evidence[0].account is not None and scan.evidence[1].account is None
    assert scan.tested_plan.bounce and scan.tested_plan.stop == core.SAFETY_STOP
    assert "1 dip setup" in scan.headline and scan.notes
    test = run_plan_test(data, core.QUICK, "upup")
    assert test.symbol == "UPUP" and test.plan.target == 0.10 and test.tested_plan.bounce
    assert test.market.trades >= 0 and test.text
    assert any("not among" in n for n in run_plan_test(data, core.QUICK, "ZZZZ").notes)


def test_a_liquid_fund_is_not_marked_thin_and_wording_helpers():
    scan, _ = run_swing_scan(FakeProvider(fund_volume=5e6))
    assert not scan.setups[0].fund.thin and "thinly traded" not in scan.setups[0].text
    assert yearly(0.05, 0.07) == "grew 5% to 7% a year" and yearly(-0.04, -0.02) == "lost 2% to 4% a year"
    assert yearly(-0.004, 0.02) == "grew 0% to 2% a year" and "between" in yearly(-0.02, 0.03)


def test_a_scan_goes_stale_when_a_session_has_closed_since():
    friday_evening = datetime(2026, 11, 27, 23, 0, tzinfo=timezone.utc)        # after Friday's close in New York
    assert not is_stale(friday_evening.isoformat(), datetime(2026, 11, 29, 15, 0, tzinfo=timezone.utc))   # Sunday
    assert not is_stale(friday_evening.isoformat(), datetime(2026, 11, 30, 18, 0, tzinfo=timezone.utc))   # Monday, mid-session
    assert is_stale(friday_evening.isoformat(), datetime(2026, 11, 30, 22, 0, tzinfo=timezone.utc))       # Monday, after the close
    assert is_stale("", friday_evening) and is_stale("not a date", friday_evening)


# ------------------------------------------------------------------------------------------ provider helpers
def test_trading_day_helpers():
    session = provider_module.last_closed_session
    assert session(datetime(2026, 11, 27, 20, 0, tzinfo=timezone.utc)) == date(2026, 11, 26)     # Friday 3pm in New York
    assert session(datetime(2026, 11, 27, 22, 0, tzinfo=timezone.utc)) == date(2026, 11, 27)     # after the close
    assert session(datetime(2026, 11, 29, 15, 0, tzinfo=timezone.utc)) == date(2026, 11, 27)     # Sunday
    raw = walk(10, seed=1, start="2026-11-16")
    raw.loc[raw.index[3], "Close"] = np.nan
    trimmed = provider_module.daily_frame(raw, date(2026, 11, 25))
    assert trimmed.index[-1] == pd.Timestamp("2026-11-25") and len(trimmed) == 7 and str(trimmed["Close"].dtype) == "float32"
    assert provider_module.daily_frame(None, date(2026, 11, 25)).empty


def test_2x_funds_are_recognised_by_name(monkeypatch):
    quotes = [
        {"symbol": "NVDL", "longname": "GraniteShares 2x Long NVDA Daily ETF", "quoteType": "ETF"},
        {"symbol": "NVDU", "longname": "Direxion Daily NVDA Bull 2X Shares", "quoteType": "ETF"},
        {"symbol": "NVDX", "longname": "T-Rex 2X Long NVIDIA Daily Target ETF", "quoteType": "ETF"},     # names the company, not the ticker
        {"symbol": "NVDD", "longname": "Direxion Daily NVDA Bear 1X Shares", "quoteType": "ETF"},
        {"symbol": "NVD", "longname": "GraniteShares 2x Short NVDA Daily ETF", "quoteType": "ETF"},
        {"symbol": "NVDL.MX", "longname": "GraniteShares 2x Long NVDA Daily ETF", "quoteType": "ETF"},
        {"symbol": "TSLT", "longname": "T-REX 2X Long Tesla Daily Target ETF", "quoteType": "ETF"},
        {"symbol": "NVDA", "longname": "NVIDIA Corporation", "quoteType": "EQUITY"},
    ]

    class Search:
        def __init__(self, *args, **kwargs):
            self.quotes = quotes
    monkeypatch.setattr(provider_module.yf, "Search", Search)
    provider = provider_module.YahooProvider(DiskCache(enabled=False))
    assert [f["symbol"] for f in provider.leveraged_funds("nvda")] == ["NVDL", "NVDU"]
    assert provider.leveraged_funds("T") == []                 # "T-REX ... Long Tesla" is not a fund on AT&T


# ------------------------------------------------------------------------------------------ paper trades
def bars(opens, highs, lows, closes, start="2026-03-02"):
    return pd.DataFrame({"Open": opens, "High": highs, "Low": lows, "Close": closes}, index=pd.bdate_range(start, periods=len(opens)), dtype=float)


def test_grading_a_paper_trade():
    days = pd.bdate_range("2026-03-02", periods=8)
    decided = days[1].date()                                   # bought at the open of day 2
    fund = bars([50, 50, 48, 49, 51, 52, 53, 54], [51, 51, 49, 50, 52, 53, 54, 55], [49, 49, 47, 48, 50, 51, 52, 53],
                [50, 49, 48.5, 50, 51.5, 52.5, 53.5, 54.5])
    stock = bars([100] * 8, [101] * 8, [99] * 8, [100, 99, 97, 96, 99, 100, 101, 102])     # first close above its 5-day average: the fifth day
    gross = lambda ret: (ret + 1) * (1 + core.COST) / (1 - core.COST) - 1                   # noqa: E731
    result = grade(decided, fund, stock, core.TESTED)
    assert result["status"] == "closed" and result["reason"] == "bounce" and result["entry_price"] == 48.0
    assert result["exit_date"] == str(days[5].date()) and gross(result["ret"]) == pytest.approx(52 / 48 - 1)   # the open after the bounce
    assert grade(decided, fund, stock, Plan(0.05, 0.03, 5))["reason"] == "target"           # 48 -> 50.4 on day 4
    stopped = grade(decided, fund, stock, Plan(None, 0.02, 5))
    assert stopped["reason"] == "stop" and stopped["days"] == 1 and gross(stopped["ret"]) == pytest.approx(-0.02)
    limit = grade(decided, fund, stock, Plan(None, None, 3))
    assert limit["reason"] == "day limit" and limit["exit_price"] == 51.5 and limit["days"] == 3
    open_ = grade(decided, fund.iloc[:4], stock.iloc[:4], core.TESTED)
    assert open_["status"] == "open" and open_["days"] == 2 and gross(open_["ret"]) == pytest.approx(50 / 48 - 1)
    waiting = grade(days[7].date(), fund, stock, core.TESTED)
    assert waiting == {"status": "waiting"} and grade(decided, None, stock, core.TESTED) == {"status": "waiting"}
    due = grade(decided, fund.iloc[:5], stock.iloc[:5], core.TESTED)                         # bounced on the last day in the data
    assert due["status"] == "open" and "sell at the next open" in due["reason"]


def test_ledger_records_once_and_the_review_keeps_score(tmp_path):
    provider = FakeProvider()
    scan, _ = run_swing_scan(provider)
    ledger = SwingLedger(tmp_path / "swings.db")
    assert ledger.record(scan) == 1 and ledger.record(scan) == 0 and ledger.count() == 1
    waiting = review_swings(ledger, provider.bars, session=provider.session)
    assert waiting.calls == 1 and waiting.closed == 0 and waiting.recent[0].status == "waiting" and "none has closed" in waiting.headline
    # two weeks later: the fund recovered
    more = pd.bdate_range(provider.frames["UPUP"].index[-1] + pd.Timedelta(days=1), periods=12)
    for symbol, step in (("UPUP", 1.01), ("UPX", 1.02), ("SPY", 1.001)):
        last = float(provider.frames[symbol]["Close"].iloc[-1])
        closes = last * np.cumprod(np.full(12, step))
        prev = np.concatenate([[last], closes[:-1]])
        extra = pd.DataFrame({"Open": prev, "High": closes * 1.001, "Low": prev * 0.999, "Close": closes, "Volume": 1e6}, index=more)
        provider.frames[symbol] = pd.concat([provider.frames[symbol], extra])
    record = review_swings(ledger, provider.bars, yours=Plan(0.03, 0.02, 5), session=more[-1].date())
    call = record.recent[0]
    assert record.closed == 1 and record.wins == 1 and call.status == "closed" and call.win and call.reason == "bounce"
    assert call.fund == "UPX" and call.index_ret is not None and call.ret > call.index_ret
    assert record.yours_closed == 1 and call.yours_reason == "target" and record.yours_label
    assert "1 of 1 closed paper trades made money" in record.headline and "Too few trades" in record.headline
    assert review_swings(SwingLedger(tmp_path / "empty.db"), provider.bars).headline.startswith("No paper trades yet")


# ------------------------------------------------------------------------------------------ portfolio tracker
def test_swing_status_of_a_leveraged_holding():
    days = pd.bdate_range("2026-03-02", periods=30)
    falling = pd.Series(100.0 * np.cumprod(np.full(30, 0.99)), index=days)
    fresh = swing_status(falling, 2.0, days[26].date(), gain_pct=-0.03, weight=0.05, symbol="NVDL")
    assert fresh.action == "hold" and fresh.trading_days == 4 and "day 4 of 10" in fresh.text and not fresh.too_big
    late = swing_status(falling, 2.0, days[15].date(), gain_pct=-0.25, weight=0.20, symbol="NVDL")
    assert late.action == "sell" and late.stop_hit and late.too_big and late.trading_days == 15
    assert "safety stop" in late.text and "15 trading days" in late.text and "20% of your money" in late.text
    turning = falling.copy()
    turning.iloc[-2:] = turning.iloc[-3] * np.array([1.05, 1.06])
    bounced = swing_status(turning, 3.0, days[24].date(), gain_pct=0.02, weight=0.05, symbol="SOXL")
    assert bounced.action == "sell" and bounced.bounced_on == days[28].date() and "5-day average" in bounced.text
    assert swing_status(falling, 2.0, None) is None and swing_status(falling.iloc[:3], 2.0, days[0].date()) is None


# ------------------------------------------------------------------------------------------ API
def test_swings_api(tmp_path):
    provider = FakeProvider()
    app = api.create_app(provider=provider, swing_ledger=SwingLedger(tmp_path / "swings.db"))
    client = TestClient(app)
    job = client.get("/api/swings").json()
    for _ in range(200):
        if job["state"] != "running":
            break
        time.sleep(0.05)
        job = client.get("/api/swings").json()
    assert job["state"] == "ready" and job["result"]["setups"][0]["symbol"] == "UPUP"
    plan = client.get("/api/swings/plan", params={"target": 10, "stop": 5, "days": 10, "symbol": "upup"}).json()
    assert plan["plan"]["target"] == pytest.approx(0.10) and plan["plan"]["stop"] == pytest.approx(0.05) and plan["symbol"] == "UPUP"
    assert plan["tested_plan"]["bounce"] is True and plan["account"] is not None
    calls_before = provider.daily_calls
    assert client.get("/api/swings/plan", params={"target": 10, "stop": 5, "days": 10, "symbol": "upup"}).json() == plan
    assert provider.daily_calls == calls_before                                    # answered from memory
    assert client.get("/api/swings/plan", params={"symbol": "DROP TABLE"}).status_code == 422
    assert client.get("/api/swings/plan", params={"stop": 200}).status_code == 422
    record = client.get("/api/swings/record", params={"mine": "true", "target": 10, "stop": 5}).json()
    assert record["calls"] == 1 and record["recent"][0]["fund"] == "UPX" and record["yours_label"]
    off = TestClient(api.create_app(provider=FakeProvider())).get("/api/swings/record").json()
    assert "switched off" in off["headline"]
