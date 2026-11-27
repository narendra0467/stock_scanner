from __future__ import annotations

import pandas as pd
import pytest

from nrscanner import fmt
from nrscanner.facts import Fact, Facts


@pytest.mark.parametrize("call,expected", [
    (lambda: fmt.pct(0.2345), "23.4%"),          # banker-free: 23.45 -> 23.4 or 23.5 is format-dependent below
    (lambda: fmt.pct(-0.051), "-5.1%"),
    (lambda: fmt.pct(0.12, signed=True), "+12.0%"),
    (lambda: fmt.pct(12.5), "1,250%"),
    (lambda: fmt.pct(-0.0001), "0.0%"),
    (lambda: fmt.multiple(23.456), "23.5x"),
    (lambda: fmt.multiple(1543.2), "1,543x"),
    (lambda: fmt.money(875.9e9, "USD"), "$875.9B"),
    (lambda: fmt.money(-1.25e9, "CAD"), "-C$1.2B"),
    (lambda: fmt.money(3.2e12, "TWD"), "NT$3.2T"),
    (lambda: fmt.money(4.5e6, "SEK"), "SEK 4.5M"),
    (lambda: fmt.money(950, "USD"), "$950"),
    (lambda: fmt.price(534.06, "USD"), "$534.06"),
    (lambda: fmt.price(0.335, "CAD"), "C$0.335"),
    (lambda: fmt.price(0.0421, "USD"), "$0.0421"),
    (lambda: fmt.compact(1234), "1.2K"),
    (lambda: fmt.count(1640087251), "1,640,087,251"),
    (lambda: fmt.days(1), "1 day"),
    (lambda: fmt.days(38.4), "38 days"),
    (lambda: fmt.score(71.6), "72"),
    (lambda: fmt.by_unit(0.5, "pct"), "50.0%"),
    (lambda: fmt.by_unit(2.0, "x"), "2.0x"),
    (lambda: fmt.by_unit(1e9, "money", "CAD"), "C$1.0B"),
    (lambda: fmt.by_unit("strong", "text"), "strong"),
])
def test_formatting(call, expected):
    out = call()
    if expected == "23.4%":                       # 23.45 is not exactly representable; either rounding is fine
        assert out in ("23.4%", "23.5%")
    elif expected == "-C$1.2B":
        assert out in ("-C$1.2B", "-C$1.3B")
    else:
        assert out == expected


@pytest.mark.parametrize("fn", [fmt.pct, fmt.multiple, fmt.compact, fmt.money, fmt.price, fmt.count,
                                fmt.days, fmt.score, fmt.ratio, fmt.number])
@pytest.mark.parametrize("bad", [None, float("nan"), float("inf")])
def test_missing_values_render_as_dash(fn, bad):
    assert fn(bad) == fmt.DASH


def test_facts_container():
    facts = Facts(symbol="SHOP.TO", currency="CAD", financial_currency="USD")
    facts.set("revenue_ttm", "Revenue", 11.56e9, "money", period="TTM", formula="Sum of last 4 quarters")
    facts.set("fcf_per_share", "FCF per share", 1.8, "per_share")
    facts.set("roe", "Return on equity", float("nan"), "pct", reason="negative equity")
    facts.set("mystery", "Mystery", None)

    assert facts.get("revenue_ttm") == 11.56e9 and facts.has("revenue_ttm")
    assert facts.fact("revenue_ttm").currency == "USD" and facts.fact("revenue_ttm").display == "$11.6B"
    assert facts.fact("fcf_per_share").currency == "CAD" and facts.fact("fcf_per_share").display == "C$1.80"
    assert facts.get("roe") is None and not facts.has("roe") and facts.fact("roe").reason == "negative equity"
    assert facts.fact("mystery").reason == "not available"
    assert facts.get("absent", 7.0) == 7.0 and not facts.has("absent") and "absent" not in facts
    assert facts.fact("absent").reason == "not computed for this company"
    assert len(facts) == 4 and {f.id for f in facts} == {"revenue_ttm", "fcf_per_share", "roe", "mystery"}


def test_fact_to_metric_carries_provenance():
    fact = Fact(id="op_margin", name="Operating margin", value=0.178, unit="pct", period="TTM",
                formula="Operating income / revenue")
    metric = fact.to_metric(score=64.0, weight=2.0, interpretation="Solid", peer_median=0.21)
    assert (metric.display, metric.score, metric.weight, metric.period) == ("17.8%", 64.0, 2.0, "TTM")
    assert metric.context == {"peer_median": 0.21} and metric.reason is None
    missing = Fact(id="roe", name="ROE", reason="negative equity").to_metric()
    assert missing.value is None and missing.display == fmt.DASH and missing.reason == "negative equity"


def test_facts_history_drops_nan_and_handles_absent():
    facts = Facts(symbol="X", currency="USD", financial_currency="USD")
    index = pd.to_datetime(["2022-12-31", "2023-12-31", "2024-12-31"])
    facts.annual["revenue"] = pd.Series([float("nan"), 10.0, 12.0], index=index)
    facts.annual["empty"] = pd.Series([float("nan")] * 3, index=index)
    assert facts.history("revenue").tolist() == [10.0, 12.0]
    assert facts.history("empty") is None and facts.history("nope") is None and facts.history("revenue", "quarterly") is None
