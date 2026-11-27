"""The track record: every call the scanner makes is written down, and later graded against what happened.

A method earns trust by being right after the fact, not by sounding sure beforehand. So each scan is
recorded once per company per day — score, answer, price, the plan's prices — in a small local database
that the scanner itself can never edit afterwards. ``review`` then replays the prices that followed:

* how the share did since the call, next to the market index over the same days;
* for calls with a buy plan: was the order filled, and did the first target or the stop come first.

Nothing here is a backtest. It is a diary of real calls, and it starts empty.

    ledger = Ledger()                      # ~/.nrscanner/ledger.db  (NRSCANNER_HOME overrides the folder)
    ledger.record(result)
    ledger.prior(symbol, before_day)
    review(ledger, bars=provider.bars)     -> TrackRecord
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import pandas as pd

from nrscanner import fmt
from nrscanner.models import PriorScan, RecordCall, RecordGroup, ScanResult, StockAnalysis, TrackRecord

log = logging.getLogger("nrscanner.trust.ledger")

MIN_DAYS = 30                           # a call is graded once it is this many calendar days old
FILL_SESSIONS = 10                      # a buy order is live for this many sessions (as the plan says)
SMALL_SAMPLE = 30                       # below this many graded calls the averages mean little
BENCHMARKS = {"US": "^GSPC", "CA": "^GSPTSE"}
BENCHMARK_NAMES = {"^GSPC": "S&P 500", "^GSPTSE": "S&P/TSX Composite"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    id INTEGER PRIMARY KEY,
    day TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    symbol TEXT NOT NULL,
    name TEXT,
    role TEXT,
    market TEXT,
    currency TEXT,
    price REAL,
    score REAL,
    grade TEXT,
    passed INTEGER,
    gate_state TEXT,
    rating TEXT,
    answer TEXT,
    trust_level TEXT,
    valuation_label TEXT,
    fair_value REAL,
    benchmark TEXT,
    plan_action TEXT,
    entry REAL,
    stop REAL,
    tp1 REAL,
    UNIQUE(day, symbol)
);
"""


def default_home() -> Path:
    override = os.environ.get("NRSCANNER_HOME")
    return Path(override).expanduser() if override else Path.home() / ".nrscanner"


class Ledger:
    """Append-only record of calls. The first scan of a company on a given day is the one that stands."""

    def __init__(self, path: Optional[Path | str] = None):
        self.path = Path(path) if path else default_home() / "ledger.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as db:
            db.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10.0)
        db.row_factory = sqlite3.Row
        return db

    # ------------------------------------------------------------------------------ writing
    def record(self, result: ScanResult) -> int:
        """Write down every company in the scan. Returns how many new calls were stored."""
        day = result.as_of.astimezone(timezone.utc).date().isoformat()
        stamp = result.as_of.astimezone(timezone.utc).isoformat(timespec="seconds")
        rows = [self._row(stock, result, day, stamp) for stock in result.stocks]
        with self._lock, self._connect() as db:
            before = db.total_changes
            db.executemany(
                "INSERT OR IGNORE INTO calls (day, recorded_at, symbol, name, role, market, currency, price, score, grade, "
                "passed, gate_state, rating, answer, trust_level, valuation_label, fair_value, benchmark, plan_action, "
                "entry, stop, tp1) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            return db.total_changes - before

    @staticmethod
    def _row(stock: StockAnalysis, result: ScanResult, day: str, stamp: str) -> tuple:
        company, fundamental, trust = stock.company, stock.fundamental, stock.trust
        plan = stock.technical.plan if stock.technical else None
        live = plan if (plan and plan.has_entry and fundamental.passed_gate) else None
        fair = stock.valuation.fair_value
        answer = (result.plain.answer if (company.is_target and result.plain) else stock.verdict.rating_label)
        return (
            day, stamp, company.symbol, company.name, "target" if company.is_target else "peer", company.market,
            company.currency, company.price, fundamental.score, fundamental.grade, int(fundamental.passed_gate),
            trust.score_range.state if (trust and trust.score_range) else None, stock.verdict.rating, answer,
            trust.level if trust else None, stock.valuation.label,
            fair.base if (fair and fair.reliable) else None, BENCHMARKS.get(company.market, "^GSPC"),
            live.action if live else None, live.entry if live else None, live.stop if live else None,
            live.targets[0].price if (live and live.targets) else None,
        )

    # ------------------------------------------------------------------------------ reading
    def prior(self, symbol: str, before_day: str, limit: int = 5) -> list[PriorScan]:
        """Earlier calls on ``symbol`` (strictly before ``before_day``), newest first."""
        with self._connect() as db:
            rows = db.execute("SELECT day, price, score, answer FROM calls WHERE symbol = ? AND day < ? "
                              "ORDER BY day DESC LIMIT ?", (symbol, before_day, limit)).fetchall()
        return [PriorScan(date=r["day"], price=r["price"], score=r["score"], answer=r["answer"] or "") for r in rows]

    def count(self, symbol: Optional[str] = None) -> int:
        with self._connect() as db:
            if symbol:
                return int(db.execute("SELECT COUNT(*) FROM calls WHERE symbol = ?", (symbol,)).fetchone()[0])
            return int(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0])

    def calls(self) -> list[sqlite3.Row]:
        with self._connect() as db:
            return db.execute("SELECT * FROM calls ORDER BY day DESC, id DESC").fetchall()


# ============================================================================================ history
def history_text(symbol: str, currency: str, prior: list[PriorScan], score: float, price: Optional[float],
                 answer: str) -> str:
    """One or two plain sentences on what changed since the last scan of this company."""
    if not prior:
        return ""
    last = prior[0]
    when = _long(last.date)
    parts = [f"You last scanned {symbol} on {when}"]
    if last.score is not None:
        parts[-1] += f": the score was {last.score:.0f}"
        if last.price:
            parts[-1] += f" and the share price {fmt.price(last.price, currency)}"
    parts[-1] += "."
    changes = []
    if last.score is not None:
        delta = score - last.score
        changes.append("the score is unchanged" if abs(delta) < 0.5 else
                       f"the score is {'up' if delta > 0 else 'down'} {abs(delta):.0f} point{'s' if abs(delta) >= 1.5 else ''} to {score:.0f}")
    if last.price and price:
        move = price / last.price - 1.0
        changes.append(f"the price is {'up' if move >= 0 else 'down'} {abs(move) * 100:.1f}%" if abs(move) >= 0.001
                       else "the price is unchanged")
    if changes:
        parts.append("Since then " + " and ".join(changes) + ".")
    if last.answer and answer and last.answer != answer:
        parts.append(f"The answer has changed: it was \"{last.answer}\".")
    return " ".join(parts)


def _long(day: str) -> str:
    try:
        value = date.fromisoformat(day)
    except ValueError:
        return day
    return f"{value:%B} {value.day}, {value.year}"


# ============================================================================================ grading
Bars = Callable[[str], pd.DataFrame]


def _close_on(bars: pd.DataFrame, day: date) -> Optional[tuple[int, float]]:
    """(position, close) of the last bar on or before ``day``."""
    if bars is None or not len(bars):
        return None
    position = int(bars.index.searchsorted(pd.Timestamp(day), side="right")) - 1
    if position < 0:
        return None
    return position, float(bars["Close"].iloc[position])


def grade_plan(bars: pd.DataFrame, position: int, action: str, entry: float, stop: float, target: float) -> str:
    """Replay the sessions after a call. Ambiguous days count against the plan (stop assumed first)."""
    highs, lows = bars["High"].to_numpy(), bars["Low"].to_numpy()
    filled_at = None
    for i in range(position + 1, min(position + 1 + FILL_SESSIONS, len(bars))):
        if action == "buy_stop_breakout":
            if highs[i] >= entry:
                filled_at = i
                break
        elif lows[i] <= entry:
            filled_at = i
            break
    if filled_at is None:
        return "never filled" if len(bars) - 1 - position >= FILL_SESSIONS else "open"
    for i in range(filled_at, len(bars)):
        if lows[i] <= stop:
            return "filled, stopped out"
        if highs[i] >= target and i > filled_at:
            return "filled, target reached"
        if highs[i] >= target and action == "buy_stop_breakout":
            return "filled, target reached"
    return "filled, still open"


def review(ledger: Ledger, bars: Bars, *, today: Optional[date] = None, min_days: int = MIN_DAYS,
           recent: int = 40) -> TrackRecord:
    """Grade every recorded call against the prices that followed. ``bars(symbol)`` returns daily bars."""
    today = today or datetime.now(timezone.utc).date()
    rows = ledger.calls()
    if not rows:
        return TrackRecord(min_days=min_days, headline=(
            "No track record yet. Every scan you run from now on is written down, and graded here once it is "
            f"{min_days} days old."))
    cache: dict[str, Optional[pd.DataFrame]] = {}

    def load(symbol: str) -> Optional[pd.DataFrame]:
        if symbol not in cache:
            try:
                frame = bars(symbol)
                cache[symbol] = frame if frame is not None and len(frame) else None
            except Exception:  # noqa: BLE001 - one unreachable symbol must not empty the whole record
                log.warning("track record: no prices for %s", symbol)
                cache[symbol] = None
        return cache[symbol]

    calls: list[RecordCall] = []
    for row in rows:
        day = date.fromisoformat(row["day"])
        age = (today - day).days
        call = RecordCall(date=row["day"], symbol=row["symbol"], name=row["name"] or "", score=row["score"],
                          passed=bool(row["passed"]), answer=row["answer"] or "", price=row["price"],
                          currency=row["currency"] or "USD", days=age)
        stock = load(row["symbol"])
        base = _close_on(stock, day) if stock is not None else None
        if base is not None and stock is not None and age > 0:
            position, close_then = base
            close_now = float(stock["Close"].iloc[-1])
            call.price_now = close_now
            call.stock_return = close_now / close_then - 1.0 if close_then > 0 else None
            index = load(row["benchmark"] or "^GSPC")
            index_base = _close_on(index, day) if index is not None else None
            if index_base is not None and index is not None and index_base[1] > 0:
                call.market_return = float(index["Close"].iloc[-1]) / index_base[1] - 1.0
            if call.stock_return is not None and call.market_return is not None:
                call.excess = call.stock_return - call.market_return
            if row["entry"] and row["stop"] and row["tp1"]:
                # Levels were written in the prices of the day; rescale if a split has changed the history since.
                scale = close_then / row["price"] if row["price"] and abs(close_then / row["price"] - 1.0) > 0.02 else 1.0
                call.plan = grade_plan(stock, position, row["plan_action"] or "", row["entry"] * scale,
                                       row["stop"] * scale, row["tp1"] * scale)
        call.graded = age >= min_days and call.stock_return is not None and call.market_return is not None
        calls.append(call)

    graded = [c for c in calls if c.graded]
    groups = [g for g in (_group("passed", "Companies that passed the quality check", [c for c in graded if c.passed]),
                          _group("failed", "Companies that did not pass", [c for c in graded if not c.passed])) if g]
    plans = [c for c in calls if c.plan and c.plan not in ("open", "filled, still open")]
    if plans:
        filled = [c for c in plans if c.plan.startswith("filled")]
        won = sum(1 for c in filled if c.plan == "filled, target reached")
        groups.append(RecordGroup(
            id="plans", label="Buy plans", calls=len(plans),
            text=(f"{len(plans)} buy plan{'s' if len(plans) != 1 else ''} finished: {len(filled)} filled"
                  + (f", of which {won} reached the first target and {len(filled) - won} hit the stop first." if filled else
                     "; the rest expired without the price reaching the buy level."))))

    since = min(c.date for c in calls)
    notes = [f"A call is graded once it is {min_days} days old. Returns are share-price changes without dividends, "
             "set against the market index over the same days.",
             "Only the first scan of a company on any day is kept, so re-scanning cannot polish the record."]
    if not graded:
        oldest = max((c.days or 0) for c in calls)
        age = "all made today" if oldest == 0 else f"the oldest {oldest} day{'s' if oldest != 1 else ''} ago"
        headline = (f"No results yet: {len(calls)} call{'s' if len(calls) != 1 else ''} recorded since {_long(since)}, "
                    f"{age}. The first grades appear once a call is {min_days} days old.")
    else:
        passed = next((g for g in groups if g.id == "passed"), None)
        failed = next((g for g in groups if g.id == "failed"), None)
        bits = [g.text for g in (passed, failed) if g]
        headline = f"{len(graded)} call{'s' if len(graded) != 1 else ''} graded so far. " + " ".join(bits)
        if len(graded) < SMALL_SAMPLE:
            notes.insert(0, f"{len(graded)} graded calls is far too few to prove anything — luck dominates. Read this as "
                            "a diary, not as evidence, until there are at least a few dozen.")
    return TrackRecord(calls=len(calls), graded=len(graded), since=since, min_days=min_days, headline=headline,
                       groups=groups, recent=calls[:recent], notes=notes)


def _group(group_id: str, label: str, calls: list[RecordCall]) -> Optional[RecordGroup]:
    if not calls:
        return None
    n = len(calls)
    avg = sum(c.stock_return for c in calls) / n            # type: ignore[misc]
    market = sum(c.market_return for c in calls) / n        # type: ignore[misc]
    beat = sum(1 for c in calls if (c.excess or 0.0) > 0) / n
    lead = "Companies that passed" if group_id == "passed" else "Companies that did not pass"
    text = (f"{lead} ({n}): {fmt.pct(avg, 1, signed=True)} on average since the call, against "
            f"{fmt.pct(market, 1, signed=True)} for the market; {round(beat * n)} of {n} beat the market.")
    return RecordGroup(id=group_id, label=label, calls=n, avg_return=avg, avg_market=market, avg_excess=avg - market,
                       beat_market=beat, text=text)
