"""Rules that came out of the trust audit (walk-forward backtest + valuation survey).

1. A pullback buy price far below the market is a level to watch, not an order: it must be a "wait".
2. A fair value the models cannot support must not be quoted as an estimate.
"""

from __future__ import annotations

import pytest

from nrscanner.fundamentals import build_facts, score_fundamentals
from nrscanner.models import ScanSettings
from nrscanner.report import build_plain_report
from nrscanner.technicals import analyze, evidence
from nrscanner.valuation import engine as valuation_engine
from nrscanner.valuation import evaluate
from nrscanner.verdict import assess_risk
from tests.conftest import EQUITY_SYMBOLS
from tests.test_analysis_fixtures import industry_for
from tests.test_report import offline  # noqa: F401  (fixture)


@pytest.fixture(scope="module")
def reports(all_companies, market, industries):
    out = {}
    for symbol, company in all_companies.items():
        facts = build_facts(company, market)
        valuation = evaluate(company, facts, market, industry=industry_for(company, industries))
        fundamental = score_fundamentals(company, facts, valuation)
        technical = analyze(company, market, settings=ScanSettings(), fundamental=fundamental, valuation=valuation,
                            risk=assess_risk(company, facts, market))
        out[symbol] = (company, valuation, fundamental, technical)
    return out


def atr_pct(technical) -> float:
    volatility = next(c for c in technical.components if c.id == "volatility")
    return next(m for m in volatility.metrics if m.id == "atr_pct").value / 100.0


@pytest.mark.parametrize("symbol", EQUITY_SYMBOLS)
def test_buy_orders_are_near_the_market_or_they_are_waits(reports, symbol):
    company, _valuation, _fundamental, technical = reports[symbol]
    plan = technical.plan
    if plan.has_entry and plan.action == "buy_limit_pullback":
        distance = (plan.last_price - plan.entry) / plan.last_price
        assert distance <= evidence.ACTIONABLE_MAX_ATR * atr_pct(technical) + 1e-6, (
            f"{symbol}: a buy price {distance:.1%} below the market is not an order anyone will get filled")
        assert plan.evidence, "an actionable plan must say how plans like it have performed"
    if not plan.has_entry:
        assert plan.entry is None and plan.stop is None and not plan.targets and not plan.evidence
        assert plan.triggers or plan.rationale


def test_far_pullback_is_reported_as_a_level_to_watch(reports):
    far = [(s, r[3].plan) for s, r in reports.items()
           if r[3].plan.action_label.startswith(("Wait for a pullback", "Two ways in"))]
    assert len(far) >= 5, "the recorded data contains many stocks whose support is far below the market"
    for symbol, plan in far:
        assert plan.action == "wait" and not plan.has_entry
        assert "pullback into" in plan.triggers[0] and "below today's price" in plan.triggers[0], symbol
        assert plan.management and "buy near" in plan.management[0] and "stop at" in plan.management[0]
        assert any("1 time in 10" in line for line in plan.rationale), "the reason must cite the measured fill rate"
        rise = plan.if_rises                       # the way in if the price rises instead (when a level with room exists)
        assert (rise is not None) == plan.action_label.startswith("Two ways in"), symbol
        if rise is not None:
            assert rise.trigger > plan.last_price and rise.stop < rise.entry < rise.tp1 and rise.entry >= rise.trigger, symbol
            assert rise.reward_risk >= 1.0 and "closes a day above" in rise.text and "one plan in four" in rise.why, symbol
    assert sum(1 for _, plan in far if plan.if_rises is not None) >= 3, "most far pullbacks also get a way in on strength"
    near = [r[3].plan for r in reports.values() if r[3].plan.has_entry]
    assert near, "at least one recorded stock has an actionable plan"
    assert reports["MSFT"][3].plan.has_entry, "MSFT's support is 1.7% below the market: that is a real order"


def test_downtrend_wait_does_not_pretend_to_forecast(reports):
    downtrends = [r[3].plan for r in reports.values() if r[3].regime in ("downtrend", "breakdown")]
    assert downtrends
    for plan in downtrends:
        assert not plan.has_entry and any("not a forecast" in line for line in plan.rationale)


@pytest.mark.parametrize("symbol,reliable", [("MSFT", True), ("TSM", True), ("RY.TO", True), ("CNQ.TO", True),
                                             ("ARM", False), ("AMD", False), ("SHOP.TO", False), ("COST", False)])
def test_fair_value_reliability(reports, symbol, reliable):
    company, valuation, fundamental, _technical = reports[symbol]
    fair = valuation.fair_value
    assert fair is not None and fair.reliable is reliable
    used = [m.fair_value for m in valuation.models if m.weight > 0]
    ratio, spread = fair.base / fair.price, max(used) / min(used)
    assert reliable == (valuation_engine.UNRELIABLE_LOW <= ratio <= valuation_engine.UNRELIABLE_HIGH
                        and spread <= valuation_engine.UNRELIABLE_MODEL_RANGE)
    intrinsic = next(lens for lens in valuation.lenses if lens.id == "intrinsic")
    flagged = any(f.code == "valuation_unreliable" for f in valuation.flags)
    if reliable:
        assert intrinsic.weight == pytest.approx(valuation_engine.LENS_WEIGHTS["intrinsic"]) and not flagged
    else:
        assert fair.confidence == "very low" and flagged and "do not fit" in fair.note
        assert intrinsic.weight == pytest.approx(valuation_engine.LENS_WEIGHTS["intrinsic"] * valuation_engine.UNRELIABLE_WEIGHT_FACTOR)
        assert "fair value of" not in " ".join(fundamental.bear_case + fundamental.bull_case)
        assert "blended fair value" not in valuation.summary


def test_plain_report_does_not_quote_an_unreliable_fair_value(offline):  # noqa: F811
    shaky = offline("AMD", ["NVDA"]).plain
    assert "cannot give a trustworthy estimate" in shaky.price_check
    assert "worth about" not in shaky.price_check
    price_row = next(r for r in shaky.report_card if r.question == "Is the price fair?")
    assert "do not fit this company" in price_row.explanation and "worth about" not in price_row.explanation
    solid = offline("MSFT", ["AAPL"]).plain
    assert "worth about" in solid.price_check and "cannot give" not in solid.price_check
    steps = {s.title for s in solid.plan_steps}
    assert "How often does this work?" in steps, "a buy plan must tell a beginner how often plans like it work"


def test_forced_plan_for_a_company_below_the_bar_says_so(offline):  # noqa: F811
    result = offline("AMD", ["NVDA"], force_technicals=True)
    assert not result.target.fundamental.passed_gate and result.target.technical is not None
    plain = result.plain
    assert "did not pass our quality check" in plain.plan_intro
    assert plain.plan_title.startswith("Below our quality bar") and plain.plan_tone != "positive"
    assert not plain.answer.startswith("Yes")
