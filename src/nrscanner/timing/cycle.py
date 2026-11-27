"""The stock's own price cycle: where it sits in its usual up-and-down swing, and what usually followed.

Every month the share price is compared with its average over the previous three years. That gap is put on the
stock's own scale (how far it usually strays, over the last ten years), and so is the direction the gap moved
over the last three months. Together they place the stock on a circle, like the hands of a clock:

    trough -> early rise -> mid-cycle -> late-cycle -> peak -> falling -> trough

Each month's phase uses only prices known at that time, so the history can be replayed honestly: "the last N
times it entered this phase, what happened over the next six months?" The answer is compared with what followed
any month, so a stock that simply rose most of the time does not look like a cycle signal.

    frame = oscillator(closes)                 # level, direction, phase for every month
    report = analyze_cycle(closes)             # CycleReport
"""

from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

from nrscanner import fmt
from nrscanner.models import CyclePoint, CycleReport
from nrscanner.timing.seasonal import binomial_tail

AVERAGE_MONTHS = 36                     # the "usual level": the three-year average price
SCALE_MONTHS = 120                      # how far it usually strays: judged over ten years
SCALE_MIN = 36
DIRECTION_MONTHS = 3
HORIZON = 6                             # months ahead for "what happened next"
ZIGZAG = 1.5                            # a swing counts when the gap reverses this much (in its own units)
MIN_MONTHS = AVERAGE_MONTHS + SCALE_MIN + 24
UNCLEAR = 0.5                           # closer than this to the centre of the circle: no clear swing
SERIES_MONTHS = 120
MIN_EVENTS = 6                          # fewer past examples than this: too few to judge
EDGE_GAP = 0.15                         # up-rate must differ from any month's by this much ...
EDGE_P = 0.10                           # ... and be unlikely to be luck

PHASES = {
    "trough": "Trough", "early_rise": "Early rise", "mid": "Mid-cycle", "late": "Late-cycle",
    "peak": "Peak", "falling": "Falling", "unclear": "No clear swing",
}
HEADLINES = {
    "trough": "Near the low point of its usual swing",
    "early_rise": "Climbing out of a low",
    "mid": "Rising, around its usual level",
    "late": "High in its usual swing and still rising",
    "peak": "Near the high point of its usual swing",
    "falling": "Falling",
    "unclear": "No clear swing right now",
}
CONFIDENCE_LABELS = {"high": "High confidence", "medium": "Medium confidence", "low": "Low confidence"}


def phase_of(angle: float, amplitude: float) -> str:
    """Angle in degrees: atan2(level, direction). -90 = bottom of the swing, +90 = top."""
    if not np.isfinite(angle) or not np.isfinite(amplitude):
        return ""
    if amplitude < UNCLEAR:
        return "unclear"
    if -112.5 <= angle < -67.5:
        return "trough"
    if -67.5 <= angle < -22.5:
        return "early_rise"
    if -22.5 <= angle < 22.5:
        return "mid"
    if 22.5 <= angle < 67.5:
        return "late"
    if 67.5 <= angle < 112.5:
        return "peak"
    return "falling"


def oscillator(closes: pd.Series) -> pd.DataFrame:
    """Monthly frame: gap (log price vs 3-year average), level, direction, angle, amplitude, phase, fwd (return
    over the next HORIZON months, NaN when not yet known). Every value but ``fwd`` uses only past prices."""
    closes = closes.astype(float)
    gap = np.log(closes) - np.log(closes.rolling(AVERAGE_MONTHS, min_periods=AVERAGE_MONTHS).mean())
    centre = gap.rolling(SCALE_MONTHS, min_periods=SCALE_MIN).mean()
    spread = gap.rolling(SCALE_MONTHS, min_periods=SCALE_MIN).std()
    level = (gap - centre) / spread.replace(0, np.nan)
    move = gap.diff(DIRECTION_MONTHS)
    move_spread = move.rolling(SCALE_MONTHS, min_periods=SCALE_MIN).std()
    direction = move / move_spread.replace(0, np.nan)
    angle = np.degrees(np.arctan2(level, direction))
    amplitude = np.hypot(level, direction)
    frame = pd.DataFrame({"close": closes, "gap": gap, "level": level, "direction": direction,
                          "angle": angle, "amplitude": amplitude})
    frame["phase"] = [phase_of(a, m) for a, m in zip(frame["angle"], frame["amplitude"])]
    frame["fwd"] = closes.shift(-HORIZON) / closes - 1.0
    return frame


def swing_lengths(level: pd.Series, threshold: float = ZIGZAG) -> list[int]:
    """Months between successive lows of the swing (zig-zag on the level, reversals of ``threshold``)."""
    values = level.dropna().to_numpy()
    if not len(values):
        return []
    lows: list[int] = []
    trend = 0                                               # +1 tracking a top, -1 tracking a bottom, 0 not yet known
    high = low = values[0]
    low_pos = 0
    for pos, value in enumerate(values):
        if trend >= 0:
            high = max(high, value)
            if high - value >= threshold:                   # turned down from a top
                trend, low, low_pos = -1, value, pos
                continue
        if trend <= 0:
            if value < low:
                low, low_pos = value, pos
            if value - low >= threshold:                    # turned up from a bottom: the low is confirmed
                if trend == -1:                             # (the start of the data is not a low)
                    lows.append(low_pos)
                trend, high = 1, value
    return [b - a for a, b in zip(lows, lows[1:])]


def runs(phases: pd.Series) -> list[tuple[int, int, str]]:
    """(start position, length, phase) for each unbroken run of the same phase."""
    out: list[tuple[int, int, str]] = []
    values = phases.to_numpy()
    start = 0
    for i in range(1, len(values) + 1):
        if i == len(values) or values[i] != values[start]:
            out.append((start, i - start, values[start]))
            start = i
    return out


def entries(frame: pd.DataFrame, spacing: int = HORIZON) -> pd.DataFrame:
    """The first month of every run of a phase (the moment a signal would have appeared), with its outcome.
    A re-entry into the same phase within ``spacing`` months of the last counted one is skipped, so the
    outcomes counted do not overlap (a stock flickering in and out of a phase is one event, not five)."""
    valid = frame[frame["phase"] != ""]
    if valid.empty:
        return valid.iloc[0:0]
    last_counted: dict[str, int] = {}
    starts = []
    for start, _, phase in runs(valid["phase"]):
        if phase in last_counted and start - last_counted[phase] < spacing:
            continue
        last_counted[phase] = start
        starts.append(valid.index[start])
    return valid.loc[starts]


def _confidence(amplitude: float, lengths: list[int]) -> str:
    level = 2 if amplitude >= 1.5 else 1 if amplitude >= 0.9 else 0
    regular = len(lengths) >= 2 and np.std(lengths) / max(np.mean(lengths), 1) <= 0.5
    if len(lengths) < 2 or not regular:
        level -= 1
    return ("low", "medium", "high")[max(level, 0)]


def analyze_cycle(closes: pd.Series, frame: Optional[pd.DataFrame] = None) -> CycleReport:
    """``frame``: the stock's ``oscillator`` when the caller already has it."""
    closes = closes.dropna() if closes is not None else pd.Series(dtype=float)
    if len(closes) < MIN_MONTHS:
        years = len(closes) / 12
        return CycleReport(reason=f"only {years:.0f} years of prices — about {MIN_MONTHS // 12} are needed to measure "
                                  "its swing")
    frame = frame if frame is not None else oscillator(closes)
    last = frame.iloc[-1]
    phase = last["phase"]
    if not phase:
        return CycleReport(reason="the price history is too uneven to measure a swing")
    lengths = swing_lengths(frame["level"])
    valid = frame[frame["phase"] != ""]
    current_run = runs(valid["phase"])[-1]
    signals = entries(frame.iloc[:-1])                     # exclude the run that is happening now
    signals = signals[signals["fwd"].notna()]
    if current_run[1] > 1:
        signals = signals[signals.index < valid.index[current_run[0]]]
    same = signals[signals["phase"] == phase]
    outcomes = same["fwd"]
    base = frame["fwd"].dropna()
    gains, losses = outcomes[outcomes > 0], outcomes[outcomes <= 0]
    reward_risk = None
    if len(outcomes) >= 3 and len(losses) and losses.mean() < 0:
        reward_risk = (len(gains) / len(outcomes) * (gains.mean() if len(gains) else 0.0)) / \
                      (len(losses) / len(outcomes) * -losses.mean())
    confidence = _confidence(float(last["amplitude"]), lengths)
    base_up = float((base > 0).mean()) if len(base) else None
    edge = judge_edge(outcomes, base) if phase != "unclear" else "unknown"

    gap_now = float(np.expm1(last["gap"]))
    typical = float(np.median(lengths)) if lengths else None
    if len(lengths) >= 2:
        swing = (f"Its swings have run about {typical / 12:.1f} years from low to low "
                 f"({min(lengths) / 12:.1f} to {max(lengths) / 12:.1f} years, {len(lengths)} seen).")
    elif lengths:
        swing = f"Only one full swing so far, about {typical / 12:.1f} years from low to low."
    else:
        swing = "It has not completed a full swing, so its usual length is unknown."
    where = f"The price is {fmt.pct(abs(gap_now), 0)} {'above' if gap_now >= 0 else 'below'} its 3-year average."
    headline = HEADLINES[phase]
    if phase == "falling":
        headline = "Falling from a high" if last["level"] >= 0 else "Falling, and below its usual level"
    if len(outcomes):
        edge_text = (f"The last {len(outcomes)} times it entered this phase, it was higher {HORIZON} months later "
                     f"{int((outcomes > 0).sum())} times (typical result {fmt.pct(outcomes.median(), 1, signed=True)}). "
                     f"After any month it was higher {fmt.pct(base_up, 0)} of the time "
                     f"(typical {fmt.pct(base.median(), 1, signed=True)}).")
    else:
        edge_text = "It has not been in this phase before with a known outcome."
    edge_text += {"better": " So far this has been a better-than-usual time to own it.",
                  "worse": " So far this has been a worse-than-usual time to own it.",
                  "same": " So far this phase has been no better or worse than any other time.",
                  "unknown": " Too few past examples to judge."}[edge]
    tail = frame.iloc[-SERIES_MONTHS:]
    series = [CyclePoint(date=ts.strftime("%Y-%m"), level=float(row.level) if np.isfinite(row.level) else None,
                         phase=row.phase or None) for ts, row in tail.iterrows()]
    return CycleReport(
        available=True, phase=phase, phase_label=PHASES[phase], confidence=confidence,
        confidence_label=CONFIDENCE_LABELS[confidence], level=float(last["level"]), direction=float(last["direction"]),
        vs_average=gap_now, typical_months=typical, shortest_months=min(lengths) if lengths else None,
        longest_months=max(lengths) if lengths else None, cycles_seen=len(lengths), months_in_phase=current_run[1],
        horizon_months=HORIZON, episodes=int(len(outcomes)), episodes_up=int((outcomes > 0).sum()),
        median_forward=float(outcomes.median()) if len(outcomes) else None,
        avg_gain=float(gains.mean()) if len(gains) else None, avg_loss=float(losses.mean()) if len(losses) else None,
        reward_risk=reward_risk, base_up_rate=base_up, base_median=float(base.median()) if len(base) else None,
        edge=edge, headline=headline, text=f"{where} {swing}", edge_text=edge_text, series=series)


def judge_edge(outcomes: pd.Series, base: pd.Series) -> str:
    """Is entering this phase a better or worse time than any other? Only said when the past examples are
    enough and the difference is unlikely to be luck (binomial test against the stock's own up-rate)."""
    if len(outcomes) < MIN_EVENTS or not len(base):
        return "unknown"
    ups, n = int((outcomes > 0).sum()), len(outcomes)
    base_up = float((base > 0).mean())
    if ups / n - base_up >= EDGE_GAP and outcomes.median() > base.median() and binomial_tail(ups, n, base_up) <= EDGE_P:
        return "better"
    if base_up - ups / n >= EDGE_GAP and outcomes.median() < base.median() and binomial_tail(n - ups, n, 1 - base_up) <= EDGE_P:
        return "worse"
    return "same"
