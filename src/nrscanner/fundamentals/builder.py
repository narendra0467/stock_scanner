"""``build_facts``: compute the complete financial picture of one company as ``Facts``.

Every fact carries its period and formula; a fact that is not meaningful (negative denominator, missing
row, too little history) is stored as ``None`` with the reason. Nothing here scores anything — scoring
lives in ``scoring.py``; valuation, risk and the comparison read these facts too.

Fact ids are the contract between modules. Groups:
    base      revenue_ttm gross_profit_ttm ebit_ttm ebitda_ttm net_income_ttm eps_ttm ocf_ttm capex_ttm
              fcf_ttm sbc_ttm da_ttm interest_expense_ttm dividends_paid_ttm ffo_ttm nopat_ttm
              total_assets total_debt cash net_debt equity_common equity_total tangible_book
              minority_interest preferred_equity invested_capital goodwill_intangibles
              price market_cap market_cap_fin enterprise_value_fin shares_outstanding
              book_value_per_share tangible_book_per_share eps_ttm_trade fcf_per_share dps_ttm
              dividend_yield tax_rate
    capital   risk_free beta_raw beta_used equity_risk_premium cost_of_equity cost_of_debt wacc
              weight_equity weight_debt
    estimates eps_est_0y eps_est_1y revenue_est_0y revenue_est_1y eps_growth_est_0y eps_growth_est_1y
              revenue_growth_est_0y revenue_growth_est_1y eps_est_1y_trade eps_est_0y_trade analyst_count
    metrics   see templates.PLANS (roic, roe, margins, growth, leverage, quality, capital, outlook ...)
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Callable, Optional

import pandas as pd

from nrscanner.core import cagr, clamp, growth_rate, mean, safe_div, stdev
from nrscanner.datatypes import CompanyData, MarketContext, finite
from nrscanner.facts import Facts
from nrscanner.fundamentals import forensics
from nrscanner.fundamentals.statements import Statements
from nrscanner.fundamentals.templates import TEMPLATE_LABELS, classify

# ---- cost of capital defaults
EQUITY_RISK_PREMIUM = 0.045           # implied premium of developed markets (Damodaran-style), not the
                                      # higher long-run historical average
RISK_FREE_DEFAULT = 0.045
BETA_MIN, BETA_MAX = 0.3, 3.0              # raw beta is clamped before adjustment
BETA_ADJ_MIN, BETA_ADJ_MAX = 0.6, 1.5      # Blume-adjusted beta is clamped again (a 5-year regression
                                           # beta above this is noise, not a discount rate)
KD_SPREAD_MIN, KD_SPREAD_MAX, KD_SPREAD_DEFAULT = 0.010, 0.060, 0.020
WACC_MIN, WACC_MAX = 0.060, 0.120
SPLIT_GUARD = 0.40                         # annual share-count change beyond this = unadjusted split, not dilution
NO_DEBT_THRESHOLD = 0.01                   # debt below 1% of assets counts as "no debt"


class Ctx:
    """Everything the fact builders need."""

    def __init__(self, company: CompanyData, market: MarketContext, st: Statements, facts: Facts):
        self.c, self.m, self.st, self.f = company, market, st, facts
        self.p = st.p_income               # flow period for income items
        self.pc = st.p_cash                # flow period for cash-flow items
        self.label = st.period_label()
        self.label_cf = st.period_label(st.cf_basis, "C")
        mrq = st.mrq_date()
        self.label_bs = f"MRQ {str(mrq)[:10]}" if mrq is not None else "MRQ"
        self.fin = company.profile.financial_currency
        self.trade = company.profile.currency
        self.financial = facts.template in ("bank", "insurer")


def build_facts(company: CompanyData, market: MarketContext) -> Facts:
    st = Statements(company)
    template, overlays = classify(company, st)
    facts = Facts(symbol=company.symbol, currency=company.profile.currency,
                  financial_currency=company.profile.financial_currency, template=template,
                  template_label=TEMPLATE_LABELS[template], overlays=overlays, ttm_basis=st.basis_note)
    ctx = Ctx(company, market, st, facts)
    for step in (_base, _capital_cost, _estimates, _profitability, _growth, _health, _quality,
                 _capital_allocation, _outlook, _histories):
        step(ctx)
    forensics.add_composites(ctx)
    if not company.same_currency and company.fx_fin_to_trade:
        facts.notes.append(f"Statements are in {ctx.fin}; price-based figures are converted at "
                           f"1 {ctx.fin} = {company.fx_fin_to_trade:.4f} {ctx.trade}.")
    if st.basis != "TTM":
        facts.notes.append(f"Current-period figures use the {st.basis_note}.")
    return facts


# ================================================================================================ base
def _base(x: Ctx) -> None:
    c, st, f, p, pc = x.c, x.st, x.f, x.p, x.pc
    money = lambda fid, name, value, period, formula=None, reason=None: f.set(   # noqa: E731
        fid, name, value, "money", period=period, formula=formula, reason=reason, currency=x.fin)

    money("revenue_ttm", "Revenue", st.cur("revenue"), x.label)
    money("gross_profit_ttm", "Gross profit", None if x.financial else st.gross_profit(p), x.label,
          "Revenue - cost of revenue", "not meaningful for financial companies" if x.financial else None)
    money("ebit_ttm", "Operating income (EBIT)", None if x.financial else st.ebit(p), x.label,
          "Operating income before unusual items", "not meaningful for financial companies" if x.financial else None)
    money("ebitda_ttm", "EBITDA", None if x.financial else st.ebitda(p), x.label,
          "Operating income + depreciation & amortisation",
          "not meaningful for financial companies" if x.financial else None)
    money("pretax_income_ttm", "Pretax income", st.cur("pretax_income"), x.label)
    money("net_income_ttm", "Net income to common", st.net_income_common(p), x.label,
          "Net income - preferred dividends")
    money("ocf_ttm", "Operating cash flow", st.cur("ocf"), x.label_cf)
    money("capex_ttm", "Capital expenditure", st.capex(pc), x.label_cf)
    money("fcf_ttm", "Free cash flow", None if x.financial else st.fcf(pc), x.label_cf,
          "Operating cash flow - capital expenditure",
          "operating cash flow of a bank / insurer is not a measure of cash generation" if x.financial else None)
    money("sbc_ttm", "Stock-based compensation", st.cur("sbc"), x.label_cf)
    money("da_ttm", "Depreciation & amortisation", st.da(p), x.label)
    money("interest_expense_ttm", "Interest expense", st.interest_expense(p), x.label)
    money("interest_income_ttm", "Interest income", None if x.financial else st.cur("interest_income"), x.label,
          reason="interest is a bank's revenue, not a return on spare cash" if x.financial else None)
    money("dividends_paid_ttm", "Dividends paid", st.dividends_paid(pc), x.label_cf)
    money("common_dividends_ttm", "Common dividends paid", st.common_dividends(pc), x.label_cf)
    money("buybacks_ttm", "Share repurchases", st.buybacks(pc), x.label_cf)
    money("ffo_ttm", "Funds from operations (approx.)", st.ffo(p) if f.template == "reit" else None, x.label,
          "Net income to common + D&A - gains on property sales",
          None if f.template == "reit" else "REIT measure")

    for fid, name, fn in (
        ("total_assets", "Total assets", lambda: st.bal("total_assets")),
        ("total_debt", "Total debt (incl. leases)", st.total_debt),
        ("cash", "Cash & short-term investments", st.cash_sti),
        ("net_debt", "Net debt", st.net_debt),
        ("equity_common", "Common equity", st.equity_common),
        ("equity_total", "Total equity", st.equity_total),
        ("tangible_book", "Tangible common equity", st.tangible_book),
        ("minority_interest", "Minority interest", lambda: st.bal("minority_interest")),
        ("preferred_equity", "Preferred equity", lambda: st.bal("preferred_equity")),
        ("goodwill_intangibles", "Goodwill & intangibles", st.goodwill_intangibles),
        ("invested_capital", "Invested capital", st.invested_capital),
        ("working_capital", "Working capital", st.working_capital),
    ):
        money(fid, name, fn(), x.label_bs)

    tax, tax_kind = st.tax_rate(0.0 if f.template == "reit" else 0.10)
    f.set("tax_rate", "Tax rate", tax, "pct", period=x.label, formula=f"Tax / pretax income ({tax_kind})")
    ebit = f.get("ebit_ttm")
    money("nopat_ttm", "NOPAT", ebit * (1.0 - tax) if ebit is not None else None, x.label,
          "Operating income × (1 - tax rate)")

    # ---- market values
    price, shares, cap = c.price, c.shares_outstanding, c.market_cap
    if shares is None:
        shares = st.bal("shares_period_end")
    f.set("price", "Share price", price, "per_share", period="last close", currency=x.trade)
    f.set("shares_outstanding", "Shares outstanding", shares, "count", period="latest")
    f.set("market_cap", "Market capitalisation", cap, "money", period="latest", currency=x.trade)
    cap_fin = c.to_fin(cap)
    f.set("market_cap_fin", "Market cap (reporting currency)", cap_fin, "money", period="latest", currency=x.fin,
          reason=None if cap_fin is not None else "no exchange rate")
    ev = None
    if not x.financial and cap_fin is not None and f.has("total_debt") and f.has("cash"):
        ev = cap_fin + f.get("total_debt", 0.0) + f.get("minority_interest", 0.0) \
            + f.get("preferred_equity", 0.0) - f.get("cash", 0.0)
    money("enterprise_value_fin", "Enterprise value", ev, "latest",
          "Market cap + debt + minority interest + preferred - cash",
          "not meaningful for financial companies" if x.financial else None)

    def per_share(fid: str, name: str, amount_fin: Optional[float], period: str, formula: str) -> None:
        value = safe_div(c.to_trade(amount_fin), shares) if amount_fin is not None else None
        f.set(fid, name, value, "per_share", period=period, formula=formula, currency=x.trade)

    per_share("book_value_per_share", "Book value per share", f.get("equity_common"), x.label_bs,
              "Common equity / shares outstanding")
    per_share("tangible_book_per_share", "Tangible book value per share", f.get("tangible_book"), x.label_bs,
              "(Common equity - goodwill & intangibles) / shares outstanding")
    per_share("fcf_per_share", "Free cash flow per share", f.get("fcf_ttm"), x.label_cf, "FCF / shares outstanding")
    per_share("revenue_per_share", "Revenue per share", f.get("revenue_ttm"), x.label, "Revenue / shares outstanding")
    per_share("ffo_per_share", "FFO per share", f.get("ffo_ttm"), x.label, "FFO / shares outstanding")

    eps = st.eps(p)
    f.set("eps_ttm", "Diluted EPS (reporting currency)", eps, "per_share", period=x.label, currency=x.fin)
    # EPS per LISTED share in the trading currency. The statement figure is per ordinary share, which for an
    # ADR is a different unit (1 TSM ADR = 5 shares), so it is used only when it agrees with
    # net income / listed shares; otherwise the totals-based figure is the right one.
    eps_statement = c.to_trade(eps)
    eps_totals = safe_div(c.to_trade(f.get("net_income_ttm")), shares) if f.get("net_income_ttm") is not None else None
    if eps_statement is not None and eps_totals is not None and eps_totals != 0 \
            and 0.85 <= eps_statement / eps_totals <= 1.15:
        eps_trade, eps_formula = eps_statement, "Diluted EPS over the period"
    elif eps_totals is not None:
        eps_trade, eps_formula = eps_totals, "Net income to common / shares outstanding (per listed share)"
    else:
        eps_trade, eps_formula = eps_statement, "Diluted EPS over the period"
    f.set("eps_ttm_trade", "Earnings per share", eps_trade, "per_share", period=x.label, currency=x.trade,
          formula=eps_formula)

    # ---- dividends per share from the dividend history (trading currency)
    dps = None
    if len(c.dividends):
        cutoff = pd.Timestamp(c.as_of.date()) - pd.Timedelta(days=365)
        recent = c.dividends[c.dividends.index > cutoff]
        dps = float(recent.sum()) if len(recent) else 0.0
    elif f.get("dividends_paid_ttm") == 0.0:
        dps = 0.0
    f.set("dps_ttm", "Dividends per share", dps, "per_share", period="last 12 months", currency=x.trade,
          formula="Sum of dividends paid per share over the last 12 months")
    dividend_yield = safe_div(dps, price) if dps is not None else c.info_frac("trailingAnnualDividendYield")
    f.set("dividend_yield", "Dividend yield", dividend_yield, "pct", period="last 12 months",
          formula="Dividends per share (12 months) / price")
    f.set("pays_dividend", "Pays a dividend", 1.0 if (dps or 0.0) > 0 else 0.0, "count", period="last 12 months")


# ===================================================================================== cost of capital
def _capital_cost(x: Ctx) -> None:
    c, st, f = x.c, x.st, x.f
    market = "CA" if x.trade == "CAD" else "US"
    rf = x.m.risk_free(market)
    source = ("Government of Canada 10-year" if market == "CA" and x.m.risk_free_ca is not None
              else "US 10-year Treasury")
    if rf is None:
        rf, source = RISK_FREE_DEFAULT, "default (yield unavailable)"
    f.set("risk_free", "Risk-free rate", rf, "pct", period="latest", formula=source)
    f.set("equity_risk_premium", "Equity risk premium", EQUITY_RISK_PREMIUM, "pct", period="assumption")

    beta_raw = c.info_num("beta")
    if beta_raw is None:
        beta_used, note = 1.0, "no beta available: market beta of 1.0 assumed"
    else:
        beta_used = clamp(0.67 * clamp(beta_raw, BETA_MIN, BETA_MAX) + 0.33, BETA_ADJ_MIN, BETA_ADJ_MAX)
        note = "Blume-adjusted: 0.67 × raw beta + 0.33, bounded to 0.6 - 1.5"
    f.set("beta_raw", "Beta (5-year monthly)", beta_raw, "ratio", period="5y")
    f.set("beta_used", "Beta used", beta_used, "ratio", period="5y", formula=note)
    cost_equity = rf + beta_used * EQUITY_RISK_PREMIUM
    f.set("cost_of_equity", "Cost of equity", cost_equity, "pct", period="latest",
          formula="Risk-free rate + beta × equity risk premium (CAPM)")

    debt = f.get("total_debt", 0.0) or 0.0
    interest = f.get("interest_expense_ttm")
    average_debt = st.avg_bal(st.total_debt, x.p)
    if interest is not None and average_debt and average_debt > 0 and not x.financial:
        cost_debt = clamp(interest / average_debt, rf + KD_SPREAD_MIN, rf + KD_SPREAD_MAX)
        kd_note = "Interest expense / average debt, bounded to risk-free + 1% .. + 6%"
    else:
        cost_debt, kd_note = rf + KD_SPREAD_DEFAULT, "Risk-free rate + 2% (no usable interest expense)"
    f.set("cost_of_debt", "Pre-tax cost of debt", cost_debt, "pct", period=x.label, formula=kd_note)

    equity_value = f.get("market_cap_fin") or f.get("equity_common")
    tax = f.get("tax_rate", 0.25) or 0.25
    if x.financial:
        f.set("wacc", "WACC", None, "pct", reason="banks and insurers are valued on cost of equity, not WACC")
        f.set("weight_equity", "Equity weight", None, "pct", reason="not applicable")
        f.set("weight_debt", "Debt weight", None, "pct", reason="not applicable")
        return
    if not equity_value or equity_value <= 0:
        wacc, weight_equity = clamp(cost_equity, WACC_MIN, WACC_MAX), 1.0
    else:
        weight_equity = equity_value / (equity_value + debt)
        wacc = clamp(weight_equity * cost_equity + (1.0 - weight_equity) * cost_debt * (1.0 - tax),
                     WACC_MIN, WACC_MAX)
    f.set("weight_equity", "Equity weight", weight_equity, "pct", period="latest",
          formula="Market cap / (market cap + debt)")
    f.set("weight_debt", "Debt weight", 1.0 - weight_equity, "pct", period="latest")
    f.set("wacc", "WACC", wacc, "pct", period="latest",
          formula="E/(D+E) × cost of equity + D/(D+E) × cost of debt × (1 - tax), bounded to 6% - 12%")


# ============================================================================================ estimates
def _cell(frame: Optional[pd.DataFrame], row: str, column: str) -> Optional[float]:
    if frame is None or row not in frame.index or column not in frame.columns:
        return None
    return finite(frame.at[row, column])


def _estimates(x: Ctx) -> None:
    c, f = x.c, x.f
    ee, re_ = c.earnings_estimate, c.revenue_estimate
    f.set("analyst_count", "Analysts covering", c.info_num("numberOfAnalystOpinions") or _cell(ee, "0y", "numberOfAnalysts"),
          "count", period="latest")
    def quoted_in(frame: Optional[pd.DataFrame], row: str) -> Optional[str]:
        if frame is None or "currency" not in frame.columns or row not in frame.index:
            return None
        value = frame.at[row, "currency"]
        return str(value).upper() if isinstance(value, str) else None

    for horizon, label in (("0y", "current fiscal year"), ("+1y", "next fiscal year")):
        suffix = "0y" if horizon == "0y" else "1y"
        eps = _cell(ee, horizon, "avg")
        # Yahoo quotes EPS estimates per LISTED share, in the currency named in the frame: the trading
        # currency for ADRs (TSM: USD), the reporting currency for cross-listed Canadians (SHOP.TO: USD).
        eps_currency = quoted_in(ee, horizon) or x.fin
        if eps is None:
            eps_trade = None
        elif eps_currency == x.trade:
            eps_trade = eps
        elif eps_currency == x.fin:
            eps_trade = c.to_trade(eps)
        else:
            eps_trade = None
        f.set(f"eps_est_{suffix}", f"EPS estimate, {label}", eps, "per_share", period=label, currency=eps_currency,
              formula="Analyst consensus")
        f.set(f"eps_est_{suffix}_trade", f"EPS estimate, {label}", eps_trade, "per_share", period=label,
              currency=x.trade, formula="Analyst consensus",
              reason=None if eps_trade is not None else ("no analyst estimates" if eps is None
                                                         else f"estimate quoted in {eps_currency}"))
        f.set(f"eps_growth_est_{suffix}", f"EPS growth estimate, {label}", _cell(ee, horizon, "growth"), "pct",
              period=label, formula="Consensus EPS vs the year before")
        revenue_estimate = _cell(re_, horizon, "avg")
        revenue_currency = quoted_in(re_, horizon) or x.fin
        if revenue_estimate is not None and revenue_currency != x.fin:
            revenue_estimate = c.to_fin(revenue_estimate) if revenue_currency == x.trade else None
        f.set(f"revenue_est_{suffix}", f"Revenue estimate, {label}", revenue_estimate, "money", period=label,
              currency=x.fin, formula="Analyst consensus")
        f.set(f"revenue_growth_est_{suffix}", f"Revenue growth estimate, {label}", _cell(re_, horizon, "growth"),
              "pct", period=label, formula="Consensus revenue vs the year before")


# ======================================================================================== profitability
def _yearly(st: Statements, fn: Callable[[int], Optional[float]]) -> list[Optional[float]]:
    return [fn(k) for k in range(st.n_years("I"))]


def _op_margin(st: Statements, p: Any) -> Optional[float]:
    return safe_div(st.ebit(p), st.flow("revenue", p))


def _profitability(x: Ctx) -> None:
    st, f, p, pc = x.st, x.f, x.p, x.pc
    revenue = f.get("revenue_ttm")
    pct = lambda fid, name, value, period, formula, reason=None: f.set(   # noqa: E731
        fid, name, value, "pct", period=period, formula=formula, reason=reason)
    not_fin = "not meaningful for financial companies" if x.financial else None

    pct("gross_margin", "Gross margin", safe_div(f.get("gross_profit_ttm"), revenue), x.label,
        "Gross profit / revenue", not_fin)
    pct("operating_margin", "Operating margin", safe_div(f.get("ebit_ttm"), revenue), x.label,
        "Operating income / revenue", not_fin)
    pct("ebitda_margin", "EBITDA margin", safe_div(f.get("ebitda_ttm"), revenue), x.label, "EBITDA / revenue", not_fin)
    pct("net_margin", "Net margin", safe_div(f.get("net_income_ttm"), revenue), x.label, "Net income / revenue")
    pct("pretax_margin", "Pretax margin", safe_div(f.get("pretax_income_ttm"), revenue), x.label,
        "Pretax income / revenue")
    pct("fcf_margin", "Free-cash-flow margin", safe_div(f.get("fcf_ttm"), revenue), x.label_cf, "FCF / revenue", not_fin)
    pct("ffo_margin", "FFO margin", safe_div(f.get("ffo_ttm"), revenue), x.label, "FFO / revenue",
        None if f.template == "reit" else "REIT measure")

    # ---- returns on average balances
    net = f.get("net_income_ttm")
    avg_equity = st.avg_bal(st.equity_common, p)
    pct("roe", "Return on equity", safe_div(net, avg_equity), x.label, "Net income to common / average common equity",
        "negative or zero equity" if avg_equity is not None and avg_equity <= 0 else None)
    avg_assets = st.avg_bal(lambda w: st.bal("total_assets", w), p)
    pct("roa", "Return on assets", safe_div(net, avg_assets), x.label, "Net income / average total assets")
    avg_capital = st.avg_bal(st.invested_capital, p)
    roic = None if x.financial else safe_div(f.get("nopat_ttm"), avg_capital)
    pct("roic", "Return on invested capital", roic, x.label,
        "NOPAT / average invested capital (debt + equity - excess cash)",
        not_fin or ("invested capital is not meaningful (equity depleted)" if avg_capital is None else None))
    wacc = f.get("wacc")
    pct("roic_spread", "ROIC minus cost of capital", roic - wacc if roic is not None and wacc is not None else None,
        x.label, "ROIC - WACC: value created per dollar of capital", not_fin)

    # ---- multi-year (through-cycle) versions
    tax = f.get("tax_rate", 0.25) or 0.25
    years = st.n_years("I")
    roics = [] if x.financial else [
        safe_div(st.ebit(k) * (1.0 - tax) if st.ebit(k) is not None else None, st.avg_bal(st.invested_capital, k))
        for k in range(years)]
    roes = [safe_div(st.net_income_common(k), st.avg_bal(st.equity_common, k)) for k in range(years)]
    margins = [] if x.financial else [_op_margin(st, k) for k in range(years)]
    span = f"{years}-year average" if years else "multi-year average"
    pct("roic_avg", "ROIC, multi-year average", mean(roics) if len([v for v in roics if v is not None]) >= 2 else None,
        span, "Average of annual NOPAT / average invested capital", not_fin)
    pct("roe_avg", "ROE, multi-year average", mean(roes) if len([v for v in roes if v is not None]) >= 2 else None,
        span, "Average of annual ROE")
    pct("roe_stability", "ROE variability", stdev(roes), span, "Standard deviation of annual ROE (lower = steadier)")
    pct("operating_margin_avg", "Operating margin, multi-year average",
        mean(margins) if len([v for v in margins if v is not None]) >= 2 else None, span,
        "Average of annual operating margins", not_fin)
    pct("op_margin_stability", "Operating-margin variability", stdev(margins), span,
        "Standard deviation of annual operating margins (lower = steadier)", not_fin)
    current_margin = f.get("operating_margin")
    prior = [m for m in margins[(1 if x.p == 0 else 0):] if m is not None][:3]
    trend = current_margin - mean(prior) if current_margin is not None and prior and len(prior) >= 2 else None
    pct("op_margin_trend", "Operating-margin trend", trend, f"{x.label} vs prior {len(prior)}-year average",
        "Current operating margin - average of the prior fiscal years (percentage points)", not_fin)


# =============================================================================================== growth
def _growth(x: Ctx) -> None:
    c, st, f = x.c, x.st, x.f
    years = st.n_years("I")
    pct = lambda fid, name, value, period, formula, reason=None: f.set(   # noqa: E731
        fid, name, value, "pct", period=period, formula=formula, reason=reason)

    def year_label(k: int) -> str:
        date = st.fy_date("I", k)
        return f"FY{date.year}" if date is not None else f"FY-{k}"

    fy_pair = f"{year_label(0)} vs {year_label(1)}" if years >= 2 else "latest fiscal year"
    pct("revenue_growth_fy", "Revenue growth, last fiscal year", growth_rate(st.fy("revenue", 0), st.fy("revenue", 1)),
        fy_pair, "Revenue vs the prior fiscal year")
    latest, year_ago = st.q_yoy_pair("revenue")
    quarter_growth = growth_rate(latest, year_ago)
    q_formula = "Latest quarter revenue vs the same quarter a year earlier"
    if quarter_growth is None and c.info_frac("revenueGrowth") is not None:
        quarter_growth, q_formula = c.info_frac("revenueGrowth"), "Yahoo: latest quarter revenue growth year over year"
    pct("revenue_growth_q", "Revenue growth, latest quarter (YoY)", quarter_growth, "latest quarter vs year ago", q_formula)

    oldest = max(k for k in range(years) if st.fy("revenue", k) is not None) if any(
        st.fy("revenue", k) is not None for k in range(years)) else 0
    span = st.years_between(0, oldest) if oldest >= 1 else None
    span_label = f"{round(span)}-year CAGR" if span else "multi-year CAGR"
    pct("revenue_cagr", "Revenue growth, multi-year", cagr(st.fy("revenue", 0), st.fy("revenue", oldest), span),
        span_label, "Compound annual revenue growth across the available fiscal years",
        None if span else "fewer than two fiscal years")

    eps0, eps1 = st.eps(0), st.eps(1)
    pct("eps_growth_fy", "EPS growth, last fiscal year", growth_rate(eps0, eps1), fy_pair,
        "Diluted EPS vs the prior fiscal year",
        "prior-year EPS was zero or negative" if eps1 is not None and eps1 <= 0 else None)
    eps_old = st.eps(oldest) if oldest >= 1 else None
    pct("eps_cagr", "EPS growth, multi-year", cagr(eps0, eps_old, span), span_label,
        "Compound annual diluted-EPS growth across the available fiscal years",
        "EPS was zero or negative at one end of the period" if (eps0 is not None and eps_old is not None
                                                                 and (eps0 <= 0 or eps_old <= 0)) else None)
    q_eps, q_eps_ago = st.q_yoy_pair("eps_diluted")
    eps_q = growth_rate(q_eps, q_eps_ago)
    if eps_q is None:
        eps_q = c.info_frac("earningsQuarterlyGrowth")
    pct("eps_growth_q", "EPS growth, latest quarter (YoY)", eps_q, "latest quarter vs year ago",
        "Latest quarter diluted EPS vs the same quarter a year earlier")
    fcf_old = st.fcf(oldest) if oldest >= 1 else None
    pct("fcf_cagr", "FCF growth, multi-year", None if x.financial else cagr(st.fcf(0), fcf_old, span), span_label,
        "Compound annual free-cash-flow growth")

    revenues = [st.fy("revenue", k) for k in range(years)]
    changes = [growth_rate(a, b) for a, b in zip(revenues[:-1], revenues[1:])]
    changes = [g for g in changes if g is not None]
    pct("growth_consistency", "Revenue growth consistency",
        sum(1 for g in changes if g > 0) / len(changes) if len(changes) >= 2 else None,
        f"last {len(changes)} fiscal years", "Share of fiscal years in which revenue grew",
        None if len(changes) >= 2 else "fewer than three fiscal years")

    # ---- forward (analyst) growth: prefer next fiscal year, fall back to the current one
    for fid, name, keys in (
        ("revenue_growth_fwd", "Revenue growth expected", ("revenue_growth_est_1y", "revenue_growth_est_0y")),
        ("eps_growth_fwd", "EPS growth expected", ("eps_growth_est_1y", "eps_growth_est_0y")),
    ):
        value, period = None, "next fiscal year"
        for key, label in zip(keys, ("next fiscal year", "current fiscal year")):
            if f.has(key):
                value, period = f.get(key), label
                break
        pct(fid, name, value, f"consensus, {period}", "Analyst consensus growth vs the year before",
            None if value is not None else "no analyst estimates")

    # ---- sector-specific
    def bvps(k: int) -> Optional[float]:
        return safe_div(st.equity_common(k), st.bal("shares_period_end", k))
    bs_years = len(st.cols[("B", "A")])
    bv_span = None
    if bs_years >= 2:
        a, b = st.fy_date("B", 0), st.fy_date("B", bs_years - 1)
        bv_span = (a - b).days / 365.25 if a is not None and b is not None else None
    pct("bvps_cagr", "Book value per share growth", cagr(bvps(0), bvps(bs_years - 1), bv_span) if bs_years >= 2 else None,
        f"{round(bv_span)}-year CAGR" if bv_span else "multi-year CAGR",
        "Compound annual growth in common equity per share")

    def ffo_ps(k: int) -> Optional[float]:
        return safe_div(st.ffo(k), st.fy("shares_diluted", k))
    pct("ffo_ps_growth", "FFO per share growth", growth_rate(ffo_ps(0), ffo_ps(1)) if f.template == "reit" else None,
        fy_pair, "FFO per diluted share vs the prior fiscal year", None if f.template == "reit" else "REIT measure")


# =============================================================================================== health
def _health(x: Ctx) -> None:
    st, f = x.st, x.f
    debt, cash, net_debt = f.get("total_debt"), f.get("cash"), f.get("net_debt")
    ebitda, ebit = f.get("ebitda_ttm"), f.get("ebit_ttm")
    assets = f.get("total_assets")
    interest = f.get("interest_expense_ttm")
    no_debt = debt is not None and assets and debt <= NO_DEBT_THRESHOLD * assets
    not_fin = "not meaningful for financial companies" if x.financial else None

    # Net debt / EBITDA: defined behaviour for every sign combination.
    if x.financial:
        f.set("net_debt_to_ebitda", "Net debt / EBITDA", None, "x", reason=not_fin)
    elif net_debt is None or ebitda is None:
        f.set("net_debt_to_ebitda", "Net debt / EBITDA", None, "x", period=x.label_bs, reason="debt or EBITDA not reported")
    elif net_debt <= 0:
        f.set("net_debt_to_ebitda", "Net debt / EBITDA", min(net_debt / ebitda, 0.0) if ebitda > 0 else -1.0, "x",
              period=x.label_bs, formula="(Debt - cash) / EBITDA", note="net cash position", score_override=None)
    elif ebitda <= 0:
        f.set("net_debt_to_ebitda", "Net debt / EBITDA", None, "x", period=x.label_bs,
              reason="EBITDA is negative while the company carries net debt", score_override=0.0)
    else:
        f.set("net_debt_to_ebitda", "Net debt / EBITDA", net_debt / ebitda, "x", period=x.label_bs,
              formula="(Debt - cash) / EBITDA")

    def coverage(fid: str, name: str, numerator: Optional[float], formula: str) -> None:
        if x.financial:
            f.set(fid, name, None, "x", reason=not_fin)
        elif numerator is None:
            f.set(fid, name, None, "x", period=x.label, reason="operating profit not reported")
        elif no_debt or (interest is not None and interest <= 0):
            f.set(fid, name, None, "x", period=x.label, reason="no meaningful debt or interest expense",
                  score_override=100.0)
        elif interest is None:
            # Yahoo omits the interest line for some issuers. Net cash = coverage is not a concern; otherwise
            # estimate the bill from the debt balance at the assumed cost of debt, and say so.
            if net_debt is not None and net_debt <= 0:
                f.set(fid, name, None, "x", period=x.label,
                      reason="interest expense not reported; the company holds more cash than debt",
                      score_override=95.0)
            elif debt and f.get("cost_of_debt"):
                estimate = debt * f.get("cost_of_debt")
                f.set(fid, name, numerator / estimate, "x", period=x.label,
                      formula=formula + " — ESTIMATED: interest not reported, debt × assumed cost of debt "
                                        f"({f.get('cost_of_debt') * 100:.1f}%)", estimated=True)
            else:
                f.set(fid, name, None, "x", period=x.label, reason="interest expense not reported")
        else:
            f.set(fid, name, numerator / interest, "x", period=x.label, formula=formula)

    coverage("interest_coverage", "Interest coverage", ebit, "Operating income / interest expense")
    coverage("interest_coverage_ebitda", "EBITDA interest coverage", ebitda, "EBITDA / interest expense")

    current_assets, current_liabilities = st.bal("current_assets"), st.bal("current_liabilities")
    f.set("current_ratio", "Current ratio", None if x.financial else safe_div(current_assets, current_liabilities), "x",
          period=x.label_bs, formula="Current assets / current liabilities", reason=not_fin)
    equity_total = f.get("equity_total")
    f.set("debt_to_equity", "Debt / equity", safe_div(debt, equity_total), "x", period=x.label_bs,
          formula="Total debt / total equity",
          reason="negative or zero equity" if equity_total is not None and equity_total <= 0 else None)
    f.set("debt_to_assets", "Debt / assets", safe_div(debt, assets), "pct", period=x.label_bs,
          formula="Total debt / total assets")
    f.set("equity_to_assets", "Equity / assets", safe_div(f.get("equity_common"), assets), "pct", period=x.label_bs,
          formula="Common equity / total assets (balance-sheet cushion)")
    f.set("tangible_equity_to_assets", "Tangible equity / assets", safe_div(f.get("tangible_book"), assets), "pct",
          period=x.label_bs, formula="(Common equity - goodwill & intangibles) / total assets")

    fcf = f.get("fcf_ttm")
    if x.financial or fcf is None or cash is None:
        f.set("cash_runway_years", "Cash runway", None, "ratio", reason=not_fin or "cash flow not reported")
    elif fcf >= 0:
        f.set("cash_runway_years", "Cash runway", None, "ratio", period=x.label_cf,
              reason="free cash flow is positive (no cash burn)")
    else:
        f.set("cash_runway_years", "Cash runway (years)", cash / abs(fcf), "ratio", period=x.label_cf,
              formula="Cash & investments / annual free-cash-flow burn")

    current_debt = st.current_debt()
    if x.financial or cash is None or current_debt is None:
        f.set("short_debt_coverage", "Cash / debt due within a year", None, "x", reason=not_fin or "not reported")
    elif current_debt <= 0:
        f.set("short_debt_coverage", "Cash / debt due within a year", None, "x", period=x.label_bs,
              reason="no debt due within a year", score_override=100.0)
    else:
        f.set("short_debt_coverage", "Cash / debt due within a year", cash / current_debt, "x", period=x.label_bs,
              formula="Cash & investments / current debt (refinancing cushion)")


# ============================================================================================== quality
def _quality(x: Ctx) -> None:
    st, f = x.st, x.f
    net, ocf, fcf = f.get("net_income_ttm"), f.get("ocf_ttm"), f.get("fcf_ttm")
    same_period = st.cf_basis == st.basis
    not_fin = "not meaningful for financial companies" if x.financial else None
    net_cf = net if same_period else st.net_income_common(0)        # net income for the cash-flow period

    def conversion(fid: str, name: str, cash_flow: Optional[float], formula: str) -> None:
        if x.financial:
            f.set(fid, name, None, "x", reason=not_fin)
        elif net_cf is None or cash_flow is None:
            f.set(fid, name, None, "x", period=x.label_cf, reason="not reported")
        elif net_cf <= 0:
            f.set(fid, name, None, "x", period=x.label_cf, reason="net income is zero or negative",
                  score_override=55.0 if cash_flow > 0 else 10.0)
        else:
            f.set(fid, name, cash_flow / net_cf, "x", period=x.label_cf, formula=formula)

    conversion("cash_conversion", "Cash conversion", ocf, "Operating cash flow / net income")
    conversion("fcf_conversion", "FCF conversion", fcf, "Free cash flow / net income")
    ffo = f.get("ffo_ttm")
    f.set("cash_conversion_ffo", "Operating cash flow / FFO", safe_div(ocf, ffo), "x", period=x.label_cf,
          formula="Operating cash flow / funds from operations",
          reason=None if f.template == "reit" else "REIT measure")

    avg_assets = st.avg_bal(lambda w: st.bal("total_assets", w), x.pc)
    accruals = None if x.financial or net_cf is None or ocf is None else safe_div(net_cf - ocf, avg_assets,
                                                                               positive_denominator=True)
    f.set("accruals_ratio", "Accruals ratio", accruals, "pct", period=x.label_cf,
          formula="(Net income - operating cash flow) / average assets: high = earnings not backed by cash",
          reason=not_fin)
    f.set("sbc_pct_revenue", "Stock compensation / revenue", safe_div(f.get("sbc_ttm"), f.get("revenue_ttm")), "pct",
          period=x.label_cf, formula="Stock-based compensation / revenue")

    cf_years = len(st.cols[("C", "A")])
    fcfs = [] if x.financial else [st.fcf(k) for k in range(cf_years)]
    fcfs = [v for v in fcfs if v is not None]
    f.set("fcf_positive_share", "Years with positive FCF", sum(1 for v in fcfs if v > 0) / len(fcfs) if len(fcfs) >= 2 else None,
          "pct", period=f"last {len(fcfs)} fiscal years", formula="Share of fiscal years with positive free cash flow",
          reason=not_fin)
    nets = [v for v in (st.net_income_common(k) for k in range(st.n_years("I"))) if v is not None]
    f.set("earnings_positive_share", "Years with positive earnings",
          sum(1 for v in nets if v > 0) / len(nets) if len(nets) >= 2 else None, "pct",
          period=f"last {len(nets)} fiscal years", formula="Share of fiscal years with positive net income")
    dividends = f.get("dividends_paid_ttm")
    if dividends is None or dividends <= 0:
        f.set("ocf_dividend_coverage", "Operating cash flow / dividends", None, "x", reason="no dividend paid")
    else:
        f.set("ocf_dividend_coverage", "Operating cash flow / dividends", safe_div(ocf, dividends), "x",
              period=x.label_cf, formula="Operating cash flow / dividends paid")


# =================================================================================== capital allocation
def _capital_allocation(x: Ctx) -> None:
    c, st, f = x.c, x.st, x.f
    years = st.n_years("I")

    shares = [st.fy("shares_diluted", k) for k in range(years)]
    known = [(k, s) for k, s in enumerate(shares) if s]
    change = change_1y = None
    reason = "share count not reported"
    if len(known) >= 2:
        (k_new, s_new), (k_old, s_old) = known[0], known[-1]
        span = st.years_between(k_new, k_old)
        change = cagr(s_new, s_old, span)
        change_1y = growth_rate(known[0][1], known[1][1])
        if change is not None and abs(change) > SPLIT_GUARD:
            change, reason = None, "share count jumped (probably an unadjusted split)"
        if change_1y is not None and abs(change_1y) > SPLIT_GUARD:
            change_1y = None
    f.set("share_count_change", "Share count change (annualised)", change, "pct",
          period=f"last {len(known) - 1} fiscal years" if len(known) >= 2 else None,
          formula="Annualised change in diluted shares: negative = buybacks, positive = dilution",
          reason=None if change is not None else reason)
    f.set("share_count_change_1y", "Share count change, last year", change_1y, "pct", period="last fiscal year",
          formula="Change in diluted shares vs the prior fiscal year")

    dividend_yield = f.get("dividend_yield")
    buyback_yield = -change_1y if change_1y is not None else None
    f.set("buyback_yield", "Net buyback yield", buyback_yield, "pct", period="last fiscal year",
          formula="Reduction in share count over the last fiscal year (negative = dilution)")
    total_yield = (dividend_yield or 0.0) + buyback_yield if buyback_yield is not None else None
    f.set("shareholder_yield", "Shareholder yield", total_yield, "pct", period="last 12 months",
          formula="Dividend yield + net buyback yield")

    dividends = f.get("common_dividends_ttm")
    pays = (f.get("pays_dividend") or 0.0) > 0 and (dividends or 0.0) > 0
    net, fcf, ffo = f.get("net_income_ttm"), f.get("fcf_ttm"), f.get("ffo_ttm")
    none_paid = "no dividend paid"
    f.set("payout_ratio", "Payout ratio", safe_div(dividends, net) if pays else None, "pct", period=x.label_cf,
          formula="Common dividends / net income",
          reason=none_paid if not pays else ("net income is zero or negative" if (net or 0.0) <= 0 else None),
          **({"score_override": 5.0} if pays and (net or 0.0) <= 0 else {}))
    f.set("dividend_coverage", "FCF / dividends", safe_div(fcf, dividends, positive_denominator=True) if pays and not x.financial else None,
          "x", period=x.label_cf, formula="Free cash flow / common dividends",
          reason=none_paid if not pays else ("not meaningful for financial companies" if x.financial else None))
    f.set("ffo_payout", "Dividends / FFO", safe_div(dividends, ffo) if pays and f.template == "reit" else None, "pct",
          period=x.label_cf, formula="Common dividends / funds from operations",
          reason=None if f.template == "reit" else "REIT measure")

    # ---- dividend growth from the per-share history (trading currency)
    growth, growth_period = None, None
    if pays and len(c.dividends) >= 4:
        today = pd.Timestamp(c.as_of.date())

        def window(years_back: int) -> float:
            end = today - pd.Timedelta(days=365 * years_back)
            start = end - pd.Timedelta(days=365)
            return float(c.dividends[(c.dividends.index > start) & (c.dividends.index <= end)].sum())

        current = window(0)
        for back in (5, 3, 2):
            base = window(back)
            if base > 0 and current > 0 and c.dividends.index[0] <= today - pd.Timedelta(days=365 * back + 300):
                growth, growth_period = cagr(current, base, back), f"{back}-year CAGR"
                break
    f.set("dividend_growth", "Dividend growth", growth, "pct", period=growth_period,
          formula="Compound annual growth in dividends per share",
          reason=None if growth is not None else (none_paid if not pays else "dividend history too short"))

    f.set("goodwill_to_assets", "Goodwill & intangibles / assets",
          safe_div(f.get("goodwill_intangibles"), f.get("total_assets")), "pct", period=x.label_bs,
          formula="Goodwill and intangibles / total assets (acquisition dependence)")


# ============================================================================================== outlook
def _outlook(x: Ctx) -> None:
    c, f = x.c, x.f
    pct = lambda fid, name, value, period, formula, reason=None: f.set(   # noqa: E731
        fid, name, value, "pct", period=period, formula=formula, reason=reason)

    revisions = []
    for row in ("0y", "+1y"):
        now, before = _cell(c.eps_trend, row, "current"), _cell(c.eps_trend, row, "90daysAgo")
        if now is not None and before is not None and abs(before) > 1e-9:
            revisions.append(clamp((now - before) / abs(before), -1.0, 1.0))
    pct("eps_revision_90d", "EPS estimate revision, 90 days", mean(revisions), "last 90 days",
        "Change in consensus EPS (this and next fiscal year) over 90 days",
        None if revisions else "no estimate history")

    ups = downs = 0.0
    for row in ("0y", "+1y"):
        ups += _cell(c.eps_revisions, row, "upLast30days") or 0.0
        downs += _cell(c.eps_revisions, row, "downLast30days") or 0.0
    f.set("revision_breadth_30d", "Estimate revision breadth, 30 days", (ups - downs) / (ups + downs) if ups + downs > 0 else None,
          "ratio", period="last 30 days", formula="(Upward - downward EPS revisions) / total revisions",
          reason=None if ups + downs > 0 else "no revisions in the last 30 days",
          up=int(ups), down=int(downs))

    surprises: list[float] = []
    history = c.earnings_history
    if history is not None and {"epsActual", "epsEstimate"} <= set(history.columns):
        for _, row in history.iterrows():
            actual, estimate = finite(row["epsActual"]), finite(row["epsEstimate"])
            if actual is not None and estimate is not None and abs(estimate) > 1e-9:
                surprises.append(clamp((actual - estimate) / abs(estimate), -1.0, 1.0))
    pct("earnings_surprise_avg", "Average earnings surprise", mean(surprises), f"last {len(surprises)} quarters",
        "Average of (reported EPS - consensus) / |consensus|", None if surprises else "no earnings history")
    pct("earnings_beat_rate", "Earnings beat rate", sum(1 for s in surprises if s >= 0) / len(surprises) if surprises else None,
        f"last {len(surprises)} quarters", "Share of quarters in which EPS met or beat consensus",
        None if surprises else "no earnings history")

    analysts = f.get("analyst_count")
    rating = c.info_num("recommendationMean")
    enough = analysts is not None and analysts >= 3
    f.set("analyst_rating", "Analyst consensus rating", rating if enough else None, "ratio", period="latest",
          formula="Mean recommendation: 1 = strong buy, 3 = hold, 5 = sell",
          reason=None if (enough and rating is not None) else "fewer than 3 analysts", analysts=analysts)
    target = finite((c.price_targets or {}).get("mean")) or c.info_num("targetMeanPrice")
    price = c.price
    pct("analyst_upside", "Analyst target upside", (target / price - 1.0) if (enough and target and price) else None,
        "latest", "Mean analyst price target / price - 1", None if enough and target else "fewer than 3 analysts")
    f.set("analyst_target_mean", "Mean analyst price target", target if enough else None, "per_share", period="latest",
          currency=x.trade)

    insider = None
    table = c.insider_purchases
    if table is not None and len(table.columns) >= 2:
        labels = table.iloc[:, 0].astype(str)
        match = table[labels.str.contains("% Net Shares Purchased", case=False, na=False)]
        if len(match):
            insider = finite(match.iloc[0, 1])
    pct("insider_net_pct", "Insider net buying, 6 months", clamp(insider, -1.0, 1.0) if insider is not None else None,
        "last 6 months", "Net shares bought by insiders as a share of their holdings (negative = selling)",
        None if insider is not None else "no insider data")
    pct("short_interest", "Short interest (% of float)", c.info_frac("shortPercentOfFloat"), "latest",
        "Shares sold short / float", None if c.info_frac("shortPercentOfFloat") is not None else "not reported")
    days_since = None
    last = c.last_earnings_date
    if last is not None:
        days_since = (c.as_of.date() - last).days
    f.set("days_since_earnings", "Days since last earnings", days_since, "days", period="latest")
    upcoming = c.next_earnings_date
    f.set("days_to_earnings", "Days to next earnings", (upcoming - c.as_of.date()).days if upcoming else None, "days",
          period="latest", reason=None if upcoming else "date not announced")
    mrq = x.st.mrq_date()
    f.set("statement_age_days", "Age of latest balance sheet",
          (pd.Timestamp(c.as_of.date()) - mrq) / timedelta(days=1) if mrq is not None else None, "days", period="latest")


# ============================================================================================ histories
def _histories(x: Ctx) -> None:
    st, f = x.st, x.f
    f.annual["revenue"] = st.annual_series(lambda k: st.fy("revenue", k))
    f.annual["net_income"] = st.annual_series(lambda k: st.net_income_common(k))
    f.annual["eps"] = st.annual_series(lambda k: st.eps(k))
    f.annual["shares_diluted"] = st.annual_series(lambda k: st.fy("shares_diluted", k))
    f.annual["ocf"] = st.annual_series(lambda k: st.fy("ocf", k), "C")
    f.annual["dividends_paid"] = st.annual_series(lambda k: st.dividends_paid(k), "C")
    f.annual["equity"] = st.annual_series(lambda k: st.equity_common(k), "B")
    f.annual["tangible_book"] = st.annual_series(lambda k: st.tangible_book(k), "B")
    f.annual["total_debt"] = st.annual_series(lambda k: st.total_debt(k), "B")
    f.annual["cash"] = st.annual_series(lambda k: st.cash_sti(k), "B")
    f.annual["total_assets"] = st.annual_series(lambda k: st.bal("total_assets", k), "B")
    f.annual["shares_period_end"] = st.annual_series(lambda k: st.bal("shares_period_end", k), "B")
    if not x.financial:
        f.annual["gross_profit"] = st.annual_series(lambda k: st.gross_profit(k))
        f.annual["operating_income"] = st.annual_series(lambda k: st.ebit(k))
        f.annual["ebitda"] = st.annual_series(lambda k: st.ebitda(k))
        f.annual["fcf"] = st.annual_series(lambda k: st.fcf(k), "C")
        f.annual["sbc"] = st.annual_series(lambda k: st.fy("sbc", k), "C")
        f.annual["acquisitions"] = st.annual_series(
            lambda k: abs(v) if (v := st.fy("acquisitions_row", k)) is not None else None, "C")
    if f.template == "reit":
        f.annual["ffo"] = st.annual_series(lambda k: st.ffo(k))
    f.quarterly["revenue"] = st.quarterly_series("revenue")
    f.quarterly["net_income"] = st.quarterly_series("net_income")
    f.quarterly["eps"] = st.quarterly_series("eps_diluted")
    f.quarterly["ocf"] = st.quarterly_series("ocf")
    if not x.financial:
        f.quarterly["operating_income"] = st.quarterly_series("operating_income_row")
        f.quarterly["gross_profit"] = st.quarterly_series("gross_profit_row")
