"""Input assembly for the technical engine (spec section 0: input contract)."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass
class TechInputs:
    symbol: str
    px: pd.DataFrame                 # split-adjusted OHLCV in traded price space, index = session dates
    tr_close: pd.Series              # total-return close (split + dividend adjusted)
    bench_tr: pd.Series | None       # benchmark total-return close
    sector_tr: pd.Series | None      # sector ETF total-return close
    bench_px: pd.DataFrame | None    # benchmark bars (market regime)
    vix: pd.Series | None
    exchange_country: str            # "US" | "CA"  -> tick-size rule
    last_earnings_session: pd.Timestamp | None   # first session that traded on the last report
    next_earnings_session: pd.Timestamp | None   # first session that will trade on the next report
    fair_value: float | None = None
    analyst_target_mean: float | None = None
    as_of: pd.Timestamp | None = None


def split_bases(raw: pd.DataFrame) -> tuple[pd.DataFrame, pd.Series]:
    """yfinance history(auto_adjust=False) -> (px, tr_close)."""
    px = raw[["Open", "High", "Low", "Close", "Volume"]].astype(float).copy()
    bad = px[["Open", "High", "Low", "Close"]].isna().any(axis=1) | (px["Close"] <= 0)
    px = px[~bad]
    tr = raw["Adj Close"].astype(float).reindex(px.index)
    return px, tr


def reaction_session(ts: pd.Timestamp, sessions: pd.DatetimeIndex) -> pd.Timestamp | None:
    """First session whose price reflects an earnings release stamped ``ts`` (exchange-local time).

    Released at/after 16:00 -> next session; otherwise the same session (or the next one if that
    day is not a session). Returns None when that session is beyond the data.
    """
    day = pd.Timestamp(ts.date())
    days = sessions.tz_localize(None).normalize() if sessions.tz is not None else sessions.normalize()
    i = int(np.searchsorted(days.to_numpy(), np.datetime64(day), side="left"))
    if i < len(days) and days[i] == day and (ts.hour, ts.minute) >= (16, 0):
        i += 1
    elif i < len(days) and days[i] != day:
        pass                                                  # non-session day: i already points to the next session
    return sessions[i] if i < len(sessions) else None


def sessions_until(ts: pd.Timestamp | None, as_of: pd.Timestamp) -> int | None:
    """Business days from as_of (exclusive) to the reaction session of a future release (inclusive)."""
    if ts is None:
        return None
    day = pd.Timestamp(ts.date())
    if (ts.hour, ts.minute) >= (16, 0):
        day = day + pd.offsets.BDay(1)
    a = pd.Timestamp(as_of.date())
    if day <= a:
        return 0
    return int(np.busday_count(a.date(), day.date()))
