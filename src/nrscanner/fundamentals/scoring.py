"""Fundamental score: facts -> pillar scores -> red flags -> the 0-100 number, its grade and its story.

    final = clamp( weighted pillars - penalties, 0, lowest cap )

* Pillars are the weighted mean of their metric sub-scores (piecewise-linear curves in ``templates.C``).
  Missing metrics lower a pillar's ``coverage``; a pillar under 40% coverage is left out and its weight
  is redistributed. Metrics that simply do not apply (dividend cover for a non-payer) are dropped
  without touching coverage.
* Red flags subtract points (total capped at ``MAX_TOTAL_PENALTY``) and / or cap the score. A company
  with thin data, no revenue, or burning cash at a loss cannot clear the 70 gate whatever else it shows.
"""

from __future__ import annotations

from typing import Optional

from nrscanner import fmt
from nrscanner.core import clamp, curve_score, weighted_score
from nrscanner.datatypes import CompanyData
from nrscanner.facts import Fact, Facts
from nrscanner.fundamentals.templates import (
    MIN_PILLAR_COVERAGE,
    OPTIONAL_METRICS,
    PILLAR_NAMES,
    PILLAR_ORDER,
    PILLAR_WEIGHTS,
    PLANS,
    C,
)
from nrscanner.models import (
    FinancialHistory,
    Flag,
    FundamentalReport,
    Metric,
    PeriodRow,
    Pillar,
    ValuationReport,
)

MAX_TOTAL_PENALTY = 15.0
LOW_COVERAGE = 0.60                 # overall data coverage below this cannot clear the gate
LOW_COVERAGE_CAP = 69.0
CASH_COVER_MIN = 5.0                # free cash flow at least this many times interest = cash services the debt
CASH_REPAY_YEARS = 3.0              # ... and repays the net debt within this many years
GRADE_BANDS = [(90, "A+"), (85, "A"), (80, "A-"), (75, "B+"), (70, "B"), (65, "B-"), (60, "C+"),
               (55, "C"), (50, "C-"), (40, "D"), (0, "F")]


def grade_for(score: float) -> str:
    for floor, grade in GRADE_BANDS:
        if score >= floor:
            return grade
    return "F"


def adjective(score: Optional[float]) -> str:
    if score is None:
        return "Not scored"
    for floor, word in ((85, "Excellent"), (70, "Strong"), (55, "Solid"), (40, "Mediocre"), (25, "Weak")):
        if score >= floor:
            return word
    return "Poor"


def tone_for(score: Optional[float]) -> Optional[str]:
    if score is None:
        return None
    return "positive" if score >= 70 else ("negative" if score < 40 else "neutral")


# ------------------------------------------------------------------------------------ interpretation
def _interpret(fact: Fact, score: Optional[float], facts: Facts) -> Optional[str]:
    if fact.value is None:
        override = fact.context.get("score_override")
        if override is not None:
            return f"{adjective(override)}: {fact.reason}."
        return None
    word, shown = adjective(score), fact.display
    fid = fact.id
    if fid == "roic" and facts.has("wacc"):
        return f"{word}: earns {shown} on invested capital against a {fmt.pct(facts.get('wacc'))} cost of capital."
    if fid == "roic_spread":
        return (f"{word}: creates value — returns exceed the cost of capital by {fmt.pct(abs(fact.value))}."
                if fact.value >= 0 else
                f"{word}: returns fall {fmt.pct(abs(fact.value))} short of the cost of capital.")
    if fid == "net_debt_to_ebitda":
        if fact.value <= 0:
            return f"{word}: net cash — more cash than debt."
        return f"{word}: net debt equals {fact.value:.1f} years of EBITDA."
    if fid in ("interest_coverage", "interest_coverage_ebitda"):
        tail = " (estimated — interest expense not reported)" if fact.context.get("estimated") else ""
        return f"{word}: operating profit covers interest {fact.value:.1f} times{tail}."
    if fid == "share_count_change":
        if fact.value < -0.002:
            return f"{word}: share count shrinking {fmt.pct(abs(fact.value))} a year (buybacks)."
        if fact.value > 0.002:
            return f"{word}: share count growing {fmt.pct(fact.value)} a year (dilution)."
        return f"{word}: share count flat."
    if fid == "cash_runway_years":
        return f"{word}: cash covers {fact.value:.1f} years of the current burn."
    if fid == "eps_revision_90d":
        direction = "raised" if fact.value > 0 else "cut"
        return f"{word}: analysts {direction} EPS estimates by {fmt.pct(abs(fact.value))} over 90 days."
    if fid == "revision_breadth_30d":
        return (f"{word}: {fact.context.get('up', 0)} upward vs {fact.context.get('down', 0)} downward "
                "estimate revisions in 30 days.")
    if fid == "analyst_rating":
        return f"{word}: mean rating {fact.value:.2f} (1 = strong buy, 5 = sell)."
    if fid == "piotroski_f":
        return f"{word}: {fact.context.get('passed')} of {fact.context.get('computable')} improvement signals pass."
    if fid in ("payout_ratio", "ffo_payout"):
        return f"{word}: pays out {shown} of {'FFO' if fid == 'ffo_payout' else 'earnings'}."
    if fid in ("op_margin_stability", "roe_stability"):
        return f"{word}: varies by ±{shown} from year to year."
    if fid == "op_margin_trend":
        return f"{word}: margin is {fmt.pct(abs(fact.value))} {'above' if fact.value >= 0 else 'below'} its recent average."
    return f"{word}: {shown}."


# ------------------------------------------------------------------------------------------- pillars
def _pillar(pillar_id: str, plan: list[tuple[str, float, str]], weight: float, facts: Facts) -> Pillar:
    metrics: list[Metric] = []
    scored: list[tuple[Optional[float], float]] = []
    for fid, metric_weight, curve_name in plan:
        fact = facts.fact(fid)
        override = fact.context.get("score_override")
        if fact.value is not None:
            score = curve_score(fact.value, C[curve_name])
        else:
            score = float(override) if override is not None else None
        if score is None and fid in OPTIONAL_METRICS:
            # Does not apply to this company: shown, but outside the weights and the coverage.
            metrics.append(fact.to_metric(score=None, weight=0.0, interpretation="Not applicable — " + (fact.reason or "n/a")))
            continue
        scored.append((score, metric_weight))
        metrics.append(fact.to_metric(score=score, weight=metric_weight, tone=tone_for(score),
                                      interpretation=_interpret(fact, score, facts)))
    score, coverage = weighted_score(scored)
    available = sum(1 for s, _ in scored if s is not None)
    sufficient = score is not None and coverage >= MIN_PILLAR_COVERAGE and available >= 2
    summary = None
    if sufficient:
        ranked = sorted((m for m in metrics if m.score is not None and m.weight > 0),
                        key=lambda m: (m.score - 50.0) * m.weight)
        worst, best = ranked[0], ranked[-1]
        if best.score >= 60 and worst.score < 45 and best.id != worst.id:
            summary = f"Helped by {fmt.lower_first(best.name)} ({best.display}); held back by {fmt.lower_first(worst.name)} ({worst.display})."
        elif best.score >= 60:
            summary = f"Led by {fmt.lower_first(best.name)} ({best.display})."
        else:
            summary = f"Held back by {fmt.lower_first(worst.name)} ({worst.display})."
    else:
        summary = "Not enough data to score this pillar."
    return Pillar(id=pillar_id, name=PILLAR_NAMES[pillar_id], score=score if sufficient else None, weight=weight,
                  coverage=round(coverage, 3), sufficient=sufficient, summary=summary, metrics=metrics)


def _valuation_pillar(valuation: ValuationReport, weight: float) -> Pillar:
    metrics = [Metric(id=m.id, name=m.name, value=m.value, display=m.display, unit="x", period=m.period,
                      formula=m.formula, score=m.score, weight=m.weight, interpretation=m.interpretation,
                      reason=m.reason, tone=tone_for(m.score),
                      context={k: v for k, v in (("industry_median", m.industry_median),
                                                 ("industry_percentile", m.industry_percentile),
                                                 ("peer_median", m.peer_median),
                                                 ("history_median", m.history_median)) if v is not None})
               for m in valuation.multiples]
    sufficient = valuation.score is not None
    return Pillar(id="valuation", name=PILLAR_NAMES["valuation"], score=valuation.score, weight=weight,
                  coverage=round(valuation.coverage, 3) if sufficient else 0.0, sufficient=sufficient,
                  summary=valuation.summary or (valuation.label if sufficient else "Not enough data to value this company."),
                  metrics=metrics)


# --------------------------------------------------------------------------------------------- flags
def _flags(company: CompanyData, facts: Facts, coverage: float) -> list[Flag]:
    f, template = facts, facts.template
    flags: list[Flag] = []

    def add(code: str, severity: str, title: str, message: str, evidence: str, pillar: Optional[str] = None,
            penalty: float = 0.0, cap: Optional[float] = None) -> None:
        flags.append(Flag(code=code, severity=severity, title=title, message=message, evidence=evidence,
                          pillar=pillar, penalty=penalty, cap=cap))

    get = f.get
    net, fcf = get("net_income_ttm"), get("fcf_ttm")
    coverage_fact = f.fact("interest_coverage_ebitda" if template == "reit" else "interest_coverage")
    interest_cover = coverage_fact.value
    capital_heavy = template in ("utility", "reit")
    operating = template in ("general", "cyclical")

    if "pre_revenue" in f.overlays:
        add("pre_revenue", "critical", "No meaningful revenue",
            "The company has little or no revenue: its value rests on a future that the statements cannot test.",
            f"Revenue {f.fact('revenue_ttm').display}", "growth", cap=40.0)

    equity = get("equity_common")
    if equity is not None and equity <= 0:
        stressed = (interest_cover is not None and interest_cover < 3.0) or (fcf is not None and fcf < 0)
        if stressed:
            add("negative_equity", "critical", "Negative equity with weak coverage",
                "Liabilities exceed assets and cash generation does not comfortably service the debt.",
                f"Common equity {f.fact('equity_common').display}", "health", penalty=4.0, cap=55.0)
        else:
            add("negative_equity", "info", "Negative shareholders' equity",
                "Equity is negative, usually from years of buybacks. Not a distress signal while cash flow covers "
                "the debt, but book-value ratios are meaningless.", f"Common equity {f.fact('equity_common').display}", "health")

    runway = get("cash_runway_years")
    if runway is not None:
        if runway < 1.0:
            add("cash_runway", "critical", "Less than a year of cash",
                "At the current burn rate the cash runs out within a year: expect dilution or new debt.",
                f"Runway {runway:.1f} years; FCF {f.fact('fcf_ttm').display}", "health", penalty=6.0, cap=40.0)
        elif runway < 2.0:
            add("cash_runway", "warning", "Under two years of cash",
                "Cash covers less than two years of the current burn.",
                f"Runway {runway:.1f} years", "health", penalty=4.0, cap=60.0)

    if net is not None and net < 0:
        if fcf is not None and fcf < 0:
            add("losses_and_burn", "warning", "Loss-making and burning cash",
                "No profit and negative free cash flow: the business is not yet self-funding.",
                f"Net income {f.fact('net_income_ttm').display}; FCF {f.fact('fcf_ttm').display}", "profitability",
                penalty=4.0, cap=65.0)
        else:
            add("net_loss", "warning", "Net loss over the last twelve months",
                "Reported a loss for the period (check whether one-off charges explain it).",
                f"Net income {f.fact('net_income_ttm').display}", "profitability", penalty=3.0)

    altman = get("altman_z")
    if altman is not None and altman < 1.81:
        if (interest_cover is not None and interest_cover < 1.5) or (fcf is not None and fcf < 0):
            add("distress", "critical", "Financial distress signals",
                "Altman Z is in the distress zone and cash generation is not covering obligations.",
                f"Altman Z {altman:.2f}", "health", penalty=5.0, cap=45.0)
        else:
            add("altman_distress", "warning", "Altman Z in the distress zone",
                "The balance sheet resembles companies that later failed; cash flow is currently adequate.",
                f"Altman Z {altman:.2f}", "health", penalty=3.0)

    # Debt is a solvency risk only if cash cannot service it. A company whose free cash flow pays its interest
    # many times over is not in distress because its accounts show a loss (often stock-based pay, which is
    # not cash); that loss is already flagged and scored as a loss.
    interest, net_debt = get("interest_expense_ttm"), get("net_debt")
    cash_services_debt = (fcf is not None and fcf > 0 and operating
                          and (interest is None or fcf >= CASH_COVER_MIN * interest)
                          and (net_debt is None or net_debt <= CASH_REPAY_YEARS * fcf))
    if interest_cover is not None:
        critical, warning = (1.5, 2.0) if capital_heavy else (1.5, 3.0)
        if interest_cover < critical and cash_services_debt:
            add("interest_coverage", "info", "Operating loss, but cash flow covers the interest",
                "Operating profit does not cover interest, but free cash flow pays it many times over: not a "
                "sign of distress.", f"Coverage {interest_cover:.1f}x; FCF {f.fact('fcf_ttm').display}; interest "
                f"{f.fact('interest_expense_ttm').display}", "health")
        elif interest_cover < critical:
            add("interest_coverage", "critical",
                "Operating profit does not cover interest" if interest_cover < 0 else "Operating profit barely covers interest",
                "Little margin for error: a downturn or refinancing at higher rates would strain the company.",
                f"Coverage {interest_cover:.1f}x", "health", penalty=6.0, cap=58.0)
        elif interest_cover < warning:
            add("interest_coverage", "warning", "Thin interest coverage",
                "Interest takes a large share of operating profit.", f"Coverage {interest_cover:.1f}x", "health",
                penalty=3.0)

    leverage = f.fact("net_debt_to_ebitda")
    if leverage.value is None and leverage.context.get("score_override") == 0.0 and cash_services_debt:
        add("leverage", "warning", "Net debt while operations show a loss",
            "Operations lose money on the accounts, but the business produces cash: free cash flow would repay the "
            f"net debt in about {max(net_debt or 0.0, 0.0) / fcf:.1f} years.",
            f"Net debt {f.fact('net_debt').display}; EBITDA {f.fact('ebitda_ttm').display}; FCF {f.fact('fcf_ttm').display}",
            "health", penalty=2.0)
    elif leverage.value is None and leverage.context.get("score_override") == 0.0:
        add("leverage", "critical", "Net debt with negative EBITDA",
            "The company carries net debt while operations lose money before interest and depreciation.",
            f"Net debt {f.fact('net_debt').display}; EBITDA {f.fact('ebitda_ttm').display}", "health",
            penalty=6.0, cap=55.0)
    elif leverage.value is not None:
        warning, critical = {"utility": (6.5, 8.0), "reit": (7.0, 9.0), "cyclical": (3.0, 4.5)}.get(template, (4.0, 6.0))
        if leverage.value > critical:
            add("leverage", "critical", "Very high leverage", "Debt is large relative to earnings power.",
                f"Net debt / EBITDA {leverage.value:.1f}x", "health", penalty=6.0, cap=60.0)
        elif leverage.value > warning:
            add("leverage", "warning", "High leverage", "Debt is elevated relative to earnings power.",
                f"Net debt / EBITDA {leverage.value:.1f}x", "health", penalty=3.0)

    dilution = get("share_count_change")
    if dilution is not None:
        warning, critical = (0.10, 0.20) if capital_heavy else (0.05, 0.12)
        if dilution > critical:
            add("dilution", "critical", "Heavy shareholder dilution",
                "The share count is growing fast: each share owns a shrinking slice of the business.",
                f"Share count +{dilution * 100:.1f}% a year", "capital", penalty=6.0, cap=62.0)
        elif dilution > warning:
            add("dilution", "warning", "Shareholder dilution", "The share count is rising steadily.",
                f"Share count +{dilution * 100:.1f}% a year", "capital", penalty=3.0)

    beneish = get("beneish_m")
    if beneish is not None and beneish > -1.78:
        add("beneish", "warning", "Earnings-manipulation screen triggered",
            "The Beneish M-score pattern matches past manipulators. Rapid genuine growth also triggers it: check "
            "receivables and accruals before relying on reported earnings.", f"M-score {beneish:.2f} (threshold -1.78)",
            "quality", penalty=3.0)

    accruals = get("accruals_ratio")
    if accruals is not None and accruals > 0.12:
        add("accruals", "warning", "Earnings not backed by cash",
            "Reported profit far exceeds operating cash flow.", f"Accruals {accruals * 100:.1f}% of assets", "quality",
            penalty=3.0)

    if (get("pays_dividend") or 0.0) > 0:
        if template == "reit":
            payout = get("ffo_payout")
            if payout is not None and payout > 1.0:
                add("dividend_uncovered", "warning", "Dividend exceeds FFO",
                    "The distribution is larger than funds from operations: it is being funded by debt or equity.",
                    f"Dividends / FFO {payout * 100:.0f}%", "capital", penalty=4.0)
        elif operating:
            cover = get("dividend_coverage")
            if cover is not None and cover < 1.0:
                add("dividend_uncovered", "warning", "Dividend not covered by free cash flow",
                    "Free cash flow does not pay for the dividend: it is being funded by cash or borrowing.",
                    f"FCF / dividends {cover:.1f}x", "capital", penalty=3.0)
        else:
            payout = get("payout_ratio")
            if payout is not None and payout > 1.0:
                add("dividend_uncovered", "warning", "Dividend exceeds earnings",
                    "The payout is larger than net income.", f"Payout {payout * 100:.0f}%", "capital", penalty=3.0)

    growth_fy, growth_q = get("revenue_growth_fy"), get("revenue_growth_q")
    if growth_fy is not None and growth_fy < -0.25:
        add("revenue_collapse", "critical", "Revenue is collapsing", "Sales fell by more than a quarter in a year.",
            f"Revenue {growth_fy * 100:+.1f}%", "growth", penalty=5.0, cap=55.0)
    elif growth_fy is not None and growth_fy < -0.10 and (growth_q is None or growth_q < -0.05):
        add("revenue_decline", "warning", "Revenue is shrinking", "Sales are declining and the latest quarter has not turned.",
            f"Fiscal year {growth_fy * 100:+.1f}%" + (f"; latest quarter {growth_q * 100:+.1f}%" if growth_q is not None else ""),
            "growth", penalty=4.0)

    trend = get("op_margin_trend")
    if trend is not None and trend < -0.08:
        add("margin_collapse", "warning", "Margins have fallen sharply",
            "Operating margin is well below its recent average.", f"{trend * 100:+.1f} points vs prior years",
            "profitability", penalty=3.0)

    sbc = get("sbc_pct_revenue")
    if sbc is not None and sbc > 0.20:
        add("sbc", "warning", "Very high stock-based compensation",
            "A fifth or more of revenue is paid out in stock: reported cash flow overstates what owners keep.",
            f"SBC {sbc * 100:.0f}% of revenue", "quality", penalty=2.0)

    positive_fcf = get("fcf_positive_share")
    if operating and positive_fcf is not None and positive_fcf <= 0.25 and "pre_revenue" not in f.overlays:
        add("chronic_burn", "warning", "Rarely generates free cash flow",
            "Free cash flow was negative in most recent fiscal years.", f"Positive in {positive_fcf * 100:.0f}% of years",
            "quality", penalty=3.0)

    revision = get("eps_revision_90d")
    if revision is not None and revision < -0.15:
        add("estimates_cut", "warning", "Analysts are cutting estimates",
            "Consensus earnings estimates fell sharply over the last 90 days.", f"EPS estimates {revision * 100:+.0f}%",
            "outlook", penalty=2.0)

    goodwill = get("goodwill_to_assets")
    if goodwill is not None and goodwill > 0.50:
        add("goodwill", "info", "Balance sheet is mostly goodwill",
            "More than half of assets are acquisition goodwill and intangibles: write-down risk if deals disappoint.",
            f"{goodwill * 100:.0f}% of assets", "capital")
    short = get("short_interest")
    if short is not None and short > 0.20:
        add("short_interest", "info", "Heavily shorted",
            "A large share of the float is sold short: expect volatility in both directions.",
            f"{short * 100:.0f}% of float", "outlook")
    age = get("statement_age_days")
    if age is not None and age > 200:
        add("stale_statements", "warning", "Financial statements are old",
            "The latest balance sheet is more than six months old: the picture may have changed.",
            f"{age:.0f} days old", None)
    risk = company.info_num("overallRisk")
    if risk is not None and risk >= 9:
        add("governance", "info", "Poor governance score",
            "Yahoo / ISS rate overall governance risk in the worst decile (audit, board, compensation, shareholder rights).",
            f"Governance risk {risk:.0f}/10", None)
    if company.profile.is_otc:
        add("otc", "info", "Over-the-counter listing", "Not listed on a major exchange: thinner liquidity and disclosure.",
            company.profile.exchange_name or company.profile.exchange, None)
    if coverage < LOW_COVERAGE:
        add("thin_data", "warning", "Too little data for a confident score",
            "Less than 60% of the scoring inputs were available, so the score is capped below the gate.",
            f"Data coverage {coverage * 100:.0f}%", None, cap=LOW_COVERAGE_CAP)
    return flags


# ----------------------------------------------------------------------------------------- narrative
def _narrative(company: CompanyData, facts: Facts, pillars: list[Pillar], flags: list[Flag],
               valuation: ValuationReport, score: float, grade: str, gate: float
               ) -> tuple[list[str], list[str], list[str], list[str], str]:
    scored = [m for p in pillars if p.id != "valuation" for m in p.metrics if m.score is not None and m.weight >= 1.0]
    strengths = [f"{m.name}: {m.display}" + (f" ({m.period})" if m.period else "")
                 for m in sorted(scored, key=lambda m: -(m.score - 50) * m.weight) if m.score >= 75][:6]
    weaknesses = [f"{m.name}: {m.display}" + (f" ({m.period})" if m.period else "")
                  for m in sorted(scored, key=lambda m: (m.score - 50) * m.weight) if m.score <= 38][:6]

    ranked = sorted((p for p in pillars if p.sufficient and p.score is not None), key=lambda p: -p.score)
    bull: list[str] = []
    bear: list[str] = []
    for pillar in ranked[:3]:
        if pillar.score >= 65:
            leaders = [m for m in pillar.metrics if m.score is not None and m.score >= 70 and m.weight > 0][:2]
            detail = ", ".join(f"{fmt.lower_first(m.name)} {m.display}" for m in leaders)
            bull.append(f"{pillar.name} is a strength (score {pillar.score:.0f})" + (f": {detail}." if detail else "."))
    for pillar in reversed(ranked[-3:]):
        if pillar.score < 50:
            laggards = [m for m in pillar.metrics if m.score is not None and m.score < 40 and m.weight > 0][:2]
            detail = ", ".join(f"{fmt.lower_first(m.name)} {m.display}" for m in laggards)
            bear.append(f"{pillar.name} is a weakness (score {pillar.score:.0f})" + (f": {detail}." if detail else "."))
    fair = valuation.fair_value
    if fair and fair.upside_pct is not None and fair.reliable:
        if fair.upside_pct >= 0.10:
            bull.append(f"Trades {fmt.pct(abs(fair.margin_of_safety))} below the estimated fair value of "
                        f"{fmt.price(fair.base, fair.currency)}.")
        elif fair.upside_pct <= -0.10:
            bear.append(f"Trades {fmt.pct(abs(fair.margin_of_safety))} above the estimated fair value of "
                        f"{fmt.price(fair.base, fair.currency)}: good news is already in the price.")
    revision = facts.get("eps_revision_90d")
    if revision is not None and revision >= 0.05:
        bull.append(f"Analysts raised earnings estimates by {fmt.pct(revision)} in the last 90 days.")
    forward = facts.get("eps_growth_fwd")
    if forward is not None and forward >= 0.15:
        bull.append(f"Consensus expects earnings to grow {fmt.pct(forward)} next year.")
    elif forward is not None and forward < 0:
        bear.append(f"Consensus expects earnings to fall {fmt.pct(abs(forward))} next year.")
    for flag in flags:
        if flag.severity in ("critical", "warning") and len(bear) < 6:
            bear.append(f"{flag.title}: {flag.evidence}." if flag.evidence else flag.title + ".")
    if facts.template == "cyclical":
        bear.append("Earnings follow commodity prices: today's margins are not a promise about the next cycle.")

    best = ranked[0] if ranked else None
    worst = ranked[-1] if len(ranked) > 1 else None
    critical = [fl for fl in flags if fl.severity == "critical"]
    parts = [f"{company.profile.name} scores {score:.0f}/100 (grade {grade}) on the "
             f"{facts.template_label.lower()} template."]
    if best and worst:
        parts.append(f"Its strongest pillar is {best.name.lower()} ({best.score:.0f}) and its weakest is "
                     f"{worst.name.lower()} ({worst.score:.0f}).")
    if critical:
        parts.append("Critical flags: " + "; ".join(fl.title.lower() for fl in critical) + ".")
    parts.append(f"That is {'above' if score > gate else 'not above'} the {gate:.0f}-point bar for a technical "
                 f"trade plan.")
    return strengths, weaknesses, bull[:6], bear[:6], " ".join(parts)


# ------------------------------------------------------------------------------- figures and history
def _key_figures(facts: Facts) -> list[Metric]:
    financial = facts.template in ("bank", "insurer")
    ids = ["revenue_ttm", "net_income_ttm",
           "ffo_ttm" if facts.template == "reit" else ("pretax_income_ttm" if financial else "fcf_ttm"),
           "roe" if financial else "operating_margin",
           "roa" if financial else "roic",
           "equity_to_assets" if financial else "net_debt_to_ebitda",
           "revenue_growth_fy", "eps_ttm_trade", "dividend_yield", "market_cap"]
    return [facts.fact(i).to_metric() for i in ids if i in facts]


def _history(facts: Facts) -> FinancialHistory:
    def rows(table: dict, label_fn) -> list[PeriodRow]:
        revenue = table.get("revenue")
        if revenue is None or not len(revenue):
            return []
        out = []
        for date in revenue.index:
            def at(key: str) -> Optional[float]:
                series = table.get(key)
                if series is None or date not in series.index:
                    return None
                value = series.loc[date]
                return None if value != value else float(value)      # NaN -> None
            sales, gross, operating, net = at("revenue"), at("gross_profit"), at("operating_income"), at("net_income")
            margin = lambda part: part / sales if (part is not None and sales and sales > 0) else None   # noqa: E731
            out.append(PeriodRow(
                label=label_fn(date), end_date=date.date(), revenue=sales, gross_profit=gross,
                operating_income=operating, net_income=net, eps_diluted=at("eps"), ebitda=at("ebitda"),
                operating_cash_flow=at("ocf"), free_cash_flow=at("fcf"), shares_diluted=at("shares_diluted"),
                total_debt=at("total_debt"), cash=at("cash"), equity=at("equity"),
                gross_margin=margin(gross), operating_margin=margin(operating), net_margin=margin(net)))
        return out

    annual = rows(facts.annual, lambda d: f"FY{d.year}")
    quarterly = rows(facts.quarterly, lambda d: f"Q{(d.month - 1) // 3 + 1} {d.year}")
    get = facts.get
    sales = get("revenue_ttm")
    margin = lambda part: part / sales if (part is not None and sales and sales > 0) else None   # noqa: E731
    ttm = PeriodRow(label="TTM" if "quarters" in facts.ttm_basis or "trailing" in facts.ttm_basis else "Latest FY",
                    revenue=sales, gross_profit=get("gross_profit_ttm"), operating_income=get("ebit_ttm"),
                    net_income=get("net_income_ttm"), eps_diluted=get("eps_ttm"), ebitda=get("ebitda_ttm"),
                    operating_cash_flow=get("ocf_ttm"), free_cash_flow=get("fcf_ttm"), total_debt=get("total_debt"),
                    cash=get("cash"), equity=get("equity_common"), gross_margin=margin(get("gross_profit_ttm")),
                    operating_margin=margin(get("ebit_ttm")), net_margin=margin(get("net_income_ttm")))
    return FinancialHistory(currency=facts.financial_currency, annual=annual, quarterly=quarterly, ttm=ttm,
                            ttm_basis=facts.ttm_basis)


def _confidence(company: CompanyData, facts: Facts, coverage: float) -> float:
    value = 100.0 * coverage
    age = facts.get("statement_age_days")
    if age is not None:
        value -= 25.0 if age > 400 else (10.0 if age > 200 else 0.0)
    years = len(facts.annual.get("revenue", []))
    if years < 3:
        value -= 10.0
    if not company.same_currency and not company.fx_fin_to_trade:
        value -= 20.0
    value -= 8.0 * sum(1 for name in company.errors if name.startswith(("income", "balance", "cashflow")))
    if (facts.get("analyst_count") or 0) < 3:
        value -= 5.0
    if company.profile.is_foreign_issuer:
        value -= 5.0
    return round(clamp(value, 0.0, 100.0), 1)


# ============================================================================================== main
def score_fundamentals(company: CompanyData, facts: Facts, valuation: ValuationReport, *,
                       gate_threshold: float = 70.0) -> FundamentalReport:
    template = facts.template
    weights = PILLAR_WEIGHTS[template]
    plan = PLANS[template]
    pillars: list[Pillar] = []
    for pillar_id in PILLAR_ORDER:
        if pillar_id == "valuation":
            pillars.append(_valuation_pillar(valuation, weights["valuation"]))
        else:
            pillars.append(_pillar(pillar_id, plan[pillar_id], weights[pillar_id], facts))

    usable = [p for p in pillars if p.sufficient and p.score is not None]
    total_weight = sum(p.weight for p in usable)
    for pillar in pillars:
        pillar.effective_weight = round(100.0 * pillar.weight / total_weight, 2) if (pillar in usable and total_weight) else 0.0
    base = sum(p.score * p.weight for p in usable) / total_weight if total_weight else 0.0
    coverage = sum(p.weight * (p.coverage if p.sufficient else min(p.coverage, MIN_PILLAR_COVERAGE)) for p in pillars) / 100.0

    flags = _flags(company, facts, coverage) + list(valuation.flags)
    penalty = min(sum(fl.penalty for fl in flags), MAX_TOTAL_PENALTY)
    caps = [fl.cap for fl in flags if fl.cap is not None]
    score = clamp(base - penalty, 0.0, min(caps) if caps else 100.0)
    score = round(score, 1)
    grade = grade_for(score)
    severity_rank = {"critical": 0, "warning": 1, "info": 2}
    flags.sort(key=lambda fl: (severity_rank[fl.severity], -(fl.penalty or 0.0)))

    strengths, weaknesses, bull, bear, summary = _narrative(company, facts, pillars, flags, valuation, score, grade,
                                                           gate_threshold)
    notes = list(facts.notes)
    insufficient = [p.name for p in pillars if not p.sufficient]
    if insufficient:
        notes.append("Not scored for lack of data (weight redistributed): " + ", ".join(insufficient) + ".")
    if penalty or caps:
        detail = []
        if penalty:
            detail.append(f"{penalty:.0f} points deducted for red flags")
        if caps and base - penalty > min(caps):
            detail.append(f"score capped at {min(caps):.0f}")
        if detail:
            notes.append(f"Pillars alone give {base:.1f}; " + " and ".join(detail) + ".")

    return FundamentalReport(
        template=template, template_label=facts.template_label, overlays=list(facts.overlays), score=score,
        base_score=round(base, 1), grade=grade, gate_threshold=gate_threshold, passed_gate=score > gate_threshold,
        confidence=_confidence(company, facts, coverage), coverage=round(coverage, 3), pillars=pillars,
        composites=list(facts.composites), flags=flags, strengths=strengths, weaknesses=weaknesses,
        bull_case=bull, bear_case=bear, summary=summary, key_figures=_key_figures(facts), history=_history(facts),
        notes=notes)
