"""Intrinsic-value models. Each returns a ``ValuationModelResult`` with every assumption shown, or
``applicable=False`` with the reason it refused to run. Per-share values are in the trading currency.

    dcf               10-year DCF in one of two forms:
                        cash          capital-light businesses (software, services, brands): revenue path x
                                      today's free cash flow after stock-based pay, as a share of revenue
                        value-driver  everyone else: revenue path -> NOPAT -> reinvestment = growth / return on
                                      new capital
    reverse_dcf       the growth today's price already assumes (same form as the DCF)
    residual_income   justified price-to-book for banks and insurers
    relative_pe       forward EPS x the industry's median forward P/E
    graham            Graham's growth formula (a deliberately simple cross-check)
    epv               earnings power value: today's profit capitalised with no growth (a floor)
    ddm               Gordon dividend discount model for meaningful, sustainable dividends
    ffo_multiple      REITs: FFO per share x a growth- and leverage-adjusted multiple
"""

from __future__ import annotations

from typing import Optional, Sequence

from nrscanner import fmt
from nrscanner.core import clamp, mean, median, safe_div
from nrscanner.datatypes import CompanyData
from nrscanner.facts import Facts
from nrscanner.models import Metric, ReverseDcf, ValuationModelResult

# ---- DCF defaults
DCF_YEARS = 10
TERMINAL_GROWTH = 0.025                     # fallback; normally terminal_growth(risk-free) below
TERMINAL_GROWTH_MIN, TERMINAL_GROWTH_MAX = 0.020, 0.030
TERMINAL_BELOW_RISK_FREE = 0.015            # perpetual growth sits 1.5 points under the 10-year yield
GROWTH_MIN, GROWTH_MAX = -0.05, 0.35        # first-year revenue growth is clipped to this band
GROWTH_DECAY = 0.82                         # each later year closes 18% of the gap to terminal growth
SECOND_YEAR_DECAY = 0.90
MARGIN_MAX = 0.60
MARGIN_CONVERGE_YEARS = 3
RONIC_PREMIUM_MIN, RONIC_PREMIUM_MAX = 0.02, 0.10   # terminal return on new capital = WACC + this
RONIC_MOAT_RETENTION = 0.50                 # share of today's excess return (ROIC - WACC) kept in perpetuity
RONIC_MAX = 0.40
REINVESTMENT_MAX = 0.80
SCENARIOS = {                               # growth multiplier, margin multiplier, WACC shift
    "bear": (0.60, 0.85, +0.010),
    "base": (1.00, 1.00, 0.0),
    "bull": (1.30, 1.10, -0.005),
}
MIN_DISCOUNT_SPREAD = 0.025                 # discount rate must exceed perpetual growth by at least this
# Cash form of the DCF. For a business that needs little physical capital, accounting profit badly understates
# the cash it produces (amortisation of acquired intangibles, subscriptions paid up front), and a return on
# capital that includes acquisition goodwill overstates what organic growth costs. Free cash flow already
# contains the real reinvestment, so it is the better anchor. Stock-based pay is subtracted: it is a real cost
# to owners even though no cash leaves the company.
CAPITAL_LIGHT_CAPEX_PCT = 0.10              # capital expenditure at or below this share of revenue
CASH_MARGIN_FISCAL_YEARS = 2                # fiscal years used next to the last twelve months (median of all)


def _input(mid: str, name: str, value: Optional[float], unit: str, formula: Optional[str] = None,
           currency: Optional[str] = None) -> Metric:
    return Metric(id=mid, name=name, value=value, display=fmt.by_unit(value, unit, currency), unit=unit, formula=formula)


def _refuse(mid: str, name: str, reason: str) -> ValuationModelResult:
    return ValuationModelResult(id=mid, name=name, applicable=False, reason=reason)


def _upside(value: Optional[float], price: Optional[float]) -> Optional[float]:
    return value / price - 1.0 if value is not None and price else None


# ================================================================================================ DCF
def near_term_growth(facts: Facts) -> tuple[Optional[float], str]:
    """First-year revenue growth for the DCF and where it came from."""
    for key, label in (("revenue_growth_est_1y", "analyst consensus, next fiscal year"),
                       ("revenue_growth_est_0y", "analyst consensus, current fiscal year"),
                       ("revenue_cagr", "multi-year historical growth"),
                       ("revenue_growth_fy", "last fiscal year's growth")):
        value = facts.get(key)
        if value is not None:
            return clamp(value, GROWTH_MIN, GROWTH_MAX), label
    return None, "no growth information"


def terminal_growth(risk_free: Optional[float]) -> float:
    """Perpetual growth: 1.5 points below the 10-year government yield, kept inside 2% - 3%."""
    if risk_free is None:
        return TERMINAL_GROWTH
    return clamp(risk_free - TERMINAL_BELOW_RISK_FREE, TERMINAL_GROWTH_MIN, TERMINAL_GROWTH_MAX)


def terminal_ronic(wacc: float, roic: Optional[float]) -> float:
    """Return on new capital in perpetuity: WACC plus half of today's excess return (2 - 10 points).
    A business earning far above its cost of capital keeps part of that edge; nobody keeps all of it."""
    excess = (roic - wacc) if roic is not None else 0.0
    return wacc + clamp(RONIC_MOAT_RETENTION * excess, RONIC_PREMIUM_MIN, RONIC_PREMIUM_MAX)


def growth_path(first_year: float, terminal: float = TERMINAL_GROWTH, years: int = DCF_YEARS) -> list[float]:
    """Year-by-year revenue growth: the first year as given, then decaying geometrically to ``terminal``."""
    path = [first_year, terminal + (first_year - terminal) * SECOND_YEAR_DECAY]
    for _ in range(years - 2):
        path.append(terminal + (path[-1] - terminal) * GROWTH_DECAY)
    return path[:years]


def enterprise_dcf(revenue: float, margin_start: float, margin_target: float, tax: float, growths: Sequence[float],
                   wacc: float, ronic_start: float, terminal: float = TERMINAL_GROWTH,
                   ronic_end: Optional[float] = None) -> tuple[float, float]:
    """(enterprise value, share of it that is terminal value). Mid-year discounting.

    Free cash flow each year = NOPAT x (1 - growth / return on new capital): growth has to be paid for,
    and the better the returns the less of the profit it consumes.
    """
    wacc = max(wacc, terminal + MIN_DISCOUNT_SPREAD)
    ronic_end = max(ronic_end if ronic_end is not None else wacc + RONIC_PREMIUM_MIN, wacc + 0.005)
    years = len(growths)
    value, sales = 0.0, revenue
    for t, growth in enumerate(growths, start=1):
        sales *= 1.0 + growth
        blend = min(t / MARGIN_CONVERGE_YEARS, 1.0)
        margin = margin_start + (margin_target - margin_start) * blend
        nopat = sales * margin * (1.0 - tax)
        ronic = ronic_start + (ronic_end - ronic_start) * (t / years)
        reinvestment = clamp(growth / ronic, 0.0, REINVESTMENT_MAX) if growth > 0 and ronic > 0 else 0.0
        value += nopat * (1.0 - reinvestment) / (1.0 + wacc) ** (t - 0.5)
    nopat_next = sales * (1.0 + terminal) * margin_target * (1.0 - tax)
    terminal_value = nopat_next * (1.0 - terminal / ronic_end) / (wacc - terminal)
    discounted_terminal = terminal_value / (1.0 + wacc) ** years
    total = value + discounted_terminal
    return total, (discounted_terminal / total if total > 0 else 0.0)


def _margin_inputs(facts: Facts) -> tuple[Optional[float], Optional[float], str]:
    """(starting operating margin, target margin, how the target was chosen)."""
    current = facts.get("operating_margin")
    if facts.template == "cyclical":
        normal = facts.get("operating_margin_avg")
        if normal is not None:
            return normal, normal, "multi-year average margin (through the commodity cycle)"
    if current is None:
        return None, None, ""
    eps_growth, revenue_growth = facts.get("eps_growth_est_1y"), facts.get("revenue_growth_est_1y")
    if eps_growth is not None and revenue_growth is not None and current > 0 and revenue_growth > -0.9:
        implied = current * clamp((1.0 + eps_growth) / (1.0 + revenue_growth), 0.8, 1.4)
        return current, min(implied, MARGIN_MAX), "margin implied by consensus EPS growing faster/slower than revenue"
    return current, min(current, MARGIN_MAX), "current margin held flat"


def _bridge(facts: Facts) -> Optional[float]:
    """Claims ahead of common shareholders, net of cash: debt + minority + preferred - cash."""
    if not (facts.has("total_debt") and facts.has("cash")):
        return None
    return facts.get("total_debt", 0.0) + facts.get("minority_interest", 0.0) \
        + facts.get("preferred_equity", 0.0) - facts.get("cash", 0.0)


def cash_dcf(revenue: float, cash_margin: float, growths: Sequence[float], wacc: float,
             terminal: float = TERMINAL_GROWTH) -> tuple[float, float]:
    """(enterprise value, share of it that is terminal value) when free cash flow is a steady share of revenue.

    The margin is held flat. Today's free cash flow already pays for today's (faster) growth, so keeping
    the same share of revenue while growth slows is the cautious choice: no margin expansion is assumed.
    """
    wacc = max(wacc, terminal + MIN_DISCOUNT_SPREAD)
    value, sales = 0.0, revenue
    for t, growth in enumerate(growths, start=1):
        sales *= 1.0 + growth
        value += sales * cash_margin / (1.0 + wacc) ** (t - 0.5)
    terminal_value = sales * (1.0 + terminal) * cash_margin / (wacc - terminal)
    discounted_terminal = terminal_value / (1.0 + wacc) ** len(growths)
    total = value + discounted_terminal
    return total, (discounted_terminal / total if total > 0 else 0.0)


def owner_cash_margin(facts: Facts) -> tuple[Optional[float], str]:
    """Free cash flow to the whole business after stock-based pay, as a share of revenue, and how it was found.

    (free cash flow - stock-based compensation + after-tax interest paid - after-tax interest earned) / revenue,
    the median of the last twelve months and the last two fiscal years, so that one unusual year of working
    capital does not set the value. Interest is taken out because debt and cash are counted separately.
    """
    get = facts.get
    revenue, fcf = get("revenue_ttm"), get("fcf_ttm")
    if not revenue or revenue <= 0 or fcf is None:
        return None, "free cash flow or revenue not reported"
    margins = [(fcf - (get("sbc_ttm") or 0.0)) / revenue]
    fcf_years, sbc_years, revenue_years = facts.history("fcf"), facts.history("sbc"), facts.history("revenue")
    if fcf_years is not None and revenue_years is not None:
        for when in list(fcf_years.index)[-CASH_MARGIN_FISCAL_YEARS:]:
            sales = revenue_years.get(when)
            if sales is not None and sales > 0:
                stock_pay = sbc_years.get(when, 0.0) if sbc_years is not None else 0.0
                margins.append((fcf_years[when] - (stock_pay if stock_pay == stock_pay else 0.0)) / sales)
    tax = get("tax_rate") or 0.25
    net_interest = max(get("interest_expense_ttm") or 0.0, 0.0) - max(get("interest_income_ttm") or 0.0, 0.0)
    margin = median(margins) + net_interest * (1.0 - tax) / revenue
    periods = "the last twelve months" if len(margins) == 1 else f"the last twelve months and {len(margins) - 1} fiscal year" \
        + ("s" if len(margins) > 2 else "")
    note = f"(free cash flow - stock-based pay ± after-tax interest) / revenue; median of {periods}"
    # Growth bought through acquisitions is paid for out of free cash flow. The revenue forecasts include it,
    # so the normal yearly acquisition spend (average share of revenue over the reported fiscal years) is
    # reinvestment, not cash for owners.
    bought = facts.history("acquisitions")
    if bought is not None and revenue_years is not None:
        shares_of_revenue = [bought[when] / revenue_years[when] for when in bought.index
                             if when in revenue_years.index and revenue_years[when] > 0]
        if shares_of_revenue:
            acquisitions = mean(shares_of_revenue)
            if acquisitions >= 0.005:
                margin -= acquisitions
                note += (f"; less acquisitions, {fmt.pct(acquisitions)} of revenue on average over "
                         f"{len(shares_of_revenue)} fiscal years")
    return min(margin, MARGIN_MAX), note


def _cash_form(facts: Facts) -> bool:
    """True when the cash form of the DCF suits this company: a general operating business whose capital
    expenditure is small relative to its sales."""
    revenue, capex = facts.get("revenue_ttm"), facts.get("capex_ttm")
    return (facts.template == "general" and revenue is not None and revenue > 0 and capex is not None
            and capex / revenue <= CAPITAL_LIGHT_CAPEX_PCT)


def dcf(company: CompanyData, facts: Facts) -> tuple[ValuationModelResult, Optional[ReverseDcf]]:
    mid = "dcf"
    name = "Discounted cash flow (10-year, value-driver)"
    if facts.template in ("bank", "insurer", "reit"):
        return _refuse(mid, name, f"free cash flow is not a meaningful measure for a {facts.template_label.lower()}"), None
    get = facts.get
    revenue, wacc, tax, shares, price = get("revenue_ttm"), get("wacc"), get("tax_rate"), get("shares_outstanding"), get("price")
    margin_start, margin_target, margin_note = _margin_inputs(facts)
    growth, growth_note = near_term_growth(facts)
    bridge = _bridge(facts)
    cash_margin, cash_note = owner_cash_margin(facts) if _cash_form(facts) else (None, "")
    # The cash form exists for businesses whose accounts understate their cash. When cash after stock pay and
    # acquisitions is BELOW after-tax operating profit, the usual cause is a one-off (a legal payment, a
    # working-capital swing), so the accounting form remains the better guide.
    nopat_margin = margin_start * (1.0 - tax) if margin_start is not None and tax is not None else None
    cash_mode = (cash_margin is not None and cash_margin > 0
                 and (nopat_margin is None or nopat_margin <= 0 or cash_margin > nopat_margin))
    if cash_mode:
        name = "Discounted cash flow (10-year, free cash flow)"
    if not revenue or revenue <= 0:
        return _refuse(mid, name, "no revenue to project"), None
    if not cash_mode and (margin_start is None or margin_target is None or margin_target <= 0):
        if cash_margin is not None:
            return _refuse(mid, name, "free cash flow after stock-based pay is not positive, and there is no operating "
                                      "profit to capitalise"), None
        return _refuse(mid, name, "no positive operating profit to capitalise (the company is not yet profitable)"), None
    if None in (wacc, tax, shares, bridge, growth) or not shares:
        return _refuse(mid, name, "missing cost of capital, share count, debt or growth inputs"), None
    if not company.same_currency and not company.fx_fin_to_trade:
        return _refuse(mid, name, "no exchange rate between the reporting and trading currencies"), None

    roic = get("roic_avg") if facts.template == "cyclical" and get("roic_avg") is not None else get("roic")
    ronic_start = clamp(roic if roic is not None else wacc + 0.04, wacc, RONIC_MAX)
    margin_start = max(margin_start or 0.0, 0.0)
    g_term = terminal_growth(get("risk_free"))
    ronic_final = terminal_ronic(wacc, roic)

    def enterprise(first: float, margin_mult: float, rate: float, ronic_end: float) -> tuple[float, float]:
        growths = growth_path(first, g_term)
        if cash_mode:
            return cash_dcf(revenue, min(cash_margin * margin_mult, MARGIN_MAX), growths, rate, g_term)
        return enterprise_dcf(revenue, margin_start, min(margin_target * margin_mult, 0.65), tax, growths, rate,
                              ronic_start, g_term, ronic_end)

    def per_share(growth_mult: float, margin_mult: float, wacc_shift: float) -> tuple[float, float]:
        first = clamp(growth * growth_mult if growth > 0 else growth, GROWTH_MIN, 0.45)
        rate = wacc + wacc_shift
        value, terminal_share = enterprise(first, margin_mult, rate, terminal_ronic(rate, roic))
        return (company.to_trade((value - bridge) / shares) or 0.0), terminal_share

    values = {label: per_share(*params) for label, params in SCENARIOS.items()}
    base, terminal_share = values["base"]
    low, high = values["bear"][0], values["bull"][0]
    if base <= 0:
        return _refuse(mid, name, "debt exceeds the value of projected cash flows (equity value is negative)"), None
    path = growth_path(growth, g_term)
    notes = [f"Growth starts at {fmt.pct(growth)} ({growth_note}) and fades towards {fmt.pct(g_term)} in perpetuity."]
    growth_inputs = [
        _input("revenue", "Starting revenue", revenue, "money", currency=facts.financial_currency),
        _input("growth_y1", "Revenue growth, year 1", path[0], "pct", growth_note),
        _input("growth_y5", "Revenue growth, year 5", path[4], "pct"),
        _input("growth_terminal", "Terminal growth", g_term, "pct",
               "10-year government yield - 1.5 points, kept within 2% - 3%"),
    ]
    tail_inputs = [
        _input("wacc", "Discount rate (WACC)", wacc, "pct"),
        _input("net_claims", "Debt + minorities + preferred - cash", bridge, "money", currency=facts.financial_currency),
        _input("shares", "Shares outstanding", shares, "count"),
    ]
    if cash_mode:
        sbc_share = safe_div(get("sbc_ttm"), revenue)
        inputs = growth_inputs + [
            _input("cash_margin", "Free cash flow after stock-based pay, share of revenue", cash_margin, "pct", cash_note),
            _input("sbc_share", "Stock-based pay, share of revenue (already deducted)", sbc_share, "pct"),
        ] + tail_inputs
        notes.append("Free cash flow after stock-based pay is held at today's share of revenue (no margin expansion "
                     "assumed). Used because the business needs little physical capital: its accounts understate the "
                     "cash it produces, while free cash flow already includes what it reinvests.")
        if margin_target is not None and margin_target > 0 and margin_start > 0:
            accounting, _ = enterprise_dcf(revenue, margin_start, margin_target, tax, path, wacc, ronic_start, g_term,
                                           ronic_final)
            accounting_ps = company.to_trade((accounting - bridge) / shares)
            if accounting_ps is not None:
                notes.append(f"Cross-check: valuing accounting profit instead of cash gives "
                             f"{fmt.price(max(accounting_ps, 0.0), facts.currency)} a share.")
    else:
        inputs = growth_inputs + [
            _input("margin_start", "Operating margin, start", margin_start, "pct"),
            _input("margin_target", "Operating margin, steady state", margin_target, "pct", margin_note),
            _input("tax_rate", "Tax rate", tax, "pct"),
            _input("ronic", "Return on new capital, start", ronic_start, "pct", "Current ROIC, bounded to WACC .. 40%"),
            _input("ronic_terminal", "Return on new capital, perpetuity", ronic_final, "pct",
                   "WACC + half of today's excess return (between 2 and 10 points)"),
        ] + tail_inputs
        notes.append(f"Operating margin: {margin_note}.")
    notes.append(f"Terminal value is {terminal_share * 100:.0f}% of enterprise value.")
    if terminal_share > 0.80:
        notes.append("Most of the value sits beyond year 10: treat the figure as highly sensitive to assumptions.")
    result = ValuationModelResult(
        id=mid, name=name, fair_value=base, low=max(low, 0.0), high=high, upside_pct=_upside(base, price),
        inputs=inputs, notes=notes)

    # ---- reverse DCF: first-year growth that makes the base case equal today's price, at today's margin
    reverse = None
    margin_words = "today's cash margin" if cash_mode else "today's margins"
    if price and price > 0:
        def value_at(first: float) -> float:
            value, _ = enterprise(first, 1.0, wacc, ronic_final)
            return company.to_trade((value - bridge) / shares) or 0.0

        lo, hi = -0.15, 0.80
        if value_at(lo) < price < value_at(hi):
            for _ in range(50):
                middle = (lo + hi) / 2.0
                if value_at(middle) < price:
                    lo = middle
                else:
                    hi = middle
            implied_path = growth_path((lo + hi) / 2.0, g_term)
            implied = _cagr_of(implied_path[:5])
            reference = _cagr_of(path[:5])
            gap = implied - reference
            assessment = ("undemanding" if gap <= -0.04 else "reasonable" if gap <= 0.04
                          else "demanding" if gap <= 0.10 else "extreme")
            reverse = ReverseDcf(
                implied_growth=implied, years=5, reference_growth=reference, assessment=assessment,
                interpretation=(f"Today's price needs revenue to compound about {fmt.pct(implied)} a year for five "
                                f"years at {margin_words}; the base case assumes {fmt.pct(reference)}. "
                                f"Expectations are {assessment}."))
        elif price >= value_at(hi):
            reverse = ReverseDcf(implied_growth=None, years=5, reference_growth=_cagr_of(path[:5]), assessment="extreme",
                                 interpretation=f"No plausible growth path justifies today's price at {margin_words}.")
        else:
            reverse = ReverseDcf(implied_growth=None, years=5, reference_growth=_cagr_of(path[:5]), assessment="undemanding",
                                 interpretation="The price is justified even if revenue shrinks: expectations are very low.")
    return result, reverse


def _cagr_of(growths: Sequence[float]) -> float:
    product = 1.0
    for g in growths:
        product *= 1.0 + g
    return product ** (1.0 / len(growths)) - 1.0


# ==================================================================================== residual income
def residual_income(facts: Facts) -> ValuationModelResult:
    mid, name = "residual_income", "Justified price-to-book (residual income)"
    if facts.template not in ("bank", "insurer"):
        return _refuse(mid, name, "used for banks and insurers only")
    get = facts.get
    book, cost_equity, price = get("book_value_per_share"), get("cost_of_equity"), get("price")
    returns = [v for v in (get("roe"), get("roe_avg")) if v is not None]
    if not book or book <= 0 or cost_equity is None or not returns:
        return _refuse(mid, name, "book value, return on equity or cost of equity is missing")
    roe = clamp(mean(returns), 0.02, 0.22)
    payout = clamp(get("payout_ratio", 0.40) or 0.40, 0.0, 0.90)
    growth = clamp((1.0 - payout) * roe, 0.02, 0.05)
    growth = min(growth, cost_equity - 0.03)

    def value(return_on_equity: float) -> float:
        return book * max(return_on_equity - growth, 0.0) / (cost_equity - growth)

    base = value(roe)
    return ValuationModelResult(
        id=mid, name=name, fair_value=base, low=value(roe - 0.02), high=value(roe + 0.015), upside_pct=_upside(base, price),
        inputs=[
            _input("bvps", "Book value per share", book, "per_share", currency=facts.currency),
            _input("roe", "Sustainable return on equity", roe, "pct", "Average of current and multi-year ROE, bounded 2% - 22%"),
            _input("coe", "Cost of equity", cost_equity, "pct"),
            _input("growth", "Sustainable growth", growth, "pct", "Retained share of earnings × ROE, bounded 2% - 5%"),
            _input("justified_pb", "Justified price / book", base / book, "x", "(ROE - g) / (cost of equity - g)"),
        ],
        notes=["A bank is worth more than book only if it earns more than its cost of equity on that book."])


def justified_pb(facts: Facts) -> Optional[float]:
    result = residual_income(facts)
    book = facts.get("book_value_per_share")
    return result.fair_value / book if result.applicable and result.fair_value and book else None


# ======================================================================================== relative P/E
def relative_pe(facts: Facts, industry_pes: Sequence[float], peer_pes: Sequence[float]) -> ValuationModelResult:
    mid, name = "relative_pe", "Industry-multiple value (forward P/E)"
    eps, price = facts.get("eps_est_1y_trade") or facts.get("eps_est_0y_trade"), facts.get("price")
    if eps is None or eps <= 0:
        return _refuse(mid, name, "no positive forward earnings estimate")
    values, source = (list(industry_pes), "industry") if len(industry_pes) >= 8 else (list(peer_pes), "analysed peers")
    if len(values) < 2:
        return _refuse(mid, name, "too few comparable companies with a forward P/E")
    ordered = sorted(values)
    mid_multiple = clamp(median(ordered), 6.0, 40.0)
    low_multiple = clamp(ordered[len(ordered) // 4], 5.0, 40.0)
    high_multiple = clamp(ordered[min(len(ordered) - 1, (3 * len(ordered)) // 4)], 6.0, 50.0)
    base = eps * mid_multiple
    return ValuationModelResult(
        id=mid, name=name, fair_value=base, low=eps * min(low_multiple, mid_multiple),
        high=eps * max(high_multiple, mid_multiple), upside_pct=_upside(base, price),
        inputs=[
            _input("eps_fwd", "Forward EPS (consensus)", eps, "per_share", currency=facts.currency),
            _input("multiple", f"Median forward P/E of the {source}", mid_multiple, "x", f"{len(values)} companies, bounded 6x - 40x"),
            _input("multiple_low", "25th percentile", low_multiple, "x"),
            _input("multiple_high", "75th percentile", high_multiple, "x"),
        ],
        notes=[f"What the shares would be worth at the {source}' median multiple. It says nothing about whether the "
               "whole industry is cheap or dear."])


# ============================================================================================== Graham
def graham(facts: Facts) -> ValuationModelResult:
    mid, name = "graham", "Graham growth formula"
    if facts.template in ("bank", "insurer", "reit"):
        return _refuse(mid, name, "not designed for financial companies or REITs")
    get = facts.get
    earnings = [v for v in (get("eps_ttm_trade"), get("eps_est_0y_trade")) if v is not None and v > 0]
    rf, price = get("risk_free"), get("price")
    if not earnings or rf is None:
        return _refuse(mid, name, "no positive earnings per share")
    eps = mean(earnings)
    growths = [v for v in (get("eps_growth_est_1y"), get("eps_cagr"), get("revenue_cagr")) if v is not None]
    growth = clamp(mean(growths) if growths else 0.0, 0.0, 0.15) * 100.0
    bond_yield = max(rf + 0.01, 0.03) * 100.0

    def value(g: float) -> float:
        return eps * (8.5 + 2.0 * g) * 4.4 / bond_yield

    base = value(growth)
    return ValuationModelResult(
        id=mid, name=name, fair_value=base, low=value(growth * 0.5), high=value(min(growth * 1.3, 20.0)),
        upside_pct=_upside(base, price),
        inputs=[
            _input("eps", "Normalised EPS", eps, "per_share", "Average of trailing and current-year EPS", facts.currency),
            _input("growth", "Expected growth (capped at 15%)", growth / 100.0, "pct"),
            _input("bond_yield", "High-grade bond yield", bond_yield / 100.0, "pct", "10-year government yield + 1 point"),
        ],
        notes=["V = EPS × (8.5 + 2g) × 4.4 / Y. A rule of thumb from the 1970s, kept as an independent cross-check."])


# ================================================================================================= EPV
def epv(company: CompanyData, facts: Facts) -> ValuationModelResult:
    mid, name = "epv", "Earnings power value (no growth)"
    if facts.template in ("bank", "insurer", "reit"):
        return _refuse(mid, name, "not meaningful for financial companies or REITs")
    get = facts.get
    revenue, wacc, tax, shares, price = get("revenue_ttm"), get("wacc"), get("tax_rate"), get("shares_outstanding"), get("price")
    margin = get("operating_margin_avg") if facts.template == "cyclical" else None
    margin = margin if margin is not None else get("operating_margin")
    bridge = _bridge(facts)
    if None in (revenue, wacc, tax, shares, bridge, margin) or not shares:
        return _refuse(mid, name, "missing revenue, margin, cost of capital or share count")
    if margin <= 0:
        return _refuse(mid, name, "no operating profit to capitalise")
    nopat = revenue * margin * (1.0 - tax)

    def value(rate: float) -> float:
        return company.to_trade((nopat / rate - bridge) / shares) or 0.0

    base = value(wacc)
    if base <= 0:
        return _refuse(mid, name, "debt exceeds the capitalised value of current earnings")
    return ValuationModelResult(
        id=mid, name=name, fair_value=base, low=max(value(wacc + 0.01), 0.0), high=value(max(wacc - 0.01, 0.04)),
        upside_pct=_upside(base, price),
        inputs=[
            _input("nopat", "Sustainable after-tax operating profit", nopat, "money", currency=facts.financial_currency),
            _input("wacc", "Discount rate (WACC)", wacc, "pct"),
            _input("net_claims", "Debt + minorities + preferred - cash", bridge, "money", currency=facts.financial_currency),
        ],
        notes=["What the business is worth if profits never grow again. The gap between this and the price is what "
               "you are paying for growth."])


# ================================================================================================= DDM
def ddm(facts: Facts) -> ValuationModelResult:
    mid, name = "ddm", "Dividend discount model"
    get = facts.get
    dps, cost_equity, price = get("dps_ttm"), get("cost_of_equity"), get("price")
    payout = get("ffo_payout") if facts.template == "reit" else get("payout_ratio")
    if not dps or dps <= 0:
        return _refuse(mid, name, "the company pays no dividend")
    if cost_equity is None:
        return _refuse(mid, name, "cost of equity unavailable")
    minimum_payout = 0.30 if facts.template in ("general", "cyclical") else 0.20
    if payout is None or payout < minimum_payout:
        return _refuse(mid, name, "the dividend is too small a share of earnings to anchor the valuation")
    if payout > 1.25:
        return _refuse(mid, name, "the dividend exceeds earnings: it cannot be assumed to continue growing")
    roe = get("roe")
    sustainable = (1.0 - min(payout, 1.0)) * roe if roe is not None and roe > 0 else None
    history = get("dividend_growth")
    candidates = [v for v in (history, sustainable) if v is not None]
    growth = clamp(min(candidates) if candidates else 0.02, 0.0, 0.05)
    growth = min(growth, cost_equity - MIN_DISCOUNT_SPREAD)

    def value(g: float) -> float:
        g = min(g, cost_equity - 0.02)
        return dps * (1.0 + g) / (cost_equity - g)

    base = value(growth)
    return ValuationModelResult(
        id=mid, name=name, fair_value=base, low=value(max(growth - 0.01, 0.0)), high=value(growth + 0.01),
        upside_pct=_upside(base, price),
        inputs=[
            _input("dps", "Dividends per share (12 months)", dps, "per_share", currency=facts.currency),
            _input("growth", "Dividend growth", growth, "pct",
                   "Lower of historical dividend growth and retention × ROE, bounded 0% - 5%"),
            _input("coe", "Cost of equity", cost_equity, "pct"),
            _input("payout", "Payout ratio", payout, "pct"),
        ],
        notes=["Value = next year's dividend / (cost of equity - growth). Very sensitive to the growth assumption."])


# ======================================================================================== FFO multiple
def ffo_multiple(facts: Facts) -> ValuationModelResult:
    mid, name = "ffo_multiple", "FFO multiple"
    if facts.template != "reit":
        return _refuse(mid, name, "used for REITs only")
    get = facts.get
    ffo, price = get("ffo_per_share"), get("price")
    if not ffo or ffo <= 0:
        return _refuse(mid, name, "funds from operations are not positive")
    growths = [v for v in (get("ffo_ps_growth"), get("revenue_cagr")) if v is not None]
    growth = clamp(mean(growths) if growths else 0.02, -0.05, 0.10)
    multiple = clamp(13.0 + 60.0 * growth, 10.0, 20.0)
    leverage = get("net_debt_to_ebitda")
    if leverage is not None and leverage > 7.0:
        multiple -= 1.0
    base = ffo * multiple
    return ValuationModelResult(
        id=mid, name=name, fair_value=base, low=ffo * (multiple - 2.0), high=ffo * (multiple + 2.0),
        upside_pct=_upside(base, price),
        inputs=[
            _input("ffo_ps", "FFO per share (approx.)", ffo, "per_share", "Net income + D&A - property gains, per share",
                   facts.currency),
            _input("growth", "Growth used", growth, "pct", "Average of FFO-per-share and revenue growth, bounded"),
            _input("multiple", "Target P/FFO", multiple, "x", "13x + 0.6x per point of growth, 10x - 20x; -1x if leverage > 7x"),
        ],
        notes=["FFO is approximated from the statements (Yahoo does not publish it); company-reported AFFO will differ."])
