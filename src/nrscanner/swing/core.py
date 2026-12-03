"""Quick swings through a 2x daily fund: the rules and the arithmetic that tests them. Pure functions.

    panel = build_panel({symbol: daily bars})      every stock side by side, with its signals and its 2x fund
    evaluate(panel, plan)                          how an exit plan did on every past setup
    evaluate_symbol(panel, "NVDA", plan)           ... on one stock
    account(panel, plan)                           what a small account taking those trades would have made

How the test avoids flattering itself:

* A decision is made on a day's close with data up to that close; the buy is at the NEXT day's open.
* A target or a stop is a resting order. It fills at its price, or at the open when the open has already
  passed it. When both sit inside one day's range, the stop is assumed to have come first.
* Each stock's 2x fund is simulated from the stock's own bars (most single-stock 2x funds are only a few
  years old): every day it moves 2x the stock's move from the previous close, less DRAG a year for fees and
  borrowing. DRAG and COST were set so the simulation matches real funds (NVDL, TSLL, MSFU, AMZU, GGLL, AAPU).
* The stock list is today's large companies. They all survived and grew, so every return is flattered; the
  fair reading is a plan against the "any momentum day" figure beside it, which carries the same bias.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import pandas as pd
from pandas.tseries.holiday import (AbstractHolidayCalendar, GoodFriday, Holiday, USLaborDay, USMartinLutherKingJr,
                                    USMemorialDay, USPresidentsDay, USThanksgivingDay, nearest_workday,
                                    sunday_to_monday)
from pandas.tseries.offsets import CustomBusinessDay

FACTOR = 2.0
DRAG = 0.10                 # a year: fees plus the cost of borrowing the second half of the position
COST = 0.001                # per side: half the spread and slippage on a single-stock 2x fund
LOOKBACK = 126              # momentum is measured over about six months ...
TOP = 0.80                  # ... and means the top 20% of the list, in an uptrend
RSI_DAYS, RSI_DIP = 2, 10.0
BOUNCE_DAYS = 5             # "the first bounce": the first close back above this many days' average
MAX_DAYS = 10
SAFETY_STOP = 0.20
SLOTS, STAKE = 5, 0.10      # the small account: up to five positions of 10% each
SPLIT = "2017-01-01"        # results are shown before and since this date
WICK = 0.20                 # a high or low this far beyond both the open and the close is a bad print


@dataclass(frozen=True)
class Plan:
    """How a position is closed. Fractions of the entry price; None = no such order."""

    target: Optional[float] = None
    stop: Optional[float] = None
    days: int = MAX_DAYS
    bounce: bool = False        # sell at the next open after the first close above the 5-day average

    @property
    def label(self) -> str:
        parts = []
        if self.bounce:
            parts.append("sell on the first bounce")
        if self.target is not None:
            parts.append(f"+{self.target * 100:g}% target")
        parts.append(f"−{self.stop * 100:g}% stop" if self.stop is not None else "no stop")
        return ", ".join(parts) + f", {self.days} days at most"


TESTED = Plan(target=None, stop=SAFETY_STOP, days=MAX_DAYS, bounce=True)
QUICK = Plan(target=0.10, stop=0.05, days=MAX_DAYS, bounce=False)
TIGHT = Plan(target=0.05, stop=0.03, days=5, bounce=False)


def clean_plan(target: Optional[float], stop: Optional[float], days: int, bounce: bool) -> Plan:
    """A plan from user input (fractions), kept inside sensible bounds."""
    target = None if not target or target <= 0 else min(max(float(target), 0.005), 5.0)
    stop = None if not stop or stop <= 0 else min(max(float(stop), 0.005), 0.95)
    return Plan(target=target, stop=stop, days=int(min(max(int(days or MAX_DAYS), 1), 60)), bounce=bool(bounce))


@dataclass
class Panel:
    """Every stock side by side: one row per trading day, one column per stock (NaN before it listed)."""

    dates: pd.DatetimeIndex
    symbols: list[str]
    close: np.ndarray
    momentum: np.ndarray            # bool: a momentum stock on that close
    dip: np.ndarray                 # bool: momentum and a sharp two-to-three day fall
    breakout: np.ndarray            # bool: momentum and a new 20-day closing high
    ready: np.ndarray               # bool: enough history to judge
    back_up: np.ndarray             # bool: closed above its 5-day average
    rank: np.ndarray                # 0..1: where its six-month gain stands in the list
    gain: np.ndarray                # its six-month gain
    rsi: np.ndarray
    fund_o: np.ndarray
    fund_h: np.ndarray
    fund_l: np.ndarray
    fund_c: np.ndarray
    bad_prints: int = 0
    index: dict[str, int] = field(default_factory=dict)

    def column(self, symbol: str) -> Optional[int]:
        return self.index.get(symbol)


def _roll_mean(x: np.ndarray, n: int) -> np.ndarray:
    """Mean of the last ``n`` rows of each column; NaN until ``n`` values in a row are present."""
    finite = np.isfinite(x)
    total = np.cumsum(np.where(finite, x, 0.0), axis=0, dtype=np.float64)
    seen = np.cumsum(finite, axis=0, dtype=np.int32)
    out = np.full(x.shape, np.nan, dtype=np.float64)
    if len(x) >= n:
        total[n:] -= total[:-n].copy()
        seen[n:] -= seen[:-n].copy()
        out[n - 1:] = np.where(seen[n - 1:] == n, total[n - 1:] / n, np.nan)
    return out


def _shift(x: np.ndarray, n: int = 1) -> np.ndarray:
    out = np.full(x.shape, np.nan, dtype=x.dtype)
    out[n:] = x[:-n]
    return out


def wilder_rsi(close: np.ndarray, n: int) -> np.ndarray:
    """Wilder's RSI of each column (the usual recursive average, started after ``n`` changes)."""
    delta = pd.DataFrame(close).diff()
    up = delta.clip(lower=0.0).ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean().to_numpy(dtype=float)
    down = (-delta.clip(upper=0.0)).ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean().to_numpy(dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        out = 100.0 - 100.0 / (1.0 + up / down)
    out = np.where(down > 0, out, 100.0)
    out[~(np.isfinite(up) & np.isfinite(down))] = np.nan
    return out


CHUNK = 64                  # stocks worked on together: keeps the working memory small


def build_panel(frames: dict[str, pd.DataFrame], *, dates: Optional[pd.DatetimeIndex] = None,
                consume: bool = False) -> Panel:
    """``frames``: {symbol: daily bars with Open, High, Low, Close}, already adjusted for splits and
    dividends. ``dates`` fixes the calendar (default: every date any stock traded). ``consume`` empties
    ``frames`` as it goes, so the raw bars and the panel are never both fully in memory.

    Worked out a few dozen stocks at a time and stored as 32-bit numbers: 450 stocks over 17 years
    need well under 100 MB."""
    symbols = sorted(s for s, f in frames.items() if f is not None and len(f))
    if not symbols:
        raise ValueError("no price history to build the swing panel from")
    if dates is None:
        dates = pd.DatetimeIndex(sorted(set().union(*(frames[s].index for s in symbols))))
    days, shape = len(dates), (len(dates), len(symbols))
    close, gain, rsi, fund_o, fund_h, fund_l, fund_c = (np.full(shape, np.nan, dtype=np.float32) for _ in range(7))
    uptrend, long_enough, back_up, hi20 = (np.zeros(shape, dtype=bool) for _ in range(4))
    bad_prints = 0
    for at in range(0, len(symbols), CHUNK):
        names = symbols[at:at + CHUNK]
        cols = slice(at, at + len(names))
        c, o, h, l = (np.full((days, len(names)), np.nan) for _ in range(4))          # noqa: E741
        for k, symbol in enumerate(names):
            bars = (frames.pop(symbol) if consume else frames[symbol]).reindex(dates)
            c[:, k], o[:, k] = bars["Close"].to_numpy(float), bars["Open"].to_numpy(float)
            h[:, k], l[:, k] = bars["High"].to_numpy(float), bars["Low"].to_numpy(float)
        with np.errstate(invalid="ignore", divide="ignore"):
            c[~(c > 0)] = np.nan
            o = np.where(o > 0, o, c)
            top, bottom = np.fmax(o, c), np.fmin(o, c)
            h = np.where(h >= top, h, top)
            l = np.where((l <= bottom) & (l > 0), l, bottom)                           # noqa: E741
            bad = (h > top * (1 + WICK)) | (l < bottom * (1 - WICK))
            bad_prints += int(bad.sum())
            h = np.where(h <= top * (1 + WICK), h, top)
            l = np.where(l >= bottom * (1 - WICK), l, bottom)                          # noqa: E741
            ma50, ma200 = _roll_mean(c, 50), _roll_mean(c, 200)
            uptrend[:, cols] = (c > ma50) & (ma50 > ma200)
            long_enough[:, cols] = np.isfinite(ma200)
            back_up[:, cols] = c > _roll_mean(c, BOUNCE_DAYS)
            gain[:, cols] = c / _shift(c, LOOKBACK) - 1.0
            rsi[:, cols] = wilder_rsi(c, RSI_DAYS)
            if days >= 20:
                hi20[19:, cols] = c[19:] >= np.lib.stride_tricks.sliding_window_view(c, 20, axis=0).max(axis=-1)
            prev = _shift(c)
            step = np.clip(1.0 + FACTOR * (c / prev - 1.0) - DRAG / 252, 1e-4, None)
            level = np.cumprod(np.where(np.isfinite(step), step, 1.0), axis=0)
            base = _shift(level)
            fund_c[:, cols] = np.where(np.isfinite(c), level, np.nan)
            fund_o[:, cols], fund_h[:, cols], fund_l[:, cols] = (
                base * np.clip(1.0 + FACTOR * (px / prev - 1.0), 1e-4, None) for px in (o, h, l))
            close[:, cols] = c
    rank = np.full(shape, np.nan, dtype=np.float32)
    strong = np.zeros(shape, dtype=bool)
    for at in range(0, days, 512):                               # where each six-month gain stands among the others that day
        ranked = pd.DataFrame(gain[at:at + 512].astype(float)).rank(axis=1, pct=True).to_numpy()
        with np.errstate(invalid="ignore"):
            strong[at:at + 512] = ranked >= TOP
        rank[at:at + 512] = ranked
    ready = long_enough & np.isfinite(gain)
    momentum = ready & strong & uptrend
    was_high = np.zeros(shape, dtype=bool)
    was_high[1:] = hi20[:-1]
    with np.errstate(invalid="ignore"):
        dip = momentum & (rsi < RSI_DIP)
    return Panel(dates=dates, symbols=symbols, close=close, momentum=momentum, dip=dip,
                 breakout=momentum & hi20 & ~was_high, ready=ready, back_up=back_up, rank=rank, gain=gain,
                 rsi=rsi, fund_o=fund_o, fund_h=fund_h, fund_l=fund_l, fund_c=fund_c, bad_prints=bad_prints,
                 index={s: i for i, s in enumerate(symbols)})


# ---------------------------------------------------------------------------------------------- exits
STOPPED, TARGET, BOUNCED, TIMED = 1, 2, 3, 4
_EMPTY = (np.array([], dtype=int), np.array([], dtype=int), np.array([], dtype=float), np.array([], dtype=int))


def run_exits(o: np.ndarray, h: np.ndarray, l: np.ndarray, c: np.ndarray, up5: np.ndarray,  # noqa: E741
              decide: np.ndarray, plan: Plan, cost: float = COST) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Close every position opened the day after each index in ``decide``.

    Returns (entry day, exit day, net return, reason) per trade; positions may overlap (see ``no_overlap``).
    A decision too close to the end of the data to be closed by the day limit is left out."""
    days = plan.days
    e = decide + 1
    e = e[e + days < len(o)]
    if not len(e):
        return _EMPTY
    idx = e[:, None] + np.arange(days)[None, :]
    O, H, L, C = (x[idx].astype(float) for x in (o, h, l, c))
    after = o[e + days].astype(float)                                   # the open after the last day
    ok = np.isfinite(O).all(axis=1) & np.isfinite(C).all(axis=1) & np.isfinite(after) & (O[:, 0] > 0)
    e, idx, O, H, L, C = e[ok], idx[ok], O[ok], H[ok], L[ok], C[ok]
    n = len(e)
    if not n:
        return _EMPTY
    rows = np.arange(n)
    buy = O[:, 0]
    never = days + 5

    def first(hit: np.ndarray) -> np.ndarray:
        return np.where(hit.any(axis=1), hit.argmax(axis=1), never)

    k_stop, stop_px = np.full(n, never), np.zeros(n)
    if plan.stop is not None:
        level = buy * (1.0 - plan.stop)
        k_stop = first(L <= level[:, None])
        stop_px = np.minimum(O[rows, np.minimum(k_stop, days - 1)], level)
    k_tgt, tgt_px = np.full(n, never), np.zeros(n)
    if plan.target is not None:
        level = buy * (1.0 + plan.target)
        k_tgt = first(H >= level[:, None])
        tgt_px = np.maximum(O[rows, np.minimum(k_tgt, days - 1)], level)
    k_sig, sig_px = np.full(n, never), np.zeros(n)
    if plan.bounce:                                                       # decided at the close of day k, sold at the open of k+1
        k_sig = first(up5[idx])
        sig_px = o[e + np.minimum(k_sig, days - 1) + 1].astype(float)
    k_time = days - 1
    k_order = np.minimum(k_stop, k_tgt)                                   # a tie goes to the stop
    use_stop = (k_stop <= k_tgt) & (k_stop < never)
    by_order = (k_order < never) & (k_order <= np.where(k_sig < never, k_sig, never - 1)) & (k_order <= k_time)
    by_sig = ~by_order & (k_sig < never) & (k_sig < k_time)
    price = np.where(by_order, np.where(use_stop, stop_px, tgt_px), np.where(by_sig, sig_px, C[:, -1]))
    k_out = np.where(by_order, k_order, np.where(by_sig, k_sig + 1, k_time))
    reason = np.where(by_order, np.where(use_stop, STOPPED, TARGET), np.where(by_sig, BOUNCED, TIMED))
    ret = (price * (1.0 - cost)) / (buy * (1.0 + cost)) - 1.0
    return e, e + k_out, ret, reason


def no_overlap(entry: np.ndarray, exit_: np.ndarray) -> np.ndarray:
    """One position per stock at a time: keep a trade only if the one before it has closed."""
    keep = np.zeros(len(entry), dtype=bool)
    free = -1
    for i in range(len(entry)):
        if entry[i] > free:
            keep[i] = True
            free = exit_[i]
    return keep


def _column(panel: Panel, j: int) -> tuple[np.ndarray, ...]:
    return panel.fund_o[:, j], panel.fund_h[:, j], panel.fund_l[:, j], panel.fund_c[:, j], panel.back_up[:, j]


def _trigger(panel: Panel, trigger: str) -> np.ndarray:
    return {"dip": panel.dip, "breakout": panel.breakout, "momentum": panel.momentum}[trigger]


def trades(panel: Panel, plan: Plan, trigger: str = "dip", *, overlap: bool = False,
           symbol: Optional[str] = None) -> pd.DataFrame:
    """Every past trade: columns symbol (column number), entry, exit (day numbers), ret, reason."""
    table = _trigger(panel, trigger)
    columns = range(len(panel.symbols)) if symbol is None else [panel.index[symbol]] if symbol in panel.index else []
    parts = []
    for j in columns:
        decide = np.flatnonzero(table[:, j])
        if not len(decide):
            continue
        e, x, ret, why = run_exits(*_column(panel, j), decide, plan)
        if not len(e):
            continue
        if not overlap:
            keep = no_overlap(e, x)
            e, x, ret, why = e[keep], x[keep], ret[keep], why[keep]
        parts.append(pd.DataFrame({"symbol": j, "entry": e, "exit": x, "ret": ret, "reason": why}))
    if not parts:
        return pd.DataFrame({"symbol": [], "entry": [], "exit": [], "ret": [], "reason": []})
    return pd.concat(parts, ignore_index=True)


def summary(frame: pd.DataFrame, panel: Panel) -> dict:
    """Plain statistics of a set of trades."""
    n = len(frame)
    if not n:
        return {"trades": 0}
    r = frame["ret"].to_numpy(float)
    wins, losses = r[r > 0], r[r <= 0]
    split = int(panel.dates.searchsorted(pd.Timestamp(SPLIT)))
    early, late = r[frame["entry"].to_numpy() < split], r[frame["entry"].to_numpy() >= split]
    why = frame["reason"].to_numpy()
    return {"trades": int(n), "win_rate": float((r > 0).mean()), "avg": float(r.mean()),
            "avg_win": float(wins.mean()) if len(wins) else None, "avg_loss": float(losses.mean()) if len(losses) else None,
            "worst": float(r.min()), "best": float(r.max()),
            "avg_days": float((frame["exit"] - frame["entry"] + 1).mean()),
            "stopped": float((why == STOPPED).mean()), "hit_target": float((why == TARGET).mean()),
            "early_avg": float(early.mean()) if len(early) else None, "early_trades": int(len(early)),
            "late_avg": float(late.mean()) if len(late) else None, "late_trades": int(len(late)),
            "first": str(panel.dates[int(frame["entry"].min())].date())}


def evaluate(panel: Panel, plan: Plan, trigger: str = "dip") -> dict:
    """The plan on every past setup, and on "any momentum day" for comparison."""
    out = summary(trades(panel, plan, trigger), panel)
    every = trades(panel, plan, "momentum", overlap=True)
    out["any_day_avg"] = float(every["ret"].mean()) if len(every) else None
    out["any_day_win_rate"] = float((every["ret"] > 0).mean()) if len(every) else None
    return out


def evaluate_symbol(panel: Panel, symbol: str, plan: Plan, trigger: str = "dip") -> dict:
    return summary(trades(panel, plan, trigger, symbol=symbol), panel)


# ---------------------------------------------------------------------------------------------- a small account
def account(panel: Panel, plan: Plan, *, trigger: str = "dip", slots: int = SLOTS, stake: float = STAKE,
            pick: str = "momentum", seed: int = 0) -> pd.Series:
    """Daily value of $1 taking the setups a person could take: at most ``slots`` positions of ``stake`` of the
    account each, one per stock, cash earning nothing. When more setups appear than there are free slots,
    ``pick`` chooses: "momentum" (strongest six-month gain first) or "random". A trade's result is booked on
    the day it closes."""
    every = trades(panel, plan, trigger, overlap=True)
    by_day: dict[int, list[tuple[float, int, int, float]]] = {}
    for sym, entry, exit_, ret in zip(every["symbol"].to_numpy(int), every["entry"].to_numpy(int),
                                      every["exit"].to_numpy(int), every["ret"].to_numpy(float)):
        strength = float(panel.rank[entry - 1, sym])
        by_day.setdefault(int(entry), []).append((strength if np.isfinite(strength) else 0.0, int(sym), int(exit_), float(ret)))
    rng = np.random.default_rng(seed)
    start = int(np.argmax(panel.ready.any(axis=1))) if panel.ready.any() else 0
    equity, open_positions, held, values, taken = 1.0, [], set(), [], 0
    for day in range(start, len(panel.dates)):
        still = []
        for exit_, sym, amount, ret in open_positions:
            if exit_ <= day:
                equity += amount * ret
                held.discard(sym)
            else:
                still.append((exit_, sym, amount, ret))
        open_positions = still
        todays = by_day.get(day)
        if todays:
            order = sorted(todays, reverse=True) if pick == "momentum" else [todays[i] for i in rng.permutation(len(todays))]
            for _, sym, exit_, ret in order:
                if len(open_positions) >= slots:
                    break
                if sym in held:
                    continue
                open_positions.append((exit_, sym, equity * stake, ret))
                held.add(sym)
                taken += 1
        values.append(equity)
    out = pd.Series(values, index=panel.dates[start:])
    out.attrs["trades"] = taken
    return out


def curve_stats(value: pd.Series, since: Optional[str] = None) -> dict:
    """Yearly growth and the deepest fall of a daily value series."""
    value = value.dropna()
    if since:
        value = value.loc[since:]
    if len(value) < 30:
        return {}
    years = (value.index[-1] - value.index[0]).days / 365.25
    if years <= 0 or value.iloc[0] <= 0:
        return {}
    return {"per_year": float((value.iloc[-1] / value.iloc[0]) ** (1 / years) - 1.0),
            "deepest_fall": float((value / value.cummax() - 1.0).min()), "years": float(years),
            "from": str(value.index[0].date())}


class _MarketHolidays(AbstractHolidayCalendar):
    """The days the US stock market is shut. New Year's Day on a Saturday is not made up for on the Friday."""

    rules = [
        Holiday("New Year's Day", month=1, day=1, observance=sunday_to_monday),
        USMartinLutherKingJr, USPresidentsDay, GoodFriday, USMemorialDay,
        Holiday("Juneteenth", month=6, day=19, start_date="2022-06-19", observance=nearest_workday),
        Holiday("Independence Day", month=7, day=4, observance=nearest_workday),
        USLaborDay, USThanksgivingDay,
        Holiday("Christmas Day", month=12, day=25, observance=nearest_workday),
    ]


_TRADING_DAY = CustomBusinessDay(calendar=_MarketHolidays())


def trading_days_after(day, count: int) -> list:
    """The next ``count`` days the US market is open after ``day`` (weekends and market holidays left out)."""
    start = pd.Timestamp(day).normalize() + pd.Timedelta(days=1)
    return [stamp.date() for stamp in pd.date_range(start=start, periods=count, freq=_TRADING_DAY)]


def lone_signals(close: np.ndarray) -> Optional[dict]:
    """Today's signals for one stock that is not in the panel, by the panel's own rules:
    {price, gain, uptrend, rsi, bounce_level, day_range}. None with under 200 days of prices."""
    c = np.asarray(close, dtype=float).reshape(-1, 1)
    c = c[np.isfinite(c[:, 0]) & (c[:, 0] > 0)]
    if len(c) <= max(200, LOOKBACK):
        return None
    ma50, ma200, ma5 = (float(_roll_mean(c, n)[-1, 0]) for n in (50, 200, BOUNCE_DAYS))
    price = float(c[-1, 0])
    moves = np.abs(np.diff(c[-61:, 0]) / c[-61:-1, 0])
    return {"price": price, "gain": float(price / c[-1 - LOOKBACK, 0] - 1.0), "uptrend": bool(price > ma50 > ma200),
            "rsi": float(wilder_rsi(c, RSI_DAYS)[-1, 0]), "bounce_level": ma5,
            "day_range": float(np.median(moves) * FACTOR * 2.0) if len(moves) >= 10 else None}


def normal_range(panel: Panel, j: int, days: int = 60) -> Optional[float]:
    """The simulated 2x fund's typical distance between a day's high and low, as a share of its price."""
    h, l, c = panel.fund_h[-days:, j], panel.fund_l[-days:, j], panel.fund_c[-days - 1:-1, j]   # noqa: E741
    spread = (h - l) / c
    spread = spread[np.isfinite(spread)]
    return float(np.median(spread)) if len(spread) >= 10 else None
