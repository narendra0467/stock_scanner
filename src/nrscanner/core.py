"""Shared numeric primitives. Every analysis module uses these instead of re-implementing them, so
"missing", "not meaningful" and "score" behave identically everywhere.

Conventions
-----------
* ``None`` means "not available / not meaningful". No function here ever returns NaN or inf.
* Scores are floats in [0, 100], higher is better.
* A *curve* is a sequence of ``(value, score)`` breakpoints with strictly increasing values. Scores are
  linearly interpolated between breakpoints and clamped to the first / last score outside them. A
  lower-is-better metric simply lists descending scores.
"""

from __future__ import annotations

import math
from typing import Any, Iterable, Optional, Sequence

from nrscanner.datatypes import finite

Curve = Sequence[tuple[float, float]]

__all__ = [
    "Curve", "finite", "clamp", "safe_div", "growth_rate", "cagr", "curve_score", "validate_curve",
    "weighted_score", "percentile_rank", "tick_size", "round_to_tick", "median", "mean", "stdev",
]


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def safe_div(numerator: Any, denominator: Any, *, positive_denominator: bool = True,
             eps: float = 1e-9) -> Optional[float]:
    """numerator / denominator, or None when either is missing or the ratio is not meaningful.

    With ``positive_denominator`` (the default) a zero **or negative** denominator yields None: a ratio
    over negative equity / negative EBITDA / negative earnings is not a number to score. Pass
    ``positive_denominator=False`` only where a negative denominator is economically valid.
    """
    num, den = finite(numerator), finite(denominator)
    if num is None or den is None:
        return None
    if positive_denominator:
        if den <= eps:
            return None
    elif abs(den) <= eps:
        return None
    return finite(num / den)


def growth_rate(new: Any, old: Any) -> Optional[float]:
    """(new - old) / old as a fraction. None when the base is missing, zero or negative — growth off a
    negative base is not meaningful (a loss shrinking is not "+50% growth")."""
    new_v, old_v = finite(new), finite(old)
    if new_v is None or old_v is None or old_v <= 0:
        return None
    return finite((new_v - old_v) / old_v)


def cagr(end: Any, start: Any, years: Any) -> Optional[float]:
    """Compound annual growth rate as a fraction. None unless start > 0, end > 0 and years > 0."""
    end_v, start_v, years_v = finite(end), finite(start), finite(years)
    if end_v is None or start_v is None or years_v is None:
        return None
    if start_v <= 0 or end_v <= 0 or years_v <= 0:
        return None
    return finite((end_v / start_v) ** (1.0 / years_v) - 1.0)


def validate_curve(curve: Curve) -> None:
    """Raise ValueError unless ``curve`` has >= 2 breakpoints, strictly increasing values and scores
    within [0, 100]. Call this in tests over every curve table."""
    if len(curve) < 2:
        raise ValueError("a curve needs at least two breakpoints")
    previous = -math.inf
    for value, score in curve:
        if not (math.isfinite(value) and math.isfinite(score)):
            raise ValueError(f"non-finite breakpoint {(value, score)}")
        if value <= previous:
            raise ValueError(f"breakpoint values must be strictly increasing: {list(curve)}")
        if not 0.0 <= score <= 100.0:
            raise ValueError(f"score out of range in {list(curve)}")
        previous = value


def curve_score(value: Any, curve: Curve) -> Optional[float]:
    """Piecewise-linear score of ``value`` on ``curve`` (clamped at both ends). None if value is None/NaN."""
    x = finite(value)
    if x is None:
        return None
    if x <= curve[0][0]:
        return float(curve[0][1])
    if x >= curve[-1][0]:
        return float(curve[-1][1])
    for (x0, s0), (x1, s1) in zip(curve, curve[1:]):
        if x0 <= x <= x1:
            if x1 == x0:
                return float(s1)
            return float(s0 + (s1 - s0) * (x - x0) / (x1 - x0))
    return float(curve[-1][1])  # pragma: no cover - unreachable for a valid curve


def weighted_score(items: Iterable[tuple[Optional[float], float]]) -> tuple[Optional[float], float]:
    """Weighted mean of ``(score, weight)`` pairs, renormalised over the pairs whose score is not None.

    Returns ``(score, coverage)`` where coverage = available weight / total weight in [0, 1].
    ``(None, 0.0)`` when nothing is available or the total weight is zero. Non-positive weights are ignored.
    """
    total = available = accumulated = 0.0
    for score, weight in items:
        w = finite(weight)
        if w is None or w <= 0:
            continue
        total += w
        s = finite(score)
        if s is None:
            continue
        available += w
        accumulated += clamp(s, 0.0, 100.0) * w
    if total <= 0 or available <= 0:
        return None, 0.0
    return accumulated / available, available / total


def percentile_rank(value: Any, population: Iterable[Any]) -> Optional[float]:
    """Fraction of ``population`` strictly below ``value`` plus half of the ties, in [0, 1]
    (mid-rank percentile). None when value is missing or fewer than 3 valid population values."""
    x = finite(value)
    values = [v for v in (finite(p) for p in population) if v is not None]
    if x is None or len(values) < 3:
        return None
    below = sum(1 for v in values if v < x)
    ties = sum(1 for v in values if v == x)
    return (below + 0.5 * ties) / len(values)


def _clean(values: Iterable[Any]) -> list[float]:
    return [v for v in (finite(x) for x in values) if v is not None]


def mean(values: Iterable[Any]) -> Optional[float]:
    data = _clean(values)
    return sum(data) / len(data) if data else None


def median(values: Iterable[Any]) -> Optional[float]:
    data = sorted(_clean(values))
    if not data:
        return None
    middle = len(data) // 2
    return data[middle] if len(data) % 2 else (data[middle - 1] + data[middle]) / 2.0


def stdev(values: Iterable[Any]) -> Optional[float]:
    """Sample standard deviation (n - 1). None with fewer than 2 values."""
    data = _clean(values)
    if len(data) < 2:
        return None
    centre = sum(data) / len(data)
    return math.sqrt(sum((v - centre) ** 2 for v in data) / (len(data) - 1))


def tick_size(price: float, market: str = "US") -> float:
    """Minimum price increment for an order at ``price``.

    US (Reg NMS Rule 612): $0.01 at or above $1.00, $0.0001 below.
    Canada (UMIR): $0.01 at or above $0.50, $0.005 below.
    """
    if market == "CA":
        return 0.01 if price >= 0.50 else 0.005
    return 0.01 if price >= 1.00 else 0.0001


def round_to_tick(price: Any, market: str = "US", direction: str = "nearest") -> Optional[float]:
    """Round a price to a valid tick. ``direction``: 'nearest' | 'down' | 'up'."""
    value = finite(price)
    if value is None or value <= 0:
        return None
    tick = tick_size(value, market)
    steps = value / tick
    if direction == "down":
        steps = math.floor(steps + 1e-9)
    elif direction == "up":
        steps = math.ceil(steps - 1e-9)
    else:
        steps = math.floor(steps + 0.5)
    decimals = 4 if tick < 0.005 else (3 if tick < 0.01 else 2)
    return round(max(steps, 1) * tick, decimals)
