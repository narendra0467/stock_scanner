"""Seasonal windows: stretches of the calendar in which a stock has risen in most years — tested honestly.

A window is a run of one to four calendar months ("Sep to Nov"). For every year with prices, the window's
return is measured with dividends reinvested and a round-trip trading cost taken off. A window passes only if,
over at least ten years:

* it rose in at least 70% of the years, and at least 12 points more often than the stock's typical window of
  the same length (a stock that rises most of the time anyway is not "seasonal");
* it worked in the earlier half of the years AND in the later half (a pattern that has faded is not shown);
* the average gain after costs is at least 1%;
* chance alone would give a record this good less than 0.5% of the time (a binomial test against the stock's own
  rate of rising).

Why so strict: trying 48 windows on one stock makes some look good by luck. Calibrated on random prices, a 5%
cut-off "found" a seasonal window in 51% of made-up stocks — and in 53% of real ones, so nearly all of it was luck.
At 0.5% a made-up stock shows a window about 1 time in 20, while about 1 real stock in 10 does. The market scan
also runs a walk-forward test of the whole method (see ``evidence``).

    table = window_table(closes)               # one row per window per year
    stats = evaluate(table)                    # one row per window, with the pass tests
    report = analyze_seasonal(closes, today)   # SeasonalReport for the dashboard
"""

from __future__ import annotations

import calendar
import math
from datetime import date
from typing import Optional

import numpy as np
import pandas as pd

from nrscanner import fmt
from nrscanner.models import MonthStat, SeasonalReport, SeasonalWindow, SeasonalYear

MONTHS = [calendar.month_abbr[m] for m in range(1, 13)]
MONTH_NAMES = [calendar.month_name[m] for m in range(1, 13)]
LENGTHS = (1, 2, 3, 4)
TESTED = 12 * len(LENGTHS)
ROUND_TRIP_COST = 0.003                 # 0.3% to buy and sell again (spread + commission), taken off every year
MIN_YEARS = 10
MAX_YEARS = 30                          # older years say little about today's business
MIN_HIT = 0.70
MIN_EDGE = 0.12                         # must beat the stock's own typical window by this many points
MIN_HALF_HIT = 0.60
MIN_AVG = 0.01
MAX_P = 0.005                           # calibrated: a random-price stock passes about 1 time in 20
STRONG_P = 0.05 / TESTED                # survives trying every window (Bonferroni)
MAX_WINDOWS = 3


def complete_months(closes: pd.Series, today: date) -> pd.Series:
    """Drop the current, unfinished month."""
    if closes is None or not len(closes):
        return pd.Series(dtype=float)
    current = pd.Timestamp(today.year, today.month, 1)
    return closes[closes.index < current]


def _ordinal(ts: pd.Timestamp) -> int:
    return ts.year * 12 + ts.month - 1


def window_table(closes: pd.Series, today: date) -> pd.DataFrame:
    """One row per (start month, length, start year): columns start, length, year, end_ord, ret (after costs).

    ``closes`` are monthly closes indexed by the first day of the month; only complete months are used and a
    window counts only when every one of its months has a price."""
    closes = complete_months(closes, today)
    columns = ["start", "length", "year", "end_ord", "ret"]
    if len(closes) < 13:
        return pd.DataFrame(columns=columns)
    ordinals = np.array([_ordinal(ts) for ts in closes.index])
    full = pd.Series(closes.values, index=ordinals).reindex(range(ordinals.min(), ordinals.max() + 1))
    log_ret = np.log(full / full.shift(1))                   # NaN where a month (or the one before) is missing
    frames = []
    for length in LENGTHS:
        summed = log_ret.rolling(length, min_periods=length).sum().dropna()
        if summed.empty:
            continue
        end_ord = summed.index.to_numpy()
        start_ord = end_ord - (length - 1)
        frames.append(pd.DataFrame({"start": start_ord % 12 + 1, "length": length, "year": start_ord // 12,
                                    "end_ord": end_ord, "ret": np.expm1(summed.to_numpy()) - ROUND_TRIP_COST}))
    if not frames:
        return pd.DataFrame(columns=columns)
    return pd.concat(frames, ignore_index=True)


def binomial_tail(hits: int, n: int, p: float) -> float:
    """P(X >= hits) for X ~ Binomial(n, p)."""
    if n <= 0:
        return 1.0
    p = min(max(p, 1e-9), 1 - 1e-9)
    return float(min(1.0, sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(hits, n + 1))))


def evaluate(table: pd.DataFrame, *, before_ord: Optional[int] = None, max_years: int = MAX_YEARS) -> pd.DataFrame:
    """Statistics and pass/fail for every window, using only window-years that ended before ``before_ord``
    (a month ordinal; None = all) and at most the last ``max_years`` start years. Sorted best first."""
    if table is None or table.empty:
        return pd.DataFrame()
    data = table if before_ord is None else table[table["end_ord"] < before_ord]
    if data.empty:
        return pd.DataFrame()
    last_year = int(data["year"].max())
    data = data[data["year"] > last_year - max_years]
    keys = ["start", "length"]
    data = data.assign(up=data["ret"] > 0).sort_values("year")
    base = data.groupby("length")["up"].mean()
    stats = data.groupby(keys).agg(years=("ret", "size"), hits=("up", "sum"), avg=("ret", "mean"),
                                   median=("ret", "median"), worst=("ret", "min"), best=("ret", "max")).reset_index()
    stats["hit_rate"] = stats["hits"] / stats["years"]
    stats["base_rate"] = stats["length"].map(base)
    # consistency: the earlier and later halves of each window's own years
    position = data.groupby(keys).cumcount()
    early_half = position < data.groupby(keys)["year"].transform("size") // 2
    index = pd.MultiIndex.from_frame(stats[keys])
    stats["early"] = data[early_half].groupby(keys)["up"].mean().reindex(index).to_numpy()
    stats["recent"] = data[~early_half].groupby(keys)["up"].mean().reindex(index).to_numpy()
    candidate = ((stats["years"] >= MIN_YEARS) & (stats["hit_rate"] >= MIN_HIT)
                 & (stats["hit_rate"] - stats["base_rate"] >= MIN_EDGE) & (stats["avg"] >= MIN_AVG)
                 & (stats["median"] > 0) & (stats["early"] >= MIN_HALF_HIT) & (stats["recent"] >= MIN_HALF_HIT))
    stats["p"] = 1.0
    for i in np.flatnonzero(candidate.to_numpy()):
        row = stats.iloc[i]
        stats.iat[i, stats.columns.get_loc("p")] = binomial_tail(int(row["hits"]), int(row["years"]), float(row["base_rate"]))
    stats["passed"] = candidate & (stats["p"] <= MAX_P)
    return stats.sort_values(["passed", "p", "avg"], ascending=[False, True, False]).reset_index(drop=True)


def window_months(start: int, length: int) -> list[int]:
    return [(start - 1 + k) % 12 + 1 for k in range(length)]


def pick_windows(stats: pd.DataFrame, limit: int = MAX_WINDOWS) -> pd.DataFrame:
    """The best passing windows that do not overlap each other."""
    if stats is None or stats.empty:
        return pd.DataFrame()
    kept, taken = [], set()
    for i, row in stats[stats["passed"]].iterrows():
        months = set(window_months(int(row["start"]), int(row["length"])))
        if months & taken:
            continue
        kept.append(i)
        taken |= months
        if len(kept) >= limit:
            break
    return stats.loc[kept]


def label(start: int, length: int) -> str:
    end = window_months(start, length)[-1]
    return MONTHS[start - 1] if length == 1 else f"{MONTHS[start - 1]} to {MONTHS[end - 1]}"


def _month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def status(start: int, length: int, today: date) -> dict:
    """Where today falls relative to the window: open / ending (last month) / next (starts next month) / later."""
    months = window_months(start, length)
    current = today.month
    if current in months:
        position = months.index(current)
        start_year = today.year - (1 if current < start else 0)
        end_month = months[-1]
        end_year = start_year + (1 if end_month < start else 0)
        ends = _month_end(end_year, end_month)
        remaining = length - position - 1
        state = "ending" if remaining == 0 else "open"
        text = (f"Open now — ends at the end of {MONTH_NAMES[end_month - 1]}" if state == "ending"
                else f"Open now — runs to the end of {MONTH_NAMES[end_month - 1]}")
        return {"status": state, "months_to_start": 0, "text": text, "ends": ends.isoformat(),
                "starts": date(start_year, start, 1).isoformat()}
    ahead = (start - current) % 12
    start_year = today.year + (1 if start < current else 0)
    end_month = months[-1]
    end_year = start_year + (1 if end_month < start else 0)
    state = "next" if ahead == 1 else "later"
    text = (f"Opens next month ({MONTH_NAMES[start - 1]})" if ahead == 1
            else f"Opens in {MONTH_NAMES[start - 1]} — in {ahead} months")
    return {"status": state, "months_to_start": ahead, "text": text,
            "ends": _month_end(end_year, end_month).isoformat(), "starts": date(start_year, start, 1).isoformat()}


def strength(p: float) -> tuple[str, str]:
    if p <= STRONG_P:
        return "strong", "Strong — very unlikely to be luck"
    return "moderate", "Moderate — passes, but luck cannot be ruled out"


def to_window(row: pd.Series, table: pd.DataFrame, today: date,
              market: Optional[pd.DataFrame] = None) -> SeasonalWindow:
    start, length = int(row["start"]), int(row["length"])
    rows = table[(table["start"] == start) & (table["length"] == length)].sort_values("year")
    last_year = int(table["year"].max())
    rows = rows[rows["year"] > last_year - MAX_YEARS]
    worst_row = rows.loc[rows["ret"].idxmin()]
    level, level_label = strength(float(row["p"]))
    where = status(start, length, today)
    span = "month" if length == 1 else f"{length}-month stretch"
    text = (f"{label(start, length)}: rose in {int(row['hits'])} of {int(row['years'])} years "
            f"({fmt.pct(row['hit_rate'], 0)}), against {fmt.pct(row['base_rate'], 0)} for any {span} of this stock. "
            f"Average {fmt.pct(row['avg'], 1, signed=True)} after trading costs; worst year {int(worst_row['year'])} "
            f"({fmt.pct(worst_row['ret'], 1, signed=True)}).")
    market_hit, beat, market_years = None, None, 0
    if market is not None and not market.empty:
        same = market[(market["start"] == start) & (market["length"] == length)].set_index("year")["ret"]
        paired = rows.set_index("year")["ret"].to_frame("stock").join(same.rename("market"), how="inner")
        if len(paired) >= MIN_YEARS:
            market_years = len(paired)
            market_hit = float((paired["market"] > 0).mean())
            beat = int((paired["stock"] > paired["market"]).sum())
            text += (f" The S&P 500 rose in {fmt.pct(market_hit, 0)} of the same windows, and the stock beat it in "
                     f"{beat} of {market_years} years")
            text += (" — so much of this is the whole market's season, not the company's." if beat / market_years < 0.6
                     else ".")
    return SeasonalWindow(
        start_month=start, months=length, label=label(start, length), years=int(row["years"]), hits=int(row["hits"]),
        hit_rate=float(row["hit_rate"]), base_rate=float(row["base_rate"]), avg_return=float(row["avg"]),
        median_return=float(row["median"]), worst=float(row["worst"]), worst_year=int(worst_row["year"]),
        best=float(row["best"]), early_hit_rate=float(row["early"]), recent_hit_rate=float(row["recent"]),
        p_value=float(row["p"]), market_hit_rate=market_hit, beat_market=beat, market_years=market_years,
        strength=level, strength_label=level_label, status=where["status"],
        status_text=where["text"], months_to_start=where["months_to_start"], ends=where["ends"], starts=where["starts"],
        text=text, history=[SeasonalYear(year=int(r.year), ret=float(r.ret)) for r in rows.itertuples()])


def month_profile(table: pd.DataFrame) -> list[MonthStat]:
    if table is None or table.empty:
        return []
    single = table[table["length"] == 1]
    single = single[single["year"] > int(table["year"].max()) - MAX_YEARS]
    out = []
    for month in range(1, 13):
        values = single.loc[single["start"] == month, "ret"] + ROUND_TRIP_COST     # the profile shows raw returns
        out.append(MonthStat(month=month, label=MONTHS[month - 1], avg=float(values.mean()) if len(values) else None,
                             hit_rate=float((values > 0).mean()) if len(values) else None, years=int(len(values))))
    return out


def analyze_seasonal(closes: pd.Series, today: date, market: Optional[pd.Series] = None) -> SeasonalReport:
    """``market``: monthly closes of the S&P 500, to show how much of a window is the whole market's season."""
    table = window_table(closes, today)
    market_table = window_table(market, today) if market is not None and len(market) else None
    if table.empty:
        return SeasonalReport(reason="not enough monthly prices")
    years = sorted(set(table.loc[table["length"] == 1, "year"]))
    years = [y for y in years if y > max(years) - MAX_YEARS]
    if len(years) < MIN_YEARS:
        return SeasonalReport(reason=f"only {len(years)} years of prices — at least {MIN_YEARS} are needed to test a "
                                     "seasonal pattern", years=len(years))
    stats = evaluate(table)
    picked = pick_windows(stats)
    windows = [to_window(row, table, today, market_table) for _, row in picked.iterrows()]
    windows.sort(key=lambda w: (w.months_to_start, -w.hit_rate))
    if windows:
        first = windows[0]
        headline = (f"{len(windows)} seasonal window{'s' if len(windows) != 1 else ''} passed the tests. "
                    f"{first.label}: {first.status_text}.")
    else:
        headline = (f"No seasonal pattern passed the tests across {len(years)} years. "
                    "The calendar does not give this stock a reliable good time to own it.")
    return SeasonalReport(available=True, years=len(years), first_year=years[0], last_year=years[-1], tested=TESTED,
                          windows=windows, months=month_profile(table), headline=headline)
