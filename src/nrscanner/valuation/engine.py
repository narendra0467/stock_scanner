"""``evaluate``: one company's valuation — four lenses, a fair-value range, and the 0-100 valuation score.

Lenses (each 0-100, higher = cheaper / more attractive):
    absolute   multiples against template-specific curves (a bank's P/E is not a software company's)
    industry   where the company's P/E, P/B and PEG sit inside its industry's distribution
    history    today's multiples against the company's own multi-year median
    intrinsic  upside to the blended fair value from the intrinsic models

The score is their weighted mean over the lenses that have enough data; ``coverage`` says how much of
the weight that was. A cheap-looking company whose sales and estimates are falling is capped and
flagged as a possible value trap.
"""

from __future__ import annotations

from typing import Optional, Sequence

from nrscanner import fmt
from nrscanner.core import clamp, curve_score, median, stdev, weighted_score
from nrscanner.datatypes import CompanyData, IndustrySnapshot, MarketContext
from nrscanner.facts import Facts
from nrscanner.models import (
    AnalystTargets,
    CostOfCapital,
    FairValue,
    Flag,
    MultipleRow,
    ValuationLens,
    ValuationModelResult,
    ValuationReport,
)
from nrscanner.valuation import models
from nrscanner.valuation.multiples import (
    ABS,
    ABS_PLAN,
    ABS_PLAN_UNPROFITABLE,
    DEFS,
    DISPLAY,
    compute_multiples,
    historical_multiples,
    history_stats,
    industry_stats,
    industry_values,
)

LENS_WEIGHTS = {"absolute": 0.30, "industry": 0.20, "history": 0.15, "intrinsic": 0.35}
MIN_LENS_COVERAGE = 0.40
MIN_VALUATION_COVERAGE = 0.45       # one lens alone (e.g. only a sales multiple) is not a valuation
PERCENTILE_CURVE = [(0.0, 96), (0.25, 78), (0.5, 55), (0.75, 32), (1.0, 8)]            # cheaper than peers = better
HISTORY_RATIO_CURVE = [(0.5, 96), (0.75, 80), (1.0, 55), (1.25, 36), (1.6, 16), (2.2, 2)]   # current / own median
UPSIDE_CURVE = [(-0.5, 0), (-0.3, 14), (-0.15, 32), (0.0, 52), (0.15, 70), (0.30, 84), (0.50, 95), (0.80, 100)]
INDUSTRY_PLAN = {"default": [("pe_fwd", 2.0), ("pe_ttm", 1.0), ("pb", 1.0), ("peg", 2.0)],
                 "financial": [("pe_fwd", 2.0), ("pe_ttm", 1.5), ("pb", 2.5)]}
HISTORY_PLAN = {"default": [("pe_ttm", 2.0), ("ev_ebitda", 2.0), ("ps", 1.0), ("pb", 1.0)],
                "financial": [("pe_ttm", 2.0), ("pb", 2.5)],
                "reit": [("p_ffo", 2.5), ("pb", 1.0), ("ev_ebitda", 1.5)]}
# Weight of each intrinsic model in the fair-value blend, by template (renormalised over the models that ran).
BLEND = {
    # Earnings power value (no growth, ever) is shown as the floor but is not blended into a base case
    # for a growing business; it does count for cyclicals, where normalised earnings are the anchor.
    "general":  {"dcf": 0.50, "relative_pe": 0.22, "graham": 0.16, "ddm": 0.12, "epv": 0.0},
    "cyclical": {"dcf": 0.40, "relative_pe": 0.25, "epv": 0.20, "ddm": 0.15},
    "utility":  {"ddm": 0.35, "relative_pe": 0.35, "dcf": 0.30},
    "reit":     {"ffo_multiple": 0.55, "ddm": 0.45},
    "bank":     {"residual_income": 0.50, "relative_pe": 0.30, "ddm": 0.20},
    "insurer":  {"residual_income": 0.50, "relative_pe": 0.35, "ddm": 0.15},
}
OUTLIER_LOW, OUTLIER_HIGH = 0.40, 2.50      # a model this far from the price gets half weight
UNRELIABLE_LOW, UNRELIABLE_HIGH = 0.50, 2.00   # blended fair value outside this multiple of price = models do not fit
UNRELIABLE_MODEL_RANGE = 3.0                # highest model / lowest model above this = models do not fit
UNRELIABLE_WEIGHT_FACTOR = 0.5              # weight of the intrinsic lens when the fair value is unreliable
VALUE_TRAP_CAP = 60.0
MARKET_DOUBT_GAP = -0.06       # price implies 6+ points a year less revenue growth than the forecasts: say why that matters
LABELS = [(80, "Deeply undervalued"), (65, "Undervalued"), (50, "Fairly valued"), (35, "Fully valued"),
          (20, "Expensive"), (0, "Very expensive")]


def label_for(score: Optional[float]) -> str:
    if score is None:
        return "Not rated"
    for floor, text in LABELS:
        if score >= floor:
            return text
    return "Very expensive"


def _show(multiple_id: str, value: Optional[float]) -> str:
    return fmt.by_unit(value, DEFS[multiple_id].unit) if multiple_id in DEFS else fmt.multiple(value)


def evaluate(company: CompanyData, facts: Facts, market: MarketContext, *,
             industry: Optional[IndustrySnapshot] = None,
             peer_facts: Sequence[Facts] = ()) -> ValuationReport:
    template = facts.template
    financial = template in ("bank", "insurer")
    price = facts.get("price")
    notes: list[str] = []
    flags: list[Flag] = []
    if not price or price <= 0:
        return ValuationReport(summary="No share price available, so the company cannot be valued.",
                               notes=["Price missing from the data feed."])
    if not company.same_currency and not company.fx_fin_to_trade:
        notes.append("No exchange rate between the reporting and trading currencies: multiples that mix the two are omitted.")

    current = compute_multiples(facts)
    past = historical_multiples(company, facts)
    peers = [compute_multiples(peer) for peer in peer_facts]
    profitable = (facts.get("eps_ttm_trade") or 0.0) > 0 or (facts.get("eps_est_1y_trade") or 0.0) > 0

    # ---- intrinsic models ------------------------------------------------------------------
    industry_pes = industry_values(industry, "pe_fwd", exclude=company.symbol)
    peer_pes = [p["pe_fwd"] for p in peers if p.get("pe_fwd")]
    dcf_result, reverse = models.dcf(company, facts)
    results: list[ValuationModelResult] = [
        dcf_result, models.residual_income(facts), models.relative_pe(facts, industry_pes, peer_pes),
        models.ffo_multiple(facts), models.ddm(facts), models.graham(facts), models.epv(company, facts),
    ]
    blend = BLEND[template]
    results = [r for r in results if r.id in blend or r.applicable]          # hide models irrelevant to the template
    weights: dict[str, float] = {}
    for result in results:
        if not result.applicable or not result.fair_value or result.fair_value <= 0 or result.id not in blend:
            continue
        weight = blend[result.id]
        ratio = result.fair_value / price
        if ratio < OUTLIER_LOW or ratio > OUTLIER_HIGH:
            weight *= 0.5
            result.notes.append("This model is far from the market price, so it carries half its normal weight.")
        weights[result.id] = weight
    total = sum(weights.values())
    fair: Optional[FairValue] = None
    if total > 0:
        for result in results:
            result.weight = round(weights.get(result.id, 0.0) / total, 3)
        used = [r for r in results if r.weight > 0]
        base = sum(r.fair_value * r.weight for r in used)
        bear = sum((r.low if r.low is not None else r.fair_value * 0.8) * r.weight for r in used)
        bull = sum((r.high if r.high is not None else r.fair_value * 1.2) * r.weight for r in used)
        spread = (stdev([r.fair_value for r in used]) or 0.0) / base if len(used) >= 2 and base > 0 else None
        if len(used) >= 3 and spread is not None and spread < 0.20:
            confidence = "high"
        elif len(used) >= 2 and spread is not None and spread < 0.40:
            confidence = "medium"
        else:
            confidence = "low"
        if spread is not None and spread >= 0.40:
            bear, bull = min(bear, min(r.fair_value for r in used)), max(bull, max(r.fair_value for r in used))
        # Do the models fit this company at all? Far from the market, or disagreeing by more than 3x, means no.
        values = [r.fair_value for r in used]
        model_range = max(values) / min(values) if min(values) > 0 else float("inf")
        ratio = base / price
        reliable = UNRELIABLE_LOW <= ratio <= UNRELIABLE_HIGH and model_range <= UNRELIABLE_MODEL_RANGE
        if not reliable:
            confidence = "very low"
        fair = FairValue(
            currency=facts.currency, price=price, bear=min(bear, base), base=base, bull=max(bull, base),
            upside_pct=base / price - 1.0, margin_of_safety=(base - price) / base, confidence=confidence,
            reliable=reliable,
            note=(f"Blend of {len(used)} model{'s' if len(used) != 1 else ''}: "
                  + ", ".join(f"{r.name.split(' (')[0]} {r.weight * 100:.0f}%" for r in used) + "."
                  + (" The models disagree widely, so the range is wide." if confidence == "low" and len(used) >= 2 else "")
                  + ("" if reliable else
                     f" These models do not fit this company: they put a share at {fmt.price(min(values), facts.currency)} to "
                     f"{fmt.price(max(values), facts.currency)} against a price of {fmt.price(price, facts.currency)}. "
                     "Standard cash-flow and book-value models misjudge fast-growing or unusual businesses, so read this "
                     "as 'the price assumes a lot', not as an estimate of worth. It carries half weight in the score.")))
        if not reliable:
            flags.append(Flag(code="valuation_unreliable", severity="info", title="Fair value is not reliable here",
                              message="The valuation models are too far from the market price, or from each other, to "
                                      "treat their output as an estimate for this company.",
                              evidence=f"Models: {fmt.price(min(values), facts.currency)} to {fmt.price(max(values), facts.currency)}; "
                                       f"price {fmt.price(price, facts.currency)}", pillar="valuation"))
    else:
        notes.append("No intrinsic-value model could run for this company; the score rests on multiples alone.")

    # ---- absolute lens ---------------------------------------------------------------------
    plan = ABS_PLAN[template] if (profitable or financial or template == "reit") else ABS_PLAN_UNPROFITABLE
    if plan is ABS_PLAN_UNPROFITABLE:
        notes.append("The company has no earnings, so it is judged on sales and cash-flow multiples only.")
    justified = models.justified_pb(facts) if financial else None
    pb_ratio = current["pb"] / justified if (current.get("pb") and justified) else None
    absolute_scores: dict[str, tuple[Optional[float], float]] = {}
    for multiple_id, weight, curve_name in plan:
        value = pb_ratio if multiple_id == "pb_vs_justified" else current.get(multiple_id)
        absolute_scores[multiple_id] = (curve_score(value, ABS[curve_name]), weight)
    absolute_score, absolute_coverage = weighted_score(absolute_scores.values())

    # ---- industry lens ---------------------------------------------------------------------
    industry_rows: dict[str, tuple[Optional[float], Optional[float]]] = {}
    industry_scores = []
    for multiple_id, weight in INDUSTRY_PLAN["financial" if financial else "default"]:
        values = industry_values(industry, multiple_id, exclude=company.symbol)
        middle, percentile = industry_stats(current.get(multiple_id), values)
        industry_rows[multiple_id] = (middle, percentile)
        industry_scores.append((curve_score(percentile, PERCENTILE_CURVE), weight))
    industry_score, industry_coverage = weighted_score(industry_scores)

    # ---- history lens ----------------------------------------------------------------------
    history_rows: dict[str, tuple[Optional[float], Optional[float]]] = {}
    history_scores = []
    history_plan = HISTORY_PLAN["financial" if financial else ("reit" if template == "reit" else "default")]
    for multiple_id, weight in history_plan:
        middle, percentile = history_stats(current.get(multiple_id), past.get(multiple_id, []))
        history_rows[multiple_id] = (middle, percentile)
        ratio = current[multiple_id] / middle if (current.get(multiple_id) and middle) else None
        history_scores.append((curve_score(ratio, HISTORY_RATIO_CURVE), weight))
    history_score, history_coverage = weighted_score(history_scores)

    # ---- intrinsic lens --------------------------------------------------------------------
    intrinsic_score = curve_score(fair.upside_pct, UPSIDE_CURVE) if fair else None
    intrinsic_coverage = 1.0 if fair else 0.0

    lens_data = [
        ("absolute", "Absolute (multiples vs what is normal for this kind of business)", absolute_score, absolute_coverage),
        ("industry", f"Relative to industry ({industry.industry_name if industry and industry.industry_name else 'peers'})",
         industry_score, industry_coverage),
        ("history", "Relative to its own history", history_score, history_coverage),
        ("intrinsic", "Intrinsic value (upside to blended fair value)", intrinsic_score, intrinsic_coverage),
    ]
    lenses: list[ValuationLens] = []
    scored = []
    for lens_id, lens_name, lens_score, lens_coverage in lens_data:
        usable = lens_score is not None and lens_coverage >= MIN_LENS_COVERAGE
        weight = LENS_WEIGHTS[lens_id]
        if lens_id == "intrinsic" and fair is not None and not fair.reliable:
            weight *= UNRELIABLE_WEIGHT_FACTOR                   # evidence we do not trust counts for less
        lenses.append(ValuationLens(id=lens_id, name=lens_name, score=lens_score if usable else None,
                                    weight=weight, coverage=round(lens_coverage, 3),
                                    summary=_lens_summary(lens_id, lens_score if usable else None, fair, industry)))
        scored.append((lens_score if usable else None, weight))
    score, coverage = weighted_score(scored)
    if score is not None and coverage < MIN_VALUATION_COVERAGE:
        notes.append(f"Only {coverage * 100:.0f}% of the valuation evidence is available (needs "
                     f"{MIN_VALUATION_COVERAGE * 100:.0f}%), so no valuation score is given.")
        score = None

    # ---- guards ----------------------------------------------------------------------------
    growth, revision, forward = facts.get("revenue_growth_fy"), facts.get("eps_revision_90d"), facts.get("eps_growth_fwd")
    shrinking = growth is not None and growth < -0.05
    deteriorating = (revision is not None and revision < -0.03) or (forward is not None and forward < 0)
    if score is not None and score >= 65 and shrinking and deteriorating:
        flags.append(Flag(code="value_trap", severity="warning", title="Possible value trap",
                          message="The shares look cheap, but sales are shrinking and earnings expectations are "
                                  "falling: cheap can stay cheap. The valuation score is capped.",
                          evidence=f"Revenue {growth * 100:+.1f}% last year", pillar="valuation"))
        score = min(score, VALUE_TRAP_CAP)
    if reverse is not None and reverse.assessment == "extreme":
        flags.append(Flag(code="priced_for_perfection", severity="info", title="Priced for perfection",
                          message="The share price already assumes growth well beyond the base case.",
                          evidence=reverse.interpretation, pillar="valuation"))
    if reverse is not None and reverse.reference_growth is not None and (
            (reverse.implied_growth is not None and reverse.implied_growth - reverse.reference_growth <= MARKET_DOUBT_GAP)
            or (reverse.implied_growth is None and reverse.assessment == "undemanding")):
        implied = (f"sales grow only about {fmt.pct(reverse.implied_growth)} a year"
                   if reverse.implied_growth is not None and reverse.implied_growth >= 0.005
                   else "sales stall or shrink" if reverse.implied_growth is None or reverse.implied_growth > -0.005
                   else f"sales shrink about {fmt.pct(-reverse.implied_growth)} a year")
        flags.append(Flag(code="market_doubts", severity="warning", title="The market expects far less than the forecasts",
                          message=f"Today's price only makes sense if {implied}, while the forecasts we use assume about "
                                  f"{fmt.pct(reverse.reference_growth)}. A gap this wide usually means investors fear "
                                  "something the accounts do not show yet (a new competitor, a change in technology, a "
                                  "legal or accounting problem). Cheap shares can stay cheap: find out what the market is "
                                  "worried about before buying.",
                          evidence=reverse.interpretation, pillar="valuation"))

    # ---- table -----------------------------------------------------------------------------
    rows: list[MultipleRow] = []
    if financial and pb_ratio is not None:
        item_score, weight = absolute_scores.get("pb_vs_justified", (None, 0.0))
        rows.append(MultipleRow(
            id="pb_vs_justified", name="P/B vs ROE-justified P/B", value=pb_ratio, display=fmt.multiple(pb_ratio, 2),
            formula="Actual price-to-book / the price-to-book its return on equity justifies", period="latest",
            score=item_score, weight=weight,
            interpretation=(f"Trades at {current['pb']:.2f}x book; its returns justify about {justified:.2f}x.")))
    for multiple_id in DISPLAY[template]:
        definition = DEFS[multiple_id]
        value = current.get(multiple_id)
        item_score, weight = absolute_scores.get(multiple_id, (None, 0.0))
        industry_median, industry_percentile = industry_rows.get(multiple_id, (None, None))
        if multiple_id in ("pe_ttm", "pe_fwd", "pb", "peg") and multiple_id not in industry_rows:
            industry_median, industry_percentile = industry_stats(
                value, industry_values(industry, multiple_id, exclude=company.symbol))
        history_median, history_percentile = history_rows.get(multiple_id, (None, None))
        if multiple_id in past and multiple_id not in history_rows:
            history_median, history_percentile = history_stats(value, past[multiple_id])
        peer_values = [p[multiple_id] for p in peers if p.get(multiple_id) is not None]
        rows.append(MultipleRow(
            id=multiple_id, name=definition.name, value=value, display=_show(multiple_id, value),
            formula=definition.formula, period="latest", lower_is_cheaper=definition.lower_is_cheaper,
            industry_median=industry_median, industry_percentile=industry_percentile,
            peer_median=median(peer_values) if peer_values else None,
            history_median=history_median, history_percentile=history_percentile,
            score=item_score, weight=weight,
            interpretation=_row_text(definition.lower_is_cheaper, value, industry_median, history_median, multiple_id),
            reason=None if value is not None else _missing_reason(multiple_id, facts)))

    # ---- supporting blocks -----------------------------------------------------------------
    get = facts.get
    capital = CostOfCapital(
        risk_free=get("risk_free"), risk_free_source=facts.fact("risk_free").formula,
        equity_risk_premium=get("equity_risk_premium"), beta_raw=get("beta_raw"), beta_used=get("beta_used"),
        cost_of_equity=get("cost_of_equity"), cost_of_debt_pre_tax=get("cost_of_debt"), tax_rate=get("tax_rate"),
        weight_equity=get("weight_equity"), weight_debt=get("weight_debt"), wacc=get("wacc"),
        notes=[n for n in (facts.fact("beta_used").formula, facts.fact("wacc").reason) if n])
    targets = None
    target_mean = get("analyst_target_mean")
    if target_mean:
        raw = company.price_targets or {}
        targets = AnalystTargets(
            currency=facts.currency, mean=target_mean, median=raw.get("median"), low=raw.get("low"), high=raw.get("high"),
            analysts=int(get("analyst_count")) if get("analyst_count") else None, upside_pct=target_mean / price - 1.0,
            recommendation=company.info.get("recommendationKey"), recommendation_mean=company.info_num("recommendationMean"))

    label = label_for(score)
    if score is None:
        summary = "Not enough data to judge the valuation."
    else:
        parts = [f"{label} (valuation score {score:.0f})."]
        if fair and fair.reliable:
            direction = "below" if fair.upside_pct >= 0 else "above"
            # "X% above / below fair value" is measured from the fair value (price / fair value - 1),
            # which is not the same number as the upside (fair value / price - 1).
            parts.append(f"At {fmt.price(price, facts.currency)} the shares trade {fmt.pct(abs(fair.margin_of_safety))} "
                         f"{direction} a blended fair value of {fmt.price(fair.base, facts.currency)} "
                         f"(range {fmt.price(fair.bear, facts.currency)} - {fmt.price(fair.bull, facts.currency)}).")
        elif fair:
            parts.append("Our intrinsic-value models do not fit this company well enough to quote a fair value; the "
                         "judgement rests mainly on its multiples.")
        if reverse and reverse.interpretation:
            parts.append(reverse.interpretation)
        summary = " ".join(parts)

    return ValuationReport(score=None if score is None else round(score, 1), label=label, coverage=round(coverage, 3),
                           summary=summary, lenses=lenses, multiples=rows, models=results, fair_value=fair,
                           cost_of_capital=capital, reverse_dcf=reverse, analyst_targets=targets, flags=flags, notes=notes)


def _lens_summary(lens_id: str, score: Optional[float], fair: Optional[FairValue],
                  industry: Optional[IndustrySnapshot]) -> str:
    if score is None:
        return {"absolute": "Too few meaningful multiples.",
                "industry": "Too few comparable companies with data.",
                "history": "Fewer than three years of usable history.",
                "intrinsic": "No intrinsic-value model could run."}[lens_id]
    word = "cheap" if score >= 65 else ("expensive" if score < 40 else "about fair")
    if lens_id == "absolute":
        return f"On absolute multiples the shares look {word}."
    if lens_id == "industry":
        count = len(industry.quotes) if industry is not None else 0
        return f"Against {count} industry peers the shares look {word}."
    if lens_id == "history":
        return f"Against its own recent history the shares look {word}."
    return (f"Blended fair value implies {fmt.pct(fair.upside_pct, signed=True)}." if fair and fair.upside_pct is not None
            else f"Intrinsic models say {word}.")


def _row_text(lower_is_cheaper: bool, value: Optional[float], industry_median: Optional[float],
              history_median: Optional[float], multiple_id: str) -> Optional[str]:
    if value is None:
        return None
    bits = []
    for label, reference in (("industry median", industry_median), ("its own median", history_median)):
        if reference:
            gap = value / reference - 1.0
            if abs(gap) < 0.05:
                bits.append(f"in line with {label} ({_show(multiple_id, reference)})")
            else:
                cheaper = (gap < 0) == lower_is_cheaper
                bits.append(f"{fmt.pct(abs(gap), 0)} {'below' if gap < 0 else 'above'} {label} "
                            f"({_show(multiple_id, reference)}) — {'cheaper' if cheaper else 'dearer'}")
    return "; ".join(bits).capitalize() + "." if bits else None


def _missing_reason(multiple_id: str, facts: Facts) -> str:
    if multiple_id in ("pe_ttm", "earnings_yield_spread") and (facts.get("eps_ttm_trade") or 0.0) <= 0:
        return "no positive trailing earnings"
    if multiple_id in ("pe_fwd", "peg"):
        if not facts.has("eps_est_1y_trade") and not facts.has("eps_est_0y_trade"):
            return "no analyst earnings estimates"
        return "no positive expected earnings or growth"
    if multiple_id.startswith("ev_"):
        if facts.template in ("bank", "insurer"):
            return "enterprise value is not meaningful for financial companies"
        return "EBITDA / EBIT is negative or not reported"
    if multiple_id in ("pb", "ptbv"):
        return "book value is negative or not reported"
    if multiple_id == "fcf_yield":
        return "free cash flow not reported"
    if multiple_id in ("dividend_yield_spread",):
        return "no dividend"
    return "not available"
