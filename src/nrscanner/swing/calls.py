"""Paper trades: every dip setup the swing scan finds is written down on the day and graded afterwards.

A paper trade buys the stock's 2x fund at the open of the next trading day and is closed by the tested plan
(sell at the open after the stock first closes above its 5-day average, or after 10 trading days, or at a 20%
safety stop), using the fund's real prices. Nothing is bought: it is a record to judge the method by before
money is involved. The same trades can be graded by a plan of your own for comparison.

    ledger = SwingLedger()                         # ~/.nrscanner/swings.db (NRSCANNER_HOME overrides the folder)
    ledger.record(scan)
    review_swings(ledger, bars, yours=Plan(...))   -> SwingRecord

Also here: ``swing_status``, which holds a leveraged position in the portfolio against the same plan.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import date
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np
import pandas as pd

from nrscanner import fmt
from nrscanner.models import SwingCall, SwingRecord, SwingScan, SwingStatus
from nrscanner.swing import core
from nrscanner.swing.core import Plan
from nrscanner.trust.ledger import default_home

log = logging.getLogger("nrscanner.swing.calls")

SCHEMA = """
CREATE TABLE IF NOT EXISTS swing_calls (
    id INTEGER PRIMARY KEY,
    day TEXT NOT NULL,
    symbol TEXT NOT NULL,
    name TEXT,
    fund TEXT NOT NULL,
    price REAL,
    strength REAL,
    UNIQUE(day, symbol)
);
"""
INDEX = "SPY"
Bars = Callable[[str], pd.DataFrame]


class SwingLedger:
    def __init__(self, path: Optional[Path | str] = None):
        self.path = Path(path) if path else default_home() / "swings.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as db:
            db.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10.0)
        db.row_factory = sqlite3.Row
        return db

    def record(self, scan: SwingScan) -> int:
        """Write down the scan's dip setups (once per stock per day). Returns how many were new."""
        rows = [(scan.session, r.symbol, r.name, r.fund.symbol, r.price, r.rank)
                for r in scan.setups if r.fund is not None and scan.session]
        if not rows:
            return 0
        with self._lock, self._connect() as db:
            before = db.total_changes
            db.executemany("INSERT OR IGNORE INTO swing_calls (day, symbol, name, fund, price, strength) "
                           "VALUES (?,?,?,?,?,?)", rows)
            return db.total_changes - before

    def calls(self) -> list[sqlite3.Row]:
        with self._connect() as db:
            return list(db.execute("SELECT * FROM swing_calls ORDER BY day DESC, strength DESC, symbol"))

    def count(self) -> int:
        with self._connect() as db:
            return int(db.execute("SELECT COUNT(*) FROM swing_calls").fetchone()[0])


# ---------------------------------------------------------------------------------------------- grading
def grade(day: date, fund: Optional[pd.DataFrame], stock: Optional[pd.DataFrame], plan: Plan,
          cost: float = core.COST) -> dict[str, Any]:
    """One paper trade under ``plan``, from daily bars (Open, High, Low, Close) of the fund and the stock.

    {status: waiting | open | closed, entry_date, entry_price, exit_date, exit_price, reason, days, ret}.
    Only bars already in the frames are used, so pass frames that end at the last complete session."""
    out: dict[str, Any] = {"status": "waiting"}
    if fund is None or not len(fund):
        return out
    first = int(fund.index.searchsorted(pd.Timestamp(day), side="right"))        # the first session after the decision
    if first >= len(fund):
        return out
    o, h, l, c = (fund[k].to_numpy(float) for k in ("Open", "High", "Low", "Close"))   # noqa: E741
    buy = o[first]
    if not np.isfinite(buy) or buy <= 0:
        return out
    bounced: set[pd.Timestamp] = set()
    if plan.bounce and stock is not None and len(stock) >= core.BOUNCE_DAYS:
        closes = stock["Close"].astype(float)
        above = closes > closes.rolling(core.BOUNCE_DAYS).mean()
        bounced = set(above.index[above.to_numpy()])
    out.update(status="open", entry_date=str(fund.index[first].date()), entry_price=float(buy))
    sold, sold_on, reason = None, None, ""
    for k in range(plan.days):
        d = first + k
        if d >= len(fund):
            break
        if plan.stop is not None and l[d] <= buy * (1.0 - plan.stop):
            sold, sold_on, reason = min(o[d], buy * (1.0 - plan.stop)), d, "stop"
            break
        if plan.target is not None and h[d] >= buy * (1.0 + plan.target):
            sold, sold_on, reason = max(o[d], buy * (1.0 + plan.target)), d, "target"
            break
        if k == plan.days - 1:
            sold, sold_on, reason = c[d], d, "day limit"
            break
        if plan.bounce and fund.index[d] in bounced:
            if d + 1 < len(fund):
                sold, sold_on, reason = o[d + 1], d + 1, "bounce"
            else:
                reason = "bounced: sell at the next open"
            break
    if sold is None:
        last = len(fund) - 1
        out.update(days=int(last - first + 1), ret=float(c[last] * (1.0 - cost) / (buy * (1.0 + cost)) - 1.0), reason=reason)
        return out
    out.update(status="closed", exit_date=str(fund.index[sold_on].date()), exit_price=float(sold), reason=reason,
               days=int(sold_on - first + 1), ret=float(sold * (1.0 - cost) / (buy * (1.0 + cost)) - 1.0),
               at_open=reason == "bounce")
    return out


def _index_return(index: Optional[pd.DataFrame], result: dict[str, Any]) -> Optional[float]:
    if index is None or not len(index) or not result.get("entry_date"):
        return None
    start = pd.Timestamp(result["entry_date"])
    if start not in index.index:
        return None
    end = pd.Timestamp(result["exit_date"]) if result.get("exit_date") else index.index[-1]
    if end not in index.index:
        return None
    column = "Open" if result.get("at_open") else "Close"
    return float(index.at[end, column] / index.at[start, "Open"] - 1.0)


def review_swings(ledger: SwingLedger, bars: Bars, *, yours: Optional[Plan] = None, recent: int = 80,
                  session: Optional[date] = None) -> SwingRecord:
    """Grade every paper trade. ``session``: the last complete trading day (bars after it are ignored)."""
    from nrscanner.data.provider import last_closed_session
    session = session or last_closed_session()
    rows = ledger.calls()
    record = SwingRecord(plan_label=core.TESTED.label, yours_label=yours.label if yours else "", calls=len(rows))
    if not rows:
        record.headline = "No practice trades yet. The first one appears the next time a strong stock with a 2x fund dips."
        return record
    cache: dict[str, Optional[pd.DataFrame]] = {}

    def load(symbol: str) -> Optional[pd.DataFrame]:
        if symbol not in cache:
            try:
                frame = bars(symbol)
                frame = frame[frame.index <= pd.Timestamp(session)] if frame is not None and len(frame) else None
                cache[symbol] = frame if frame is not None and len(frame) else None
            except Exception:  # noqa: BLE001
                log.warning("swing record: no prices for %s", symbol)
                cache[symbol] = None
        return cache[symbol]

    index = load(INDEX)
    out: list[SwingCall] = []
    for row in rows:
        day = date.fromisoformat(row["day"])
        fund, stock = load(row["fund"]), load(row["symbol"])
        result = grade(day, fund, stock, core.TESTED)
        call = SwingCall(date=row["day"], symbol=row["symbol"], name=row["name"] or "", fund=row["fund"],
                         status=result["status"], entry_date=result.get("entry_date"), entry_price=result.get("entry_price"),
                         exit_date=result.get("exit_date"), exit_price=result.get("exit_price"), reason=result.get("reason", ""),
                         days=result.get("days"), ret=result.get("ret"), index_ret=_index_return(index, result))
        if call.status == "closed" and call.ret is not None:
            call.win = call.ret > 0
        if yours is not None:
            mine = grade(day, fund, stock, yours)
            call.yours_status, call.yours_ret, call.yours_reason = mine["status"], mine.get("ret"), mine.get("reason", "")
        out.append(call)
    done = [c for c in out if c.status == "closed" and c.ret is not None]
    record.recent = out[:recent]
    record.closed = len(done)
    if not done:
        record.headline = (f"{len(out)} practice trade{'s' if len(out) != 1 else ''} written down; none has finished yet. "
                           "A trade finishes within about two weeks.")
        return record
    record.wins = sum(1 for c in done if c.win)
    record.win_rate = record.wins / len(done)
    record.avg = sum(c.ret for c in done) / len(done)
    indexed = [c.index_ret for c in done if c.index_ret is not None]
    record.index_avg = sum(indexed) / len(indexed) if indexed else None
    mine_done = [c for c in out if c.yours_status == "closed" and c.yours_ret is not None]
    if yours is not None and mine_done:
        record.yours_closed = len(mine_done)
        record.yours_wins = sum(1 for c in mine_done if c.yours_ret > 0)
        record.yours_avg = sum(c.yours_ret for c in mine_done) / len(mine_done)
    record.headline = (f"{record.wins} of {len(done)} finished practice trades made money ({fmt.pct(record.win_rate, 0)}); "
                       f"{fmt.pct(record.avg, 1, signed=True)} a trade on average"
                       + (f", against {fmt.pct(record.index_avg, 1, signed=True)} for the S&P 500 fund over the same days"
                          if record.index_avg is not None else "") + "."
                       + (" Too few trades to mean much yet." if len(done) < 30 else ""))
    return record


# ---------------------------------------------------------------------------------------------- portfolio tracker
def swing_status(closes: pd.Series, factor: Optional[float], bought: Optional[date], *, gain_pct: Optional[float] = None,
                 weight: Optional[float] = None, symbol: str = "It") -> Optional[SwingStatus]:
    """Where a leveraged holding stands against the tested quick-swing plan.

    ``closes``: the fund's daily closes; ``factor``: its daily multiple (2, 3, -2 ...); ``bought``: the day the
    position was opened. What the fund follows is rebuilt from the fund's own daily moves."""
    if bought is None or closes is None or len(closes) < core.BOUNCE_DAYS + 1:
        return None
    multiple = abs(factor) if factor else core.FACTOR
    followed = (1.0 + closes.astype(float).pct_change().fillna(0.0) / multiple).cumprod()
    above = followed > followed.rolling(core.BOUNCE_DAYS).mean()
    since = closes.index >= pd.Timestamp(bought)
    held = int(since.sum())
    if held < 1:
        return None
    bounced = above[since]
    bounced_on = bounced.index[bounced.to_numpy()][0].date() if bounced.any() else None
    status = SwingStatus(trading_days=held, limit=core.MAX_DAYS, bounced_on=bounced_on,
                         stop_hit=gain_pct is not None and gain_pct <= -core.SAFETY_STOP,
                         too_big=weight is not None and weight > core.STAKE + 1e-9)
    reasons = []
    if status.stop_hit:
        reasons.append(f"it is down {fmt.pct(abs(gain_pct), 0)} from what you paid, past the {fmt.pct(core.SAFETY_STOP, 0)} safety stop")
    if bounced_on:
        reasons.append(f"what it follows closed back above its 5-day average on {bounced_on:%b %-d}")
    if held >= core.MAX_DAYS:
        reasons.append(f"you have held it {held} trading days, and the plan's limit is {core.MAX_DAYS}")
    if reasons:
        status.action = "sell"
        status.text = f"{symbol}: the tested quick-swing plan would sell at the next open — " + "; ".join(reasons) + "."
    else:
        left = core.MAX_DAYS - held
        status.text = (f"{symbol}: day {held} of {core.MAX_DAYS} for a quick swing. The tested plan sells at the open after "
                       f"what it follows first closes above its 5-day average, or in {left} more trading "
                       f"day{'s' if left != 1 else ''}, whichever comes first.")
    if status.too_big:
        status.text += (f" It is {fmt.pct(weight, 0)} of your money; the tested size is {fmt.pct(core.STAKE, 0)} or less, "
                        "because one bad trade has lost more than half.")
    return status
