"""Does the timing method work at all? Tested across every stock in the market scan, with no peeking ahead.

Cycle: each month's phase is computed from earlier prices only, so every time a stock entered a phase is a real,
dated signal. What followed over the next six months is compared with the average stock in the scan over the
same months — "did it beat the average stock?" — so a rising or falling market does not flatter the method.

Seasonal (walk-forward): for each test year, windows are chosen exactly as the dashboard chooses them but using
only the years before; then the choice is checked on the test year against the average stock in the same
calendar window. That separates "this company's season" from "the whole market's season".

Both tests use today's large companies, which all survived and grew — their past looks better than a random
stock's did at the time (survivorship bias). The comparisons between groups are fairer than the raw returns.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Iterable

import pandas as pd

from nrscanner import fmt
from nrscanner.models import PhaseEvidence, SeasonalEvidence, SeasonalYearEvidence
from nrscanner.timing.cycle import HORIZON, PHASES, entries
from nrscanner.timing.seasonal import evaluate, pick_windows

SEASONAL_TEST_YEARS = 10
MIN_CYCLE_EVENTS = 200
MIN_SEASONAL_PICKS = 100
BUY_PHASES = ("trough", "early_rise")
SINCE = "2000-01-01"


def cycle_evidence(frames: dict[str, pd.DataFrame]) -> tuple[list[PhaseEvidence], str, str]:
    """(evidence per phase, verdict for buying at trough / early rise, plain text). Each signal's return is
    compared with the median stock in the scan over the same months; since ``SINCE`` only, when the scan has
    enough companies for "the median stock" to mean something."""
    forward = pd.DataFrame({symbol: frame["fwd"] for symbol, frame in frames.items() if len(frame)})
    if forward.empty:
        return [], "unknown", "Not enough price history to test the cycle method."
    typical = forward.median(axis=1)                     # the typical stock's return over the same months
    rows = []
    for symbol, frame in frames.items():
        events = entries(frame)
        events = events[events["fwd"].notna() & (events.index >= SINCE)]
        if events.empty:
            continue
        rows.append(pd.DataFrame({"symbol": symbol, "phase": events["phase"].to_numpy(), "fwd": events["fwd"].to_numpy(),
                                  "excess": (events["fwd"] - typical.reindex(events.index)).to_numpy()}))
    if not rows:
        return [], "unknown", "Not enough price history to test the cycle method."
    data = pd.concat(rows, ignore_index=True).dropna(subset=["excess"])
    out = []
    for phase, label in PHASES.items():
        group = data[data["phase"] == phase]
        if group.empty:
            continue
        out.append(PhaseEvidence(phase=phase, label=label, events=int(len(group)), stocks=int(group["symbol"].nunique()),
                                 up_rate=float((group["fwd"] > 0).mean()), median_return=float(group["fwd"].median()),
                                 beat_rate=float((group["excess"] > 0).mean()), median_excess=float(group["excess"].median())))
    buy = data[data["phase"].isin(BUY_PHASES)]
    if len(buy) < MIN_CYCLE_EVENTS:
        return out, "unknown", "Too few past signals to test the cycle method."
    beat, excess = float((buy["excess"] > 0).mean()), float(buy["excess"].median())
    verdict = "works" if beat >= 0.55 and excess >= 0.01 else "weak" if beat >= 0.52 and excess > 0 else "fails"
    text = (f"Tested on {len(buy):,} moments since {SINCE[:4]} when one of {data['symbol'].nunique():,} large companies "
            f"reached the low point of its swing or started climbing out of it: {fmt.pct(beat, 0)} of them beat the "
            f"typical stock over the next {HORIZON} months (typical difference {fmt.pct(excess, 1, signed=True)}). ")
    text += {"works": "That is a real, if modest, edge.",
             "weak": "That edge is small — only a little better than a coin toss.",
             "fails": "That is no better than a coin toss. Treat this list as beaten-down companies to research, "
                      "not as a buy signal."}[verdict]
    return out, verdict, text


def seasonal_evidence(tables: dict[str, pd.DataFrame], last_year: int) -> SeasonalEvidence:
    """Walk-forward test of the seasonal method over the last ``SEASONAL_TEST_YEARS`` complete years."""
    years = list(range(last_year - SEASONAL_TEST_YEARS + 1, last_year + 1))
    # the average stock in each calendar window of each test year
    every = []
    for table in tables.values():
        if table is not None and not table.empty:
            every.append(table[table["year"].isin(years)][["start", "length", "year", "ret"]])
    if not every:
        return SeasonalEvidence(text="Not enough price history to test the seasonal method.")
    pool = pd.concat(every, ignore_index=True)
    average = pool.groupby(["year", "start", "length"])["ret"].agg(["mean", "median", lambda r: (r > 0).mean()])
    average.columns = ["mean", "median", "hit"]
    picks = []                                            # (year, ret, average ret, average hit, typical ret)
    for table in tables.values():
        if table is None or table.empty:
            continue
        for year in years:
            test = table[table["year"] == year].set_index(["start", "length"])["ret"]
            if test.empty:
                continue
            chosen = pick_windows(evaluate(table, before_ord=year * 12))
            for row in chosen.itertuples():
                key = (int(row.start), int(row.length))
                if key in test.index and (year, *key) in average.index:
                    avg = average.loc[(year, *key)]
                    picks.append((year, float(test.loc[key]), float(avg["mean"]), float(avg["hit"]), float(avg["median"])))
    if len(picks) < MIN_SEASONAL_PICKS:
        return SeasonalEvidence(years=f"{years[0]}–{years[-1]}", picked=len(picks),
                                text="Too few windows passed the tests in past years to judge the seasonal method.")
    frame = pd.DataFrame(picks, columns=["year", "ret", "avg", "avg_hit", "typical"])
    hit, base_hit = float((frame["ret"] > 0).mean()), float(frame["avg_hit"].mean())
    mean, base_mean = float(frame["ret"].mean()), float(frame["avg"].mean())
    beat = float((frame["ret"] > frame["typical"]).mean())
    verdict = "works" if beat >= 0.55 and mean > base_mean else "weak" if beat >= 0.52 and mean > base_mean else "fails"
    by_year = []
    for year, group in frame.groupby("year"):
        by_year.append(SeasonalYearEvidence(year=int(year), picked=int(len(group)),
                                            picked_hit_rate=float((group["ret"] > 0).mean()),
                                            picked_avg=float(group["ret"].mean()),
                                            all_hit_rate=float(group["avg_hit"].mean()), all_avg=float(group["avg"].mean())))
    text = (f"Walk-forward test, {years[0]}–{years[-1]}: each year, windows were chosen using only the years before, "
            f"then checked. The {len(frame):,} windows chosen rose {fmt.pct(hit, 0)} of the time "
            f"(average {fmt.pct(mean, 1, signed=True)} after costs); the average stock in the same calendar windows rose "
            f"{fmt.pct(base_hit, 0)} of the time (average {fmt.pct(base_mean, 1, signed=True)}). The chosen stock beat "
            f"the typical stock in the same months {fmt.pct(beat, 0)} of the time. ")
    text += {"works": "So the seasonal tests have picked better-than-average windows in years they had not seen.",
             "weak": "So the seasonal tests have helped only a little — most of what you see is the whole market's season.",
             "fails": "That is a coin toss: in years they had not seen, the chosen windows did no better than the "
                      "typical stock in the same months. Treat seasonal windows as background, not as a reason to buy."}[verdict]
    return SeasonalEvidence(years=f"{years[0]}–{years[-1]}", picked=len(frame), picked_hit_rate=hit, picked_avg=mean,
                            baseline=int(len(pool)), baseline_hit_rate=base_hit, baseline_avg=base_mean,
                            beat_rate=beat, verdict=verdict, text=text, by_year=by_year)


def phase_counts(phases: Iterable[str]) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for phase in phases:
        if phase:
            counts[phase] += 1
    return {phase: counts.get(phase, 0) for phase in PHASES}

