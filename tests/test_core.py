from __future__ import annotations

import math

import pytest

from nrscanner.core import (
    cagr,
    curve_score,
    growth_rate,
    mean,
    median,
    percentile_rank,
    round_to_tick,
    safe_div,
    stdev,
    tick_size,
    validate_curve,
    weighted_score,
)

HIGHER_BETTER = [(0.0, 0.0), (0.10, 50.0), (0.30, 100.0)]
LOWER_BETTER = [(1.0, 100.0), (3.0, 50.0), (6.0, 0.0)]


def test_curve_interpolates_and_clamps():
    assert curve_score(-5, HIGHER_BETTER) == 0.0
    assert curve_score(0.05, HIGHER_BETTER) == pytest.approx(25.0)
    assert curve_score(0.10, HIGHER_BETTER) == 50.0
    assert curve_score(0.20, HIGHER_BETTER) == pytest.approx(75.0)
    assert curve_score(9, HIGHER_BETTER) == 100.0
    assert curve_score(0.5, LOWER_BETTER) == 100.0
    assert curve_score(2.0, LOWER_BETTER) == pytest.approx(75.0)
    assert curve_score(10, LOWER_BETTER) == 0.0


@pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), "x"])
def test_curve_missing_value_is_none(bad):
    assert curve_score(bad, HIGHER_BETTER) is None


def test_validate_curve():
    validate_curve(HIGHER_BETTER)
    validate_curve(LOWER_BETTER)
    for bad in ([(1.0, 50.0)], [(1.0, 10.0), (1.0, 20.0)], [(2.0, 10.0), (1.0, 20.0)],
                [(0.0, -1.0), (1.0, 50.0)], [(0.0, 0.0), (1.0, 101.0)], [(0.0, 0.0), (math.nan, 5.0)]):
        with pytest.raises(ValueError):
            validate_curve(bad)


def test_safe_div_refuses_meaningless_ratios():
    assert safe_div(10, 4) == 2.5
    assert safe_div(10, 0) is None
    assert safe_div(10, -4) is None                       # e.g. ROE on negative equity
    assert safe_div(10, -4, positive_denominator=False) == -2.5
    assert safe_div(0, 0, positive_denominator=False) is None
    assert safe_div(None, 4) is None and safe_div(4, None) is None
    assert safe_div(float("nan"), 4) is None


def test_growth_and_cagr_off_bad_bases():
    assert growth_rate(120, 100) == pytest.approx(0.20)
    assert growth_rate(80, 100) == pytest.approx(-0.20)
    assert growth_rate(-50, 100) == pytest.approx(-1.5)   # profit to loss is a real (terrible) change
    assert growth_rate(50, -100) is None                  # loss to profit: not a growth rate
    assert growth_rate(50, 0) is None and growth_rate(None, 1) is None
    assert cagr(200, 100, 3) == pytest.approx(2 ** (1 / 3) - 1)
    assert cagr(100, -5, 3) is None and cagr(-5, 100, 3) is None and cagr(100, 100, 0) is None


def test_weighted_score_renormalises_and_reports_coverage():
    score, coverage = weighted_score([(80.0, 3.0), (None, 1.0), (40.0, 1.0)])
    assert score == pytest.approx((80 * 3 + 40 * 1) / 4)
    assert coverage == pytest.approx(0.8)
    assert weighted_score([(None, 1.0), (None, 2.0)]) == (None, 0.0)
    assert weighted_score([]) == (None, 0.0)
    assert weighted_score([(50.0, 0.0), (70.0, -1.0)]) == (None, 0.0)
    clipped, _ = weighted_score([(150.0, 1.0), (-20.0, 1.0)])
    assert clipped == pytest.approx(50.0)


def test_percentile_rank():
    population = [10, 20, 30, 40, 50]
    assert percentile_rank(30, population) == pytest.approx(0.5)
    assert percentile_rank(5, population) == 0.0
    assert percentile_rank(60, population) == 1.0
    assert percentile_rank(30, [10, None, float("nan")]) is None
    assert percentile_rank(None, population) is None


def test_basic_stats_ignore_missing():
    assert mean([1, None, 3, float("nan")]) == 2.0
    assert median([5, 1, None, 3]) == 3.0 and median([1, 2, 3, 4]) == 2.5
    assert stdev([2, 4, 4, 4, 5, 5, 7, 9]) == pytest.approx(2.138089935)
    assert mean([]) is None and median([None]) is None and stdev([1]) is None


def test_tick_rounding():
    assert tick_size(25.0, "US") == 0.01 and tick_size(0.75, "US") == 0.0001
    assert tick_size(0.75, "CA") == 0.01 and tick_size(0.30, "CA") == 0.005
    assert round_to_tick(123.456, "US") == 123.46
    assert round_to_tick(123.456, "US", "down") == 123.45
    assert round_to_tick(123.451, "US", "up") == 123.46
    assert round_to_tick(123.45, "US", "up") == 123.45     # already on a tick: unchanged
    assert round_to_tick(0.3333, "CA") == 0.335
    assert round_to_tick(0.123456, "US") == 0.1235
    assert round_to_tick(None) is None and round_to_tick(-1) is None
