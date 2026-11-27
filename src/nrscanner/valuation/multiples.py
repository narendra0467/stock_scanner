"""Valuation multiples: today's values, the company's own history, and the industry cross-section.

Everything is computed from totals in one currency (market cap converted into the reporting currency)
so a CAD-traded, USD-reporting company gets correct P/S, EV/EBITDA and FCF yield.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

import pandas as pd

from nrscanner.core import Curve, clamp, median, percentile_rank, safe_div
from nrscanner.datatypes import CompanyData, IndustrySnapshot, finite
from nrscanner.facts import Facts

PEG_GROWTH_MIN, PEG_GROWTH_MAX = 0.03, 0.50
MIN_HISTORY_POINTS = 3
MIN_INDUSTRY_POINTS = 8
# Sanity bounds: values outside are "not meaningful" (near-zero earnings produce 4-digit P/Es).
MAX_PE, MAX_EV_EBITDA, MAX_PB, MAX_PS = 300.0, 150.0, 100.0, 100.0


@dataclass(frozen=True)
class MultipleDef:
    id: str
    name: str
    formula: str
    lower_is_cheaper: bool = True
    unit: str = "x"


DEFS: dict[str, MultipleDef] = {d.id: d for d in [
    MultipleDef("pe_fwd", "Forward P/E", "Price / consensus EPS for the next fiscal year"),
    MultipleDef("pe_ttm", "Trailing P/E", "Price / diluted EPS over the last twelve months"),
    MultipleDef("peg", "PEG ratio", "Forward P/E / expected EPS growth (%)"),
    MultipleDef("ev_ebitda", "EV / EBITDA", "Enterprise value / EBITDA"),
    MultipleDef("ev_ebitda_avg", "EV / average EBITDA", "Enterprise value / multi-year average EBITDA (through-cycle)"),
    MultipleDef("ev_ebit", "EV / EBIT", "Enterprise value / operating income"),
    MultipleDef("ev_sales", "EV / Sales", "Enterprise value / revenue"),
    MultipleDef("ps", "Price / Sales", "Market cap / revenue"),
    MultipleDef("pb", "Price / Book", "Price / book value per share"),
    MultipleDef("ptbv", "Price / Tangible Book", "Price / tangible book value per share"),
    MultipleDef("p_ffo", "Price / FFO", "Price / funds from operations per share"),
    MultipleDef("fcf_yield", "Free-cash-flow yield", "Free cash flow / market cap", lower_is_cheaper=False, unit="pct"),
    MultipleDef("earnings_yield_spread", "Earnings yield minus risk-free", "EPS / price - 10-year government yield",
                lower_is_cheaper=False, unit="pct"),
    MultipleDef("dividend_yield", "Dividend yield", "Dividends per share (12 months) / price",
                lower_is_cheaper=False, unit="pct"),
    MultipleDef("dividend_yield_spread", "Dividend yield minus risk-free", "Dividend yield - 10-year government yield",
                lower_is_cheaper=False, unit="pct"),
]}

# ------------------------------------------------------------------------------- absolute-lens curves
ABS: dict[str, Curve] = {
    "pe_fwd":        [(8, 100), (12, 88), (16, 75), (20, 63), (25, 51), (32, 37), (45, 20), (70, 5)],
    "pe_ttm":        [(8, 100), (13, 87), (18, 74), (23, 62), (30, 48), (40, 32), (60, 14), (100, 0)],
    "peg":           [(0.5, 100), (1.0, 82), (1.5, 64), (2.0, 47), (3.0, 24), (4.5, 6)],
    "ev_ebitda":     [(5, 100), (8, 87), (11, 74), (14, 62), (18, 48), (24, 32), (35, 14), (50, 0)],
    "ev_ebit":       [(7, 100), (11, 86), (15, 72), (19, 60), (25, 45), (33, 28), (48, 10), (70, 0)],
    "fcf_yield":     [(0.0, 5), (0.01, 20), (0.02, 36), (0.035, 54), (0.05, 70), (0.07, 86), (0.10, 100)],
    "ps":            [(1, 92), (2, 78), (4, 60), (7, 40), (12, 20), (20, 5)],
    "ev_sales":      [(1, 92), (2, 78), (4, 60), (7, 40), (12, 20), (20, 5)],
    "earnings_yield_spread": [(-0.04, 5), (-0.02, 25), (0.0, 48), (0.02, 68), (0.04, 84), (0.07, 100)],
    # banks / insurers
    "pe_fwd_fin":    [(6, 100), (9, 86), (11, 73), (13, 61), (15, 49), (18, 33), (24, 10)],
    "pe_ttm_fin":    [(6, 100), (9, 88), (12, 73), (14, 61), (17, 46), (21, 28), (28, 8)],
    "pb_vs_justified": [(0.5, 100), (0.75, 86), (1.0, 66), (1.25, 47), (1.6, 27), (2.2, 6)],
    "dividend_yield_spread": [(-0.04, 8), (-0.02, 30), (-0.005, 52), (0.01, 72), (0.025, 88), (0.04, 100)],
    # REITs / utilities
    "p_ffo":         [(8, 100), (11, 86), (14, 71), (17, 56), (20, 41), (25, 22), (32, 5)],
    "pe_fwd_regulated": [(10, 100), (14, 82), (17, 66), (20, 51), (24, 33), (30, 12)],
    "ev_ebitda_regulated": [(7, 100), (9, 85), (11, 69), (13, 53), (15, 37), (18, 16), (22, 4)],
    # cyclicals: through-cycle
    "ev_ebitda_cyclical": [(3, 100), (5, 85), (7, 67), (9, 49), (12, 29), (16, 9)],
    "pe_ttm_cyclical": [(5, 100), (8, 86), (11, 70), (14, 55), (18, 38), (25, 16), (35, 4)],
}

# template -> [(multiple id, weight, curve name)] for the absolute lens
ABS_PLAN: dict[str, list[tuple[str, float, str]]] = {
    "general":  [("pe_fwd", 2.5, "pe_fwd"), ("pe_ttm", 1.0, "pe_ttm"), ("peg", 2.0, "peg"),
                 ("ev_ebitda", 2.0, "ev_ebitda"), ("fcf_yield", 2.0, "fcf_yield"),
                 ("earnings_yield_spread", 1.0, "earnings_yield_spread")],
    "cyclical": [("ev_ebitda_avg", 3.0, "ev_ebitda_cyclical"), ("ev_ebitda", 1.5, "ev_ebitda_cyclical"),
                 ("pe_ttm", 1.5, "pe_ttm_cyclical"), ("fcf_yield", 2.5, "fcf_yield"),
                 ("dividend_yield_spread", 1.0, "dividend_yield_spread")],
    "utility":  [("pe_fwd", 2.5, "pe_fwd_regulated"), ("ev_ebitda", 2.5, "ev_ebitda_regulated"),
                 ("dividend_yield_spread", 2.5, "dividend_yield_spread")],
    "reit":     [("p_ffo", 3.5, "p_ffo"), ("dividend_yield_spread", 2.5, "dividend_yield_spread"),
                 ("ev_ebitda", 1.5, "ev_ebitda_regulated")],
    "bank":     [("pe_fwd", 2.5, "pe_fwd_fin"), ("pe_ttm", 1.5, "pe_ttm_fin"),
                 ("pb_vs_justified", 3.0, "pb_vs_justified"), ("dividend_yield_spread", 1.5, "dividend_yield_spread")],
    "insurer":  [("pe_fwd", 2.5, "pe_fwd_fin"), ("pe_ttm", 1.5, "pe_ttm_fin"),
                 ("pb_vs_justified", 3.0, "pb_vs_justified"), ("dividend_yield_spread", 1.0, "dividend_yield_spread")],
}
# Loss-makers cannot be judged on earnings multiples: sales and cash flow only.
ABS_PLAN_UNPROFITABLE = [("ev_sales", 2.5, "ev_sales"), ("ps", 1.0, "ps"), ("fcf_yield", 2.0, "fcf_yield")]

# Multiples shown in the table per template (order = display order).
DISPLAY: dict[str, list[str]] = {
    "general":  ["pe_fwd", "pe_ttm", "peg", "ev_ebitda", "ev_ebit", "ev_sales", "ps", "pb", "fcf_yield",
                 "earnings_yield_spread", "dividend_yield"],
    "cyclical": ["ev_ebitda_avg", "ev_ebitda", "pe_ttm", "pe_fwd", "ev_sales", "pb", "fcf_yield", "dividend_yield",
                 "dividend_yield_spread"],
    "utility":  ["pe_fwd", "pe_ttm", "ev_ebitda", "pb", "dividend_yield", "dividend_yield_spread"],
    "reit":     ["p_ffo", "ev_ebitda", "pb", "dividend_yield", "dividend_yield_spread"],
    "bank":     ["pe_fwd", "pe_ttm", "pb", "ptbv", "dividend_yield", "dividend_yield_spread"],
    "insurer":  ["pe_fwd", "pe_ttm", "pb", "ptbv", "dividend_yield", "dividend_yield_spread"],
}


def _bounded(value: Optional[float], maximum: float) -> Optional[float]:
    return value if value is not None and 0 < value <= maximum else None


def peg_growth(facts: Facts) -> Optional[float]:
    """Expected EPS growth used for PEG: next fiscal year, else current fiscal year, else history."""
    for key in ("eps_growth_est_1y", "eps_growth_est_0y", "eps_cagr"):
        value = facts.get(key)
        if value is not None:
            return clamp(value, PEG_GROWTH_MIN, PEG_GROWTH_MAX) if value > 0 else None
    return None


def compute_multiples(facts: Facts) -> dict[str, Optional[float]]:
    """Current multiples from a company's facts (usable for the target and for its peers alike)."""
    get = facts.get
    price, cap, ev = get("price"), get("market_cap_fin"), get("enterprise_value_fin")
    rf = get("risk_free")
    eps_fwd = get("eps_est_1y_trade") or get("eps_est_0y_trade")
    pe_ttm = _bounded(safe_div(price, get("eps_ttm_trade")), MAX_PE)
    pe_fwd = _bounded(safe_div(price, eps_fwd), MAX_PE)
    growth = peg_growth(facts)
    out: dict[str, Optional[float]] = {
        "pe_ttm": pe_ttm,
        "pe_fwd": pe_fwd,
        "peg": pe_fwd / (growth * 100.0) if pe_fwd is not None and growth else None,
        "ev_ebitda": _bounded(safe_div(ev, get("ebitda_ttm")), MAX_EV_EBITDA) if ev and ev > 0 else None,
        "ev_ebit": _bounded(safe_div(ev, get("ebit_ttm")), MAX_EV_EBITDA * 1.5) if ev and ev > 0 else None,
        "ev_sales": _bounded(safe_div(ev, get("revenue_ttm")), MAX_PS) if ev and ev > 0 else None,
        "ps": _bounded(safe_div(cap, get("revenue_ttm")), MAX_PS),
        "pb": _bounded(safe_div(price, get("book_value_per_share")), MAX_PB),
        "ptbv": _bounded(safe_div(price, get("tangible_book_per_share")), MAX_PB),
        "p_ffo": _bounded(safe_div(price, get("ffo_per_share")), MAX_PE),
        "fcf_yield": safe_div(get("fcf_ttm"), cap, positive_denominator=True) if get("fcf_ttm") is not None else None,
        "dividend_yield": get("dividend_yield"),
    }
    earnings_yield = safe_div(get("eps_ttm_trade"), price)
    out["earnings_yield_spread"] = earnings_yield - rf if earnings_yield is not None and rf is not None else None
    dividend_yield = get("dividend_yield")
    out["dividend_yield_spread"] = (dividend_yield - rf if dividend_yield is not None and rf is not None
                                    and dividend_yield > 0 else None)
    ebitda_history = facts.history("ebitda")
    if ev and ev > 0 and ebitda_history is not None and len(ebitda_history) >= 3:
        average = float(ebitda_history.mean())
        out["ev_ebitda_avg"] = _bounded(ev / average, MAX_EV_EBITDA) if average > 0 else None
    else:
        out["ev_ebitda_avg"] = None
    return out


# -------------------------------------------------------------------------------------- own history
def _split_factor_after(company: CompanyData, date: pd.Timestamp) -> float:
    later = company.splits[company.splits.index > date] if len(company.splits) else []
    factor = 1.0
    for ratio in later:
        if ratio and ratio > 0:
            factor *= float(ratio)
    return factor


def historical_multiples(company: CompanyData, facts: Facts) -> dict[str, list[float]]:
    """Multiples at which the company traded in each past fiscal year (average price of that year).

    Built from totals: market cap of year k = average close during the fiscal year × shares of that year,
    converted into the reporting currency at that year's average FX rate. Share counts are put on today's
    split basis when Yahoo reports them unadjusted.
    """
    prices = company.prices
    out: dict[str, list[float]] = {"pe_ttm": [], "ps": [], "pb": [], "ev_ebitda": [], "p_ffo": []}
    revenue = facts.annual.get("revenue")
    if revenue is None or not len(prices):
        return out
    shares_now = facts.get("shares_outstanding")
    series = {key: facts.annual.get(key) for key in
              ("net_income", "equity", "ebitda", "total_debt", "cash", "shares_period_end", "shares_diluted", "ffo")}

    def at(key: str, date: pd.Timestamp) -> Optional[float]:
        s = series.get(key)
        if s is None or date not in s.index:
            return None
        return finite(s.loc[date])

    for date in revenue.index:
        window = prices[(prices.index > date - pd.Timedelta(days=365)) & (prices.index <= date)]
        if len(window) < 60:
            continue
        average_price = float(window["Close"].mean())
        shares = at("shares_period_end", date) or at("shares_diluted", date)
        if not shares or shares <= 0:
            continue
        factor = _split_factor_after(company, date)
        if factor != 1.0 and shares_now:
            # pick the basis (as reported vs split-adjusted) that is closer to today's share count
            if abs(shares * factor / shares_now - 1.0) < abs(shares / shares_now - 1.0):
                shares *= factor
        rate = 1.0
        if not company.same_currency:
            if company.fx_history is not None and len(company.fx_history):
                fx_window = company.fx_history[(company.fx_history.index > date - pd.Timedelta(days=365))
                                               & (company.fx_history.index <= date)]
                rate = float(fx_window.mean()) if len(fx_window) else (company.fx_fin_to_trade or 0.0)
            else:
                rate = company.fx_fin_to_trade or 0.0
            if not rate:
                continue
        cap_fin = average_price * shares / rate
        sales, net, equity, ebitda = finite(revenue.loc[date]), at("net_income", date), at("equity", date), at("ebitda", date)
        debt, cash, ffo = at("total_debt", date), at("cash", date), at("ffo", date)
        for key, value, limit in (
            ("pe_ttm", safe_div(cap_fin, net), MAX_PE), ("ps", safe_div(cap_fin, sales), MAX_PS),
            ("pb", safe_div(cap_fin, equity), MAX_PB), ("p_ffo", safe_div(cap_fin, ffo), MAX_PE),
            ("ev_ebitda", safe_div(cap_fin + (debt or 0.0) - (cash or 0.0), ebitda) if debt is not None else None,
             MAX_EV_EBITDA),
        ):
            bounded = _bounded(value, limit)
            if bounded is not None:
                out[key].append(bounded)
    return out


def history_stats(current: Optional[float], past: Sequence[float]) -> tuple[Optional[float], Optional[float]]:
    """(median of the past values, percentile of ``current`` among them) — (None, None) if too few."""
    if len(past) < MIN_HISTORY_POINTS:
        return None, None
    return median(past), percentile_rank(current, past) if current is not None else None


# ----------------------------------------------------------------------------------------- industry
INDUSTRY_COLUMNS = {"pe_ttm": "trailing_pe", "pe_fwd": "forward_pe", "pb": "price_to_book"}


def industry_values(industry: Optional[IndustrySnapshot], multiple_id: str, exclude: str = "") -> list[float]:
    """Positive, sane values of one multiple across the industry (excluding the company itself)."""
    if industry is None or not len(industry.quotes):
        return []
    frame = industry.quotes
    if exclude:
        frame = frame[frame["symbol"] != exclude]
    limit = {"pe_ttm": MAX_PE, "pe_fwd": MAX_PE, "pb": MAX_PB, "peg": 20.0}[multiple_id]
    if multiple_id == "peg":
        values = []
        for _, row in frame.iterrows():
            pe, eps_now, eps_next = finite(row.get("forward_pe")), finite(row.get("eps_ttm")), finite(row.get("eps_forward"))
            if pe and pe > 0 and eps_now and eps_now > 0 and eps_next and eps_next > eps_now:
                growth = clamp(eps_next / eps_now - 1.0, PEG_GROWTH_MIN, PEG_GROWTH_MAX)
                values.append(pe / (growth * 100.0))
        return [v for v in values if 0 < v <= limit]
    column = INDUSTRY_COLUMNS[multiple_id]
    if column not in frame.columns:
        return []
    return [v for v in (finite(x) for x in frame[column]) if v is not None and 0 < v <= limit]


def industry_stats(current: Optional[float], values: Sequence[float]) -> tuple[Optional[float], Optional[float]]:
    if len(values) < MIN_INDUSTRY_POINTS:
        return None, None
    return median(values), percentile_rank(current, values) if current is not None else None
