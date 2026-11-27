"""Regression tests for the fund-manager review of 2026-11-22 (triggered by a ServiceNow scan).

1. Capital-light businesses are valued on the cash they produce after stock-based pay and acquisitions,
   not on accounting profit with acquisition goodwill counted as capital that growth must keep buying.
2. When the price implies far less growth than the forecasts, the report says the market may know something.
3. A company whose free cash flow services its debt is not flagged as being in debt distress.
4. Reasons shown for a competitor quote phrases that really appear in both descriptions.
"""

from __future__ import annotations

import pytest

from nrscanner.fundamentals import build_facts
from nrscanner.fundamentals.scoring import _flags
from nrscanner.models import ReverseDcf
from nrscanner.peers.textsim import similarity, surface
from nrscanner.valuation import evaluate, models
from nrscanner.valuation import engine as valuation_engine
from tests.conftest import load_fixture
from tests.test_analysis_fixtures import industry_for


def _software_profile(market, **overrides):
    """MSFT's recorded data reshaped into a subscription-software profile: thin accounting margin,
    strong cash generation, heavy stock-based pay, little capital spending."""
    company = load_fixture("MSFT")
    facts = build_facts(company, market)
    values = {"revenue_ttm": 100e9, "capex_ttm": 4e9, "fcf_ttm": 30e9, "sbc_ttm": 14e9, "operating_margin": 0.10,
              "interest_expense_ttm": 0.0, "interest_income_ttm": 0.0}
    values.update(overrides)
    for fid, value in values.items():
        facts.set(fid, fid, value, "pct" if fid == "operating_margin" else "money")
    facts.annual.pop("fcf", None)               # use the twelve-month figures only
    facts.annual.pop("acquisitions", None)
    return company, facts


def _input(result, fid):
    return next(i.value for i in result.inputs if i.id == fid)


def test_capital_light_business_is_valued_on_cash_after_stock_pay(market):
    company, facts = _software_profile(market)
    result, reverse = models.dcf(company, facts)
    assert result.applicable and "free cash flow" in result.name
    assert _input(result, "cash_margin") == pytest.approx(0.16, abs=0.002)        # (30 - 14) / 100
    assert any("Cross-check" in note for note in result.notes)
    assert reverse is not None and "today's cash margin" in reverse.interpretation
    accounting = models.enterprise_dcf(100e9, 0.10, 0.10, facts.get("tax_rate"), models.growth_path(0.1, 0.03),
                                       facts.get("wacc"), facts.get("wacc"), 0.03)[0]
    cash = models.cash_dcf(100e9, 0.16, models.growth_path(0.1, 0.03), facts.get("wacc"), 0.03)[0]
    assert cash > 1.5 * accounting, "cash after stock pay well above accounting profit must be worth more"


def test_acquisition_spending_is_reinvestment_not_owners_cash(market):
    company, facts = _software_profile(market)
    organic, _ = models.dcf(company, facts)
    facts.annual["acquisitions"] = facts.history("revenue") * 0.05           # 5% of sales spent buying companies
    acquirer, _ = models.dcf(company, facts)
    assert _input(acquirer, "cash_margin") == pytest.approx(_input(organic, "cash_margin") - 0.05, abs=0.002)
    assert acquirer.fair_value < organic.fair_value


def test_one_off_cash_shortfall_keeps_the_accounting_form(market):
    """Cash below after-tax operating profit is usually a one-off (a tax deposit, a legal payment)."""
    company, facts = _software_profile(market, fcf_ttm=12e9, sbc_ttm=1e9, operating_margin=0.30)
    result, reverse = models.dcf(company, facts)
    assert result.applicable and "value-driver" in result.name
    assert "cash margin" not in reverse.interpretation


def test_capital_heavy_business_keeps_the_accounting_form(market):
    company, facts = _software_profile(market, capex_ttm=25e9)
    assert "value-driver" in models.dcf(company, facts)[0].name


def test_market_doubting_the_forecasts_is_flagged(market, industries, monkeypatch):
    company = load_fixture("MSFT")
    facts = build_facts(company, market)
    doubt = ReverseDcf(implied_growth=-0.04, years=5, reference_growth=0.08, assessment="undemanding",
                       interpretation="Today's price needs revenue to compound about -4.0% a year.")
    monkeypatch.setattr(models, "dcf", lambda c, f: (models._refuse("dcf", "DCF", "test"), doubt))
    report = evaluate(company, facts, market, industry=industry_for(company, industries))
    flag = next(f for f in report.flags if f.code == "market_doubts")
    assert flag.severity == "warning" and "shrink about 4.0%" in flag.message and "8.0%" in flag.message
    fine = ReverseDcf(implied_growth=0.07, years=5, reference_growth=0.08, assessment="reasonable", interpretation="ok")
    monkeypatch.setattr(models, "dcf", lambda c, f: (models._refuse("dcf", "DCF", "test"), fine))
    report = evaluate(company, facts, market, industry=industry_for(company, industries))
    assert not any(f.code == "market_doubts" for f in report.flags)
    assert valuation_engine.MARKET_DOUBT_GAP < 0


def _loss_maker(market, fcf):
    """An accounting loss (mostly stock-based pay) with a little net debt and almost no interest."""
    company = load_fixture("MSFT")
    facts = build_facts(company, market)
    facts.set("interest_coverage", "Interest coverage", -150.0, "x")
    facts.set("interest_expense_ttm", "Interest expense", 8e6, "money")
    facts.set("fcf_ttm", "Free cash flow", fcf, "money")
    facts.set("net_debt", "Net debt", 0.4e9, "money")
    facts.set("net_debt_to_ebitda", "Net debt / EBITDA", None, "x", reason="EBITDA is negative", score_override=0.0)
    facts.set("altman_z", "Altman Z", 6.0, "x")
    return company, facts


def test_cash_generative_loss_maker_is_not_in_debt_distress(market):
    company, facts = _loss_maker(market, fcf=1.2e9)
    flags = {f.code: f for f in _flags(company, facts, 1.0)}
    assert flags["interest_coverage"].severity == "info" and not flags["interest_coverage"].penalty
    assert flags["leverage"].severity == "warning" and flags["leverage"].cap is None

    company, facts = _loss_maker(market, fcf=-0.5e9)                # burning cash: the danger is real
    flags = {f.code: f for f in _flags(company, facts, 1.0)}
    assert flags["interest_coverage"].severity == "critical"
    assert flags["interest_coverage"].title == "Operating profit does not cover interest"
    assert flags["leverage"].severity == "critical"


def test_competitor_reasons_quote_real_phrases():
    docs = {
        "T": ("Provides autonomous AI agents for financial services, healthcare and the public sector.", "Target"),
        "P": ("Builds autonomous AI tools for financial services, healthcare and public sector customers.", "Peer"),
        "Q": ("Sells enterprise software to banks and hospitals.", "Other"),
    }
    terms = similarity("T", docs)["P"][1]
    assert "autonomous ai" in terms and "financial healthcare" not in terms
    assert all(t in docs["T"][0].lower() for t in terms)
    assert surface("financial healthcare", docs["T"][0]) is None
    assert surface("ai powered", "Its AI-powered platform") == "ai-powered"
