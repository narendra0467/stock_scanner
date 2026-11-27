"""Scoring templates: which economics a company is judged by.

A bank is not scored like a chip maker. ``classify`` assigns one template (plus overlays) from Yahoo's
sector / industry keys and, where those are ambiguous, from the shape of the statements. ``PLANS`` then
says, per template, which metrics feed each pillar, with what weight and on which scoring curve, and
``PILLAR_WEIGHTS`` how the pillars combine. Everything here is data, so calibration is a table edit.
"""

from __future__ import annotations

from nrscanner.core import Curve
from nrscanner.datatypes import CompanyData
from nrscanner.fundamentals.statements import Statements

TEMPLATE_LABELS = {
    "general": "General operating company",
    "bank": "Bank / lender",
    "insurer": "Insurer",
    "reit": "REIT",
    "utility": "Utility / pipeline",
    "cyclical": "Cyclical resources (energy, materials)",
}

PILLAR_NAMES = {
    "valuation": "Valuation",
    "profitability": "Profitability & Returns",
    "growth": "Growth",
    "health": "Financial Health",
    "quality": "Cash Flow & Earnings Quality",
    "capital": "Capital Allocation",
    "outlook": "Outlook & Sentiment",
}
PILLAR_ORDER = ("valuation", "profitability", "growth", "health", "quality", "capital", "outlook")

# Pillar weights in percent (each row sums to 100).
PILLAR_WEIGHTS = {
    "general":  {"valuation": 20.0, "profitability": 20.0, "growth": 17.5, "health": 15.0, "quality": 12.5, "capital": 7.5, "outlook": 7.5},
    "cyclical": {"valuation": 20.0, "profitability": 17.5, "growth": 12.5, "health": 20.0, "quality": 12.5, "capital": 10.0, "outlook": 7.5},
    "utility":  {"valuation": 22.5, "profitability": 15.0, "growth": 12.5, "health": 17.5, "quality": 10.0, "capital": 15.0, "outlook": 7.5},
    "reit":     {"valuation": 22.5, "profitability": 15.0, "growth": 12.5, "health": 20.0, "quality": 10.0, "capital": 12.5, "outlook": 7.5},
    "bank":     {"valuation": 22.5, "profitability": 22.5, "growth": 12.5, "health": 15.0, "quality": 7.5, "capital": 12.5, "outlook": 7.5},
    "insurer":  {"valuation": 22.5, "profitability": 22.5, "growth": 12.5, "health": 15.0, "quality": 7.5, "capital": 12.5, "outlook": 7.5},
}
# A pillar with less than this share of its metric weight available is "insufficient" and is left out.
MIN_PILLAR_COVERAGE = 0.40

BANK_INDUSTRIES = {"banks-diversified", "banks-regional", "mortgage-finance", "reit-mortgage"}
FINANCIAL_AMBIGUOUS = {"capital-markets", "asset-management", "credit-services", "financial-conglomerates",
                       "financial-data-stock-exchanges", "shell-companies", "insurance-brokers"}
PIPELINE_INDUSTRIES = {"oil-gas-midstream"}
PRE_REVENUE_MAX = 25e6            # revenue below this (reporting currency) with an operating loss = pre-revenue
GROWTH_OVERLAY_MIN = 0.15         # revenue growth above this with an operating loss = unprofitable growth


def classify(company: CompanyData, st: Statements) -> tuple[str, list[str]]:
    """-> (template id, overlays). Overlays: pre_revenue, unprofitable_growth, loss_making."""
    profile = company.profile
    sector, industry = profile.sector_key or "", profile.industry_key or ""

    if industry in BANK_INDUSTRIES:
        template = "bank"
    elif industry.startswith("reit-"):
        template = "reit"
    elif industry.startswith("insurance-") and industry != "insurance-brokers":
        template = "insurer"
    elif sector == "financial-services":
        # Brokers / asset managers / card networks: bank-like only if they report like a lender.
        lender_like = (not st.has_row("operating_income_row")) and st.has_row("net_interest_income")
        template = "bank" if lender_like else "general"
    elif sector == "utilities" or industry in PIPELINE_INDUSTRIES:
        template = "utility"
    elif sector in ("energy", "basic-materials"):
        template = "cyclical"
    else:
        template = "general"

    overlays: list[str] = []
    revenue, operating = st.cur("revenue"), st.ebit(st.p_income)
    net = st.net_income_common(st.p_income)
    if template in ("general", "cyclical"):
        if revenue is None or revenue <= 0 or (revenue < PRE_REVENUE_MAX and (operating or 0.0) < 0):
            overlays.append("pre_revenue")
        elif operating is not None and operating < 0:
            fy0, fy1 = st.fy("revenue", 0), st.fy("revenue", 1)
            if fy0 and fy1 and fy1 > 0 and fy0 / fy1 - 1.0 >= GROWTH_OVERLAY_MIN:
                overlays.append("unprofitable_growth")
    if net is not None and net < 0:
        overlays.append("loss_making")
    return template, overlays


# ============================================================================================ curves
# (value, score) breakpoints; fractions are fractions (0.12 = 12%).
C: dict[str, Curve] = {
    # ---- returns
    "roic":            [(0.0, 8), (0.04, 28), (0.08, 50), (0.12, 68), (0.18, 84), (0.25, 94), (0.35, 100)],
    "roic_capital_heavy": [(0.0, 8), (0.03, 30), (0.05, 52), (0.07, 70), (0.09, 84), (0.12, 100)],
    "roic_spread":     [(-0.10, 0), (-0.04, 22), (0.0, 45), (0.03, 62), (0.08, 82), (0.15, 96), (0.25, 100)],
    "roe":             [(0.0, 8), (0.06, 32), (0.10, 50), (0.15, 68), (0.22, 85), (0.35, 100)],
    "roe_bank":        [(0.0, 5), (0.05, 28), (0.09, 50), (0.12, 68), (0.15, 84), (0.19, 100)],
    "roe_regulated":   [(0.0, 8), (0.04, 30), (0.07, 52), (0.09, 68), (0.11, 82), (0.14, 100)],
    "roa_bank":        [(0.0, 5), (0.004, 30), (0.008, 55), (0.011, 74), (0.014, 90), (0.018, 100)],
    "roa_insurer":     [(0.0, 5), (0.004, 35), (0.008, 55), (0.015, 76), (0.025, 92), (0.04, 100)],
    # ---- margins
    "gross_margin":    [(0.05, 12), (0.15, 30), (0.30, 50), (0.45, 68), (0.60, 84), (0.75, 100)],
    "operating_margin": [(-0.10, 0), (0.0, 12), (0.05, 34), (0.10, 52), (0.16, 68), (0.25, 85), (0.35, 100)],
    "operating_margin_cyclical": [(-0.10, 0), (0.0, 15), (0.08, 42), (0.15, 62), (0.25, 82), (0.40, 100)],
    "operating_margin_utility": [(0.0, 10), (0.08, 38), (0.15, 60), (0.22, 78), (0.32, 100)],
    "fcf_margin":      [(-0.10, 0), (0.0, 18), (0.04, 40), (0.08, 58), (0.15, 76), (0.22, 90), (0.30, 100)],
    "pretax_margin_fin": [(0.0, 5), (0.10, 28), (0.20, 50), (0.30, 70), (0.40, 88), (0.50, 100)],
    "ffo_margin":      [(0.20, 15), (0.35, 40), (0.50, 62), (0.62, 80), (0.75, 100)],
    "margin_trend":    [(-0.12, 0), (-0.05, 22), (-0.02, 40), (0.0, 55), (0.02, 68), (0.05, 84), (0.10, 100)],
    "margin_stability": [(0.01, 100), (0.03, 82), (0.06, 60), (0.10, 35), (0.20, 5)],          # stdev, lower is better
    "roe_stability":   [(0.01, 100), (0.025, 82), (0.05, 58), (0.08, 32), (0.15, 5)],
    # ---- growth
    "revenue_growth":  [(-0.20, 0), (-0.05, 20), (0.0, 36), (0.05, 54), (0.10, 68), (0.20, 85), (0.35, 96), (0.50, 100)],
    "revenue_growth_mature": [(-0.15, 0), (-0.03, 25), (0.0, 40), (0.03, 58), (0.06, 74), (0.10, 88), (0.18, 100)],
    "eps_growth":      [(-0.40, 0), (-0.15, 18), (0.0, 38), (0.07, 56), (0.15, 72), (0.30, 88), (0.60, 100)],
    "eps_growth_mature": [(-0.30, 0), (-0.10, 22), (0.0, 42), (0.05, 60), (0.10, 78), (0.18, 92), (0.30, 100)],
    "consistency":     [(0.0, 0), (0.34, 30), (0.5, 48), (0.67, 66), (1.0, 100)],
    # ---- leverage / liquidity
    "net_debt_ebitda": [(-1.0, 100), (0.0, 94), (1.0, 80), (2.0, 62), (3.0, 44), (4.0, 28), (5.5, 10), (7.0, 0)],
    "net_debt_ebitda_capital_heavy": [(2.0, 96), (3.5, 80), (4.5, 64), (5.5, 46), (6.5, 28), (8.0, 8), (10.0, 0)],
    "net_debt_ebitda_cyclical": [(-1.0, 100), (0.0, 94), (0.75, 80), (1.5, 62), (2.5, 40), (3.5, 20), (5.0, 0)],
    "interest_coverage": [(0.0, 0), (1.5, 18), (3.0, 42), (6.0, 68), (10.0, 84), (20.0, 100)],
    "interest_coverage_capital_heavy": [(1.0, 5), (1.8, 30), (2.5, 52), (3.5, 72), (5.0, 90), (7.0, 100)],
    "current_ratio":   [(0.5, 10), (0.8, 30), (1.0, 46), (1.5, 68), (2.0, 84), (3.0, 100)],
    "debt_to_equity":  [(0.0, 100), (0.3, 88), (0.7, 70), (1.2, 50), (2.0, 30), (3.5, 8), (5.0, 0)],
    "debt_to_equity_capital_heavy": [(0.5, 95), (1.0, 78), (1.5, 60), (2.2, 40), (3.0, 20), (4.5, 0)],
    "debt_to_assets_reit": [(0.25, 96), (0.35, 82), (0.45, 62), (0.55, 38), (0.65, 14), (0.75, 0)],
    "cash_runway":     [(0.5, 0), (1.0, 18), (2.0, 48), (3.0, 68), (5.0, 100)],
    "short_debt_coverage": [(0.25, 5), (0.5, 28), (1.0, 55), (2.0, 80), (4.0, 100)],
    "equity_to_assets_bank": [(0.03, 5), (0.05, 35), (0.065, 58), (0.08, 76), (0.10, 90), (0.13, 100)],
    "equity_to_assets_insurer": [(0.04, 10), (0.08, 40), (0.15, 66), (0.25, 86), (0.40, 100)],
    "altman_z":        [(0.5, 0), (1.81, 28), (2.99, 62), (4.5, 82), (7.0, 100)],
    # ---- quality
    "cash_conversion": [(0.3, 0), (0.7, 34), (1.0, 64), (1.3, 84), (1.8, 100)],
    "fcf_conversion":  [(0.0, 8), (0.4, 34), (0.7, 56), (1.0, 78), (1.3, 94), (1.6, 100)],
    "accruals":        [(-0.10, 100), (-0.03, 86), (0.0, 72), (0.04, 50), (0.08, 28), (0.15, 5)],   # lower is better
    "sbc":             [(0.0, 100), (0.02, 86), (0.05, 66), (0.10, 42), (0.18, 15), (0.28, 0)],
    "piotroski":       [(1.0, 0), (3.0, 22), (4.0, 38), (5.0, 52), (6.0, 66), (7.0, 80), (8.0, 92), (9.0, 100)],
    "beneish":         [(-3.6, 100), (-2.6, 82), (-2.22, 62), (-1.78, 32), (-1.0, 0)],              # lower is better
    "positive_share":  [(0.0, 0), (0.5, 38), (0.75, 66), (1.0, 100)],
    "ocf_div_coverage": [(0.8, 5), (1.2, 35), (1.8, 62), (2.5, 82), (4.0, 100)],
    # ---- capital allocation
    "share_change":    [(-0.05, 100), (-0.02, 88), (0.0, 72), (0.015, 54), (0.04, 30), (0.08, 8), (0.15, 0)],
    "share_change_reit": [(-0.02, 100), (0.0, 85), (0.03, 66), (0.06, 44), (0.10, 20), (0.18, 0)],
    "shareholder_yield": [(-0.06, 0), (-0.02, 20), (0.0, 38), (0.02, 58), (0.04, 76), (0.07, 92), (0.10, 100)],
    "dividend_coverage": [(0.5, 0), (1.0, 34), (1.5, 62), (2.5, 86), (4.0, 100)],
    "payout":          [(0.0, 62), (0.10, 78), (0.35, 92), (0.55, 84), (0.75, 54), (0.95, 22), (1.3, 0)],
    "payout_bank":     [(0.0, 55), (0.20, 76), (0.40, 92), (0.55, 78), (0.70, 48), (0.90, 12), (1.1, 0)],
    "payout_regulated": [(0.30, 80), (0.55, 92), (0.70, 78), (0.85, 52), (1.0, 24), (1.3, 0)],
    "ffo_payout":      [(0.45, 96), (0.65, 88), (0.80, 68), (0.92, 42), (1.05, 15), (1.25, 0)],
    "dividend_growth": [(-0.10, 0), (0.0, 38), (0.03, 58), (0.06, 74), (0.10, 90), (0.15, 100)],
    "goodwill":        [(0.0, 92), (0.15, 82), (0.30, 64), (0.45, 42), (0.60, 20), (0.75, 5)],       # lower is better
    # ---- outlook
    "eps_revision":    [(-0.25, 0), (-0.08, 22), (-0.02, 40), (0.0, 52), (0.03, 66), (0.08, 82), (0.20, 100)],
    "revision_breadth": [(-1.0, 0), (-0.4, 26), (0.0, 50), (0.4, 74), (1.0, 100)],
    "surprise":        [(-0.20, 0), (-0.05, 24), (0.0, 48), (0.03, 66), (0.08, 84), (0.20, 100)],
    "beat_rate":       [(0.0, 0), (0.5, 40), (0.75, 70), (1.0, 100)],
    "analyst_rating":  [(1.0, 100), (1.5, 90), (2.0, 74), (2.5, 54), (3.0, 34), (3.5, 16), (4.5, 0)],  # 1 = strong buy
    "analyst_upside":  [(-0.25, 5), (-0.05, 30), (0.05, 50), (0.15, 68), (0.30, 86), (0.50, 100)],
    "insider":         [(-0.30, 15), (-0.08, 36), (0.0, 55), (0.02, 74), (0.10, 100)],
    "short_interest":  [(0.01, 88), (0.03, 74), (0.07, 52), (0.12, 30), (0.20, 10), (0.30, 0)],        # lower is better
}

Plan = dict[str, list[tuple[str, float, str]]]     # pillar -> [(fact id, weight, curve name)]

_OUTLOOK = [
    ("eps_revision_90d", 2.5, "eps_revision"),
    ("revision_breadth_30d", 1.5, "revision_breadth"),
    ("earnings_surprise_avg", 1.5, "surprise"),
    ("earnings_beat_rate", 1.0, "beat_rate"),
    ("analyst_rating", 1.5, "analyst_rating"),
    ("analyst_upside", 1.0, "analyst_upside"),
    ("insider_net_pct", 0.5, "insider"),
    ("short_interest", 0.75, "short_interest"),
]

PLANS: dict[str, Plan] = {
    "general": {
        "profitability": [
            ("roic", 3.0, "roic"), ("roic_spread", 1.5, "roic_spread"), ("roe", 1.5, "roe"),
            ("operating_margin", 2.0, "operating_margin"), ("gross_margin", 1.0, "gross_margin"),
            ("fcf_margin", 2.0, "fcf_margin"), ("op_margin_trend", 1.5, "margin_trend"),
            ("op_margin_stability", 1.0, "margin_stability"),
        ],
        "growth": [
            ("revenue_growth_fy", 2.0, "revenue_growth"), ("revenue_growth_q", 2.0, "revenue_growth"),
            ("revenue_cagr", 2.0, "revenue_growth"), ("eps_growth_fy", 1.5, "eps_growth"),
            ("eps_cagr", 1.5, "eps_growth"), ("revenue_growth_fwd", 2.0, "revenue_growth"),
            ("eps_growth_fwd", 2.0, "eps_growth"), ("growth_consistency", 1.0, "consistency"),
        ],
        "health": [
            ("net_debt_to_ebitda", 3.0, "net_debt_ebitda"), ("interest_coverage", 2.5, "interest_coverage"),
            ("debt_to_equity", 1.5, "debt_to_equity"), ("current_ratio", 1.0, "current_ratio"),
            ("short_debt_coverage", 1.0, "short_debt_coverage"), ("altman_z", 1.5, "altman_z"),
            ("cash_runway_years", 2.5, "cash_runway"),
        ],
        "quality": [
            ("cash_conversion", 2.0, "cash_conversion"), ("fcf_conversion", 2.0, "fcf_conversion"),
            ("accruals_ratio", 1.5, "accruals"), ("sbc_pct_revenue", 1.5, "sbc"),
            ("piotroski_f", 2.0, "piotroski"), ("beneish_m", 1.0, "beneish"),
            ("fcf_positive_share", 1.5, "positive_share"),
        ],
        "capital": [
            ("share_count_change", 2.5, "share_change"), ("shareholder_yield", 2.0, "shareholder_yield"),
            ("dividend_coverage", 1.5, "dividend_coverage"), ("payout_ratio", 1.0, "payout"),
            ("dividend_growth", 1.0, "dividend_growth"), ("goodwill_to_assets", 0.75, "goodwill"),
        ],
        "outlook": _OUTLOOK,
    },
    "cyclical": {
        "profitability": [
            ("roic_avg", 3.0, "roic"), ("roic", 1.5, "roic"), ("roe_avg", 1.5, "roe"),
            ("operating_margin_avg", 2.0, "operating_margin_cyclical"),
            ("operating_margin", 1.0, "operating_margin_cyclical"), ("fcf_margin", 2.0, "fcf_margin"),
            ("op_margin_stability", 1.0, "margin_stability"),
        ],
        "growth": [
            ("revenue_cagr", 2.5, "revenue_growth_mature"), ("revenue_growth_fy", 1.5, "revenue_growth_mature"),
            ("revenue_growth_q", 1.0, "revenue_growth_mature"), ("eps_cagr", 1.5, "eps_growth_mature"),
            ("revenue_growth_fwd", 1.5, "revenue_growth_mature"), ("eps_growth_fwd", 1.5, "eps_growth_mature"),
            ("growth_consistency", 1.0, "consistency"),
        ],
        "health": [
            ("net_debt_to_ebitda", 3.5, "net_debt_ebitda_cyclical"), ("interest_coverage", 2.5, "interest_coverage"),
            ("debt_to_equity", 1.5, "debt_to_equity"), ("current_ratio", 1.0, "current_ratio"),
            ("short_debt_coverage", 1.0, "short_debt_coverage"), ("altman_z", 1.5, "altman_z"),
            ("cash_runway_years", 2.5, "cash_runway"),
        ],
        "quality": [
            ("cash_conversion", 2.0, "cash_conversion"), ("fcf_conversion", 2.0, "fcf_conversion"),
            ("accruals_ratio", 1.5, "accruals"), ("piotroski_f", 2.0, "piotroski"),
            ("fcf_positive_share", 2.0, "positive_share"), ("beneish_m", 0.75, "beneish"),
        ],
        "capital": [
            ("share_count_change", 2.0, "share_change"), ("shareholder_yield", 2.5, "shareholder_yield"),
            ("dividend_coverage", 2.0, "dividend_coverage"), ("payout_ratio", 1.0, "payout"),
            ("dividend_growth", 1.0, "dividend_growth"), ("goodwill_to_assets", 0.5, "goodwill"),
        ],
        "outlook": _OUTLOOK,
    },
    "utility": {
        "profitability": [
            ("roe", 3.0, "roe_regulated"), ("roic", 2.5, "roic_capital_heavy"),
            ("operating_margin", 2.0, "operating_margin_utility"), ("op_margin_stability", 1.5, "margin_stability"),
            ("op_margin_trend", 1.0, "margin_trend"),
        ],
        "growth": [
            ("revenue_cagr", 1.5, "revenue_growth_mature"), ("revenue_growth_fy", 1.0, "revenue_growth_mature"),
            ("eps_cagr", 2.0, "eps_growth_mature"), ("eps_growth_fy", 1.0, "eps_growth_mature"),
            ("eps_growth_fwd", 2.5, "eps_growth_mature"), ("dividend_growth", 2.0, "dividend_growth"),
            ("growth_consistency", 1.0, "consistency"),
        ],
        "health": [
            ("net_debt_to_ebitda", 3.5, "net_debt_ebitda_capital_heavy"),
            ("interest_coverage", 3.0, "interest_coverage_capital_heavy"),
            ("debt_to_equity", 2.0, "debt_to_equity_capital_heavy"),
            ("short_debt_coverage", 0.75, "short_debt_coverage"),
        ],
        "quality": [
            ("cash_conversion", 2.5, "cash_conversion"), ("ocf_dividend_coverage", 2.5, "ocf_div_coverage"),
            ("accruals_ratio", 1.0, "accruals"), ("piotroski_f", 1.5, "piotroski"),
            ("earnings_positive_share", 1.5, "positive_share"),
        ],
        "capital": [
            ("payout_ratio", 3.0, "payout_regulated"), ("dividend_growth", 2.0, "dividend_growth"),
            ("share_count_change", 2.0, "share_change_reit"), ("goodwill_to_assets", 0.5, "goodwill"),
        ],
        "outlook": _OUTLOOK,
    },
    "reit": {
        "profitability": [
            ("ffo_margin", 3.0, "ffo_margin"), ("operating_margin", 1.5, "operating_margin_utility"),
            ("roe", 1.0, "roe_regulated"), ("op_margin_stability", 1.5, "margin_stability"),
        ],
        "growth": [
            ("revenue_cagr", 2.0, "revenue_growth_mature"), ("revenue_growth_fy", 1.5, "revenue_growth_mature"),
            ("ffo_ps_growth", 3.0, "eps_growth_mature"), ("dividend_growth", 2.0, "dividend_growth"),
            ("revenue_growth_fwd", 1.5, "revenue_growth_mature"), ("growth_consistency", 1.0, "consistency"),
        ],
        "health": [
            ("net_debt_to_ebitda", 3.5, "net_debt_ebitda_capital_heavy"),
            ("interest_coverage_ebitda", 3.0, "interest_coverage_capital_heavy"),
            ("debt_to_assets", 2.0, "debt_to_assets_reit"), ("short_debt_coverage", 0.5, "short_debt_coverage"),
        ],
        "quality": [
            ("ocf_dividend_coverage", 3.0, "ocf_div_coverage"), ("cash_conversion_ffo", 2.0, "cash_conversion"),
            ("earnings_positive_share", 1.0, "positive_share"),
        ],
        "capital": [
            ("ffo_payout", 3.5, "ffo_payout"), ("dividend_growth", 2.0, "dividend_growth"),
            ("share_count_change", 2.0, "share_change_reit"),
        ],
        "outlook": _OUTLOOK,
    },
    "bank": {
        "profitability": [
            ("roe", 3.5, "roe_bank"), ("roa", 2.5, "roa_bank"), ("pretax_margin", 1.5, "pretax_margin_fin"),
            ("roe_avg", 1.5, "roe_bank"), ("roe_stability", 1.0, "roe_stability"),
        ],
        "growth": [
            ("revenue_cagr", 1.5, "revenue_growth_mature"), ("revenue_growth_fy", 1.5, "revenue_growth_mature"),
            ("eps_cagr", 2.0, "eps_growth_mature"), ("eps_growth_fy", 1.5, "eps_growth_mature"),
            ("eps_growth_fwd", 2.5, "eps_growth_mature"), ("bvps_cagr", 2.0, "eps_growth_mature"),
            ("growth_consistency", 1.0, "consistency"),
        ],
        "health": [
            ("equity_to_assets", 3.5, "equity_to_assets_bank"), ("tangible_equity_to_assets", 2.0, "equity_to_assets_bank"),
            ("earnings_positive_share", 2.0, "positive_share"),
        ],
        "quality": [
            ("roe_stability", 2.0, "roe_stability"), ("earnings_positive_share", 2.0, "positive_share"),
            ("earnings_surprise_avg", 1.0, "surprise"),
        ],
        "capital": [
            ("payout_ratio", 3.0, "payout_bank"), ("dividend_growth", 2.0, "dividend_growth"),
            ("share_count_change", 2.5, "share_change"), ("shareholder_yield", 1.5, "shareholder_yield"),
        ],
        "outlook": _OUTLOOK,
    },
    "insurer": {
        "profitability": [
            ("roe", 3.5, "roe_bank"), ("roa", 2.0, "roa_insurer"), ("pretax_margin", 1.5, "pretax_margin_fin"),
            ("roe_avg", 1.5, "roe_bank"), ("roe_stability", 1.0, "roe_stability"),
        ],
        "growth": [
            ("revenue_cagr", 1.5, "revenue_growth_mature"), ("revenue_growth_fy", 1.5, "revenue_growth_mature"),
            ("eps_cagr", 2.0, "eps_growth_mature"), ("eps_growth_fy", 1.5, "eps_growth_mature"),
            ("eps_growth_fwd", 2.5, "eps_growth_mature"), ("bvps_cagr", 2.0, "eps_growth_mature"),
            ("growth_consistency", 1.0, "consistency"),
        ],
        "health": [
            ("equity_to_assets", 3.0, "equity_to_assets_insurer"), ("debt_to_equity", 2.5, "debt_to_equity"),
            ("earnings_positive_share", 2.0, "positive_share"),
        ],
        "quality": [
            ("roe_stability", 2.0, "roe_stability"), ("earnings_positive_share", 2.0, "positive_share"),
            ("earnings_surprise_avg", 1.0, "surprise"),
        ],
        "capital": [
            ("payout_ratio", 3.0, "payout_bank"), ("dividend_growth", 2.0, "dividend_growth"),
            ("share_count_change", 2.5, "share_change"), ("shareholder_yield", 1.5, "shareholder_yield"),
        ],
        "outlook": _OUTLOOK,
    },
}

# Metrics that only exist for some companies (dividend payers, cash burners). When they do not apply they
# are dropped from their pillar WITHOUT lowering its coverage — "no dividend" is not missing data.
OPTIONAL_METRICS = frozenset({
    "cash_runway_years", "dividend_coverage", "payout_ratio", "dividend_growth", "ocf_dividend_coverage",
    "ffo_payout", "beneish_m", "insider_net_pct", "short_interest", "altman_z", "gross_margin",
})
