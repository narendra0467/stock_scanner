"""Timing calls: every pick the market scan publishes is written down on the day, and graded when it closes.

* A **seasonal call** is recorded in the first month of a tested window ("rose in 16 of 19 years"). It is a hit if
  the share price (dividends included) is higher when the window closes.
* A **cycle call** is recorded when a company with a clear swing is at the low point or climbing out of it. It is
  a hit if the share beats its home market index over the next six months. One open cycle call per company.

The record is append-only and kept on this computer next to the company track record. It is not a backtest:
it starts empty and proves nothing until dozens of calls have closed.

    ledger = TimingLedger()                    # ~/.nrscanner/timing.db (NRSCANNER_HOME overrides the folder)
    ledger.record(scan, today)
    review_timing(ledger, bars)                -> TimingRecord
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import pandas as pd

from nrscanner import fmt
from nrscanner.models import TimingCall, TimingRecord, TimingScan
from nrscanner.timing.cycle import HORIZON
from nrscanner.trust.ledger import BENCHMARKS, default_home

log = logging.getLogger("nrscanner.timing.calls")

SCHEMA = """
CREATE TABLE IF NOT EXISTS timing_calls (
    id INTEGER PRIMARY KEY,
    day TEXT NOT NULL,
    kind TEXT NOT NULL,
    symbol TEXT NOT NULL,
    name TEXT,
    ref TEXT NOT NULL,
    claim TEXT,
    market TEXT,
    currency TEXT,
    price REAL,
    ends TEXT NOT NULL,
    expected REAL,
    UNIQUE(kind, symbol, ref)
);
"""
Bars = Callable[[str], pd.DataFrame]


class TimingLedger:
    def __init__(self, path: Optional[Path | str] = None):
        self.path = Path(path) if path else default_home() / "timing.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as db:
            db.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10.0)
        db.row_factory = sqlite3.Row
        return db

    def record(self, scan: TimingScan, today: Optional[date] = None) -> int:
        """Write down the scan's new calls. Returns how many were stored."""
        today = today or datetime.now(timezone.utc).date()
        day = today.isoformat()
        rows = []
        for pick in scan.seasonal_open:
            w = pick.window
            if w is None or not w.starts or date.fromisoformat(w.starts).month != today.month:
                continue                                  # only from the window's first month: the claim is the whole window
            rows.append((day, "seasonal", pick.symbol, pick.name, f"{w.label}:{w.starts}",
                         f"{w.label} window: rose in {w.hits} of {w.years} years", pick.market, pick.currency,
                         pick.price, w.ends, w.hit_rate))
        with self._lock, self._connect() as db:
            open_cycle = {r["symbol"] for r in db.execute(
                "SELECT symbol FROM timing_calls WHERE kind = 'cycle' AND ends > ?", (day,))}
            ends = (pd.Timestamp(today) + pd.DateOffset(months=HORIZON)).date().isoformat()
            for pick in scan.cycle_picks:
                if pick.symbol in open_cycle:
                    continue
                expected = pick.episodes_up / pick.episodes if pick.episodes else None
                rows.append((day, "cycle", pick.symbol, pick.name, f"{pick.phase}:{day}",
                             f"{pick.phase_label} of its usual swing", pick.market, pick.currency, pick.price, ends, expected))
            before = db.total_changes
            db.executemany("INSERT OR IGNORE INTO timing_calls (day, kind, symbol, name, ref, claim, market, currency, "
                           "price, ends, expected) VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
            return db.total_changes - before

    def calls(self) -> list[sqlite3.Row]:
        with self._connect() as db:
            return list(db.execute("SELECT * FROM timing_calls ORDER BY day DESC, kind, symbol"))

    def count(self) -> int:
        with self._connect() as db:
            return int(db.execute("SELECT COUNT(*) FROM timing_calls").fetchone()[0])


def _adj_on(bars: Optional[pd.DataFrame], day: date) -> Optional[float]:
    if bars is None or not len(bars):
        return None
    position = int(bars.index.searchsorted(pd.Timestamp(day), side="right")) - 1
    if position < 0:
        return None
    column = "AdjClose" if "AdjClose" in bars.columns else "Close"
    return float(bars[column].iloc[position])


def review_timing(ledger: TimingLedger, bars: Bars, *, today: Optional[date] = None, recent: int = 60) -> TimingRecord:
    today = today or datetime.now(timezone.utc).date()
    rows = ledger.calls()
    if not rows:
        return TimingRecord(headline="No timing calls yet. The market scan writes its picks down here from the first "
                                     "month it runs, and grades each one when its window closes.")
    cache: dict[str, Optional[pd.DataFrame]] = {}

    def load(symbol: str) -> Optional[pd.DataFrame]:
        if symbol not in cache:
            try:
                frame = bars(symbol)
                cache[symbol] = frame if frame is not None and len(frame) else None
            except Exception:  # noqa: BLE001
                log.warning("timing record: no prices for %s", symbol)
                cache[symbol] = None
        return cache[symbol]

    out: list[TimingCall] = []
    for row in rows:
        start, ends = date.fromisoformat(row["day"]), date.fromisoformat(row["ends"])
        graded = today > ends
        until = ends if graded else today
        call = TimingCall(date=row["day"], symbol=row["symbol"], name=row["name"] or "", kind=row["kind"],
                          claim=row["claim"] or "", currency=row["currency"] or "USD", price=row["price"],
                          ends=row["ends"], expected_hit_rate=row["expected"], graded=graded)
        stock = load(row["symbol"])
        base, end = _adj_on(stock, start), _adj_on(stock, until)
        if base and end:
            call.stock_return = end / base - 1.0
            raw = stock["Close"]
            call.price_now = float(raw.iloc[int(raw.index.searchsorted(pd.Timestamp(until), side="right")) - 1])
        index = load(BENCHMARKS.get(row["market"] or "US", "^GSPC"))
        m_base, m_end = _adj_on(index, start), _adj_on(index, until)
        if m_base and m_end:
            call.market_return = m_end / m_base - 1.0
        if graded and call.stock_return is not None:
            if call.kind == "seasonal":
                call.hit = call.stock_return > 0
            elif call.market_return is not None:
                call.hit = call.stock_return > call.market_return
        out.append(call)
    done = [c for c in out if c.graded and c.hit is not None]
    record = TimingRecord(calls=len(out), graded=len(done), recent=out[:recent])
    if not done:
        first = min(c.ends for c in out)
        record.headline = (f"{len(out)} timing call{'s' if len(out) != 1 else ''} written down; none has closed yet. "
                           f"The first is graded after {fmt_date(first)}.")
        return record
    record.hits = sum(1 for c in done if c.hit)
    record.hit_rate = record.hits / len(done)
    expected = [c.expected_hit_rate for c in done if c.expected_hit_rate is not None]
    record.expected_hit_rate = sum(expected) / len(expected) if expected else None
    returns = [c.stock_return for c in done if c.stock_return is not None]
    markets = [c.market_return for c in done if c.market_return is not None]
    record.avg_return = sum(returns) / len(returns) if returns else None
    record.avg_market = sum(markets) / len(markets) if markets else None
    record.headline = (f"{record.hits} of {len(done)} closed timing calls came true ({fmt.pct(record.hit_rate, 0)})"
                       + (f"; history promised about {fmt.pct(record.expected_hit_rate, 0)}" if record.expected_hit_rate else "")
                       + f". Average return {fmt.pct(record.avg_return, 1, signed=True)} against "
                         f"{fmt.pct(record.avg_market, 1, signed=True)} for the market."
                       + (" Too few calls to mean much yet." if len(done) < 30 else ""))
    return record


def fmt_date(iso: str) -> str:
    day = date.fromisoformat(iso)
    return f"{day:%b} {day.day}, {day.year}"
