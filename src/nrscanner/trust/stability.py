"""How firm is the score? Re-run it under ordinary noise and see whether the pass / fail answer survives.

A score of 70.1 "passes" and 69.9 "fails", yet the valuation pillar moves with the share price every
day and the pillar weights are a judgement. So the score is reported as a range:

* the share price one typical month higher and lower (the stock's own volatility);
* each of the seven pillar weights a quarter heavier and a quarter lighter.

If the pass mark lies inside that range the result is *borderline*, whichever side today's number fell.
A third re-run strips out every analyst forecast: a pass that exists only on forecasts is flagged.

Pure: everything is recomputed from the inputs of the original scan.
"""

from __future__ import annotations

import dataclasses
import math
from typing import Optional, Sequence

import numpy as np

from nrscanner.core import clamp
from nrscanner.datatypes import CompanyData, IndustrySnapshot, MarketContext
from nrscanner.facts import Facts
from nrscanner.fundamentals import build_facts, score_fundamentals
from nrscanner.fundamentals.scoring import MAX_TOTAL_PENALTY
from nrscanner.models import FundamentalReport, ScoreRange
from nrscanner.valuation import evaluate

MOVE_MIN, MOVE_MAX, MOVE_DEFAULT = 0.04, 0.20, 0.08
WEIGHT_SHIFT = 0.25                     # each pillar weight is tried 25% heavier and 25% lighter
FORECAST_MARGIN = 2.0                   # points below the gate before a pass is called forecast-dependent
PRICE_INFO_KEYS = ("currentPrice", "regularMarketPrice", "marketCap")
FORECAST_INFO_KEYS = (
    "forwardPE", "forwardEps", "epsForward", "epsCurrentYear", "priceEpsCurrentYear", "pegRatio", "trailingPegRatio",
    "targetMeanPrice", "targetMedianPrice", "targetHighPrice", "targetLowPrice", "recommendationMean",
    "recommendationKey", "numberOfAnalystOpinions", "averageAnalystRating",
)
FORECAST_FRAMES = ("earnings_estimate", "revenue_estimate", "eps_trend", "eps_revisions", "growth_estimates",
                   "earnings_history", "recommendations", "upgrades_downgrades")


def typical_monthly_move(company: CompanyData) -> float:
    """One standard deviation of a month's price change for this stock, from the last year of daily bars."""
    closes = company.prices["Close"].tail(253) if len(company.prices) else []
    if len(closes) < 60:
        return MOVE_DEFAULT
    returns = np.diff(np.log(np.asarray(closes, dtype=float)))
    sigma = float(np.std(returns, ddof=1)) * math.sqrt(21.0)
    return clamp(sigma, MOVE_MIN, MOVE_MAX) if math.isfinite(sigma) else MOVE_DEFAULT


def repriced(company: CompanyData, factor: float) -> CompanyData:
    """The same company with its share price (and so its market value) multiplied by ``factor``."""
    info = dict(company.info)
    for key in PRICE_INFO_KEYS:
        value = info.get(key)
        if isinstance(value, (int, float)):
            info[key] = value * factor
    cap, enterprise = company.info.get("marketCap"), company.info.get("enterpriseValue")
    if isinstance(cap, (int, float)) and isinstance(enterprise, (int, float)):
        info["enterpriseValue"] = enterprise + cap * (factor - 1.0)
    return dataclasses.replace(company, info=info)


def without_forecasts(company: CompanyData) -> CompanyData:
    """The same company with every analyst estimate, rating and price target removed."""
    info = {k: v for k, v in company.info.items() if k not in FORECAST_INFO_KEYS}
    return dataclasses.replace(company, info=info, price_targets={}, **{name: None for name in FORECAST_FRAMES})


def rescore_with_weights(fundamental: FundamentalReport, weights: dict[str, float]) -> float:
    """The final score recomputed from the pillar scores with different pillar weights
    (same penalties, same caps). With the original weights it reproduces ``fundamental.score``."""
    usable = [p for p in fundamental.pillars if p.sufficient and p.score is not None]
    total = sum(weights.get(p.id, p.weight) for p in usable)
    if total <= 0:
        return fundamental.score
    base = sum(p.score * weights.get(p.id, p.weight) for p in usable) / total
    penalty = min(sum(flag.penalty for flag in fundamental.flags), MAX_TOTAL_PENALTY)
    caps = [flag.cap for flag in fundamental.flags if flag.cap is not None]
    return round(clamp(base - penalty, 0.0, min(caps) if caps else 100.0), 1)


def _rerun(company: CompanyData, market: MarketContext, industry: Optional[IndustrySnapshot],
           peer_facts: Sequence[Facts], gate: float) -> Optional[float]:
    try:
        facts = build_facts(company, market)
        valuation = evaluate(company, facts, market, industry=industry, peer_facts=peer_facts)
        return score_fundamentals(company, facts, valuation, gate_threshold=gate).score
    except Exception:  # noqa: BLE001 - a variant that cannot be scored simply does not widen the range
        return None


def assess_stability(company: CompanyData, fundamental: FundamentalReport, market: MarketContext, *,
                     industry: Optional[IndustrySnapshot] = None, peer_facts: Sequence[Facts] = (),
                     gate: float = 70.0) -> ScoreRange:
    score = fundamental.score
    move = typical_monthly_move(company)
    down = _rerun(repriced(company, 1.0 - move), market, industry, peer_facts, gate)
    up = _rerun(repriced(company, 1.0 + move), market, industry, peer_facts, gate)
    reported = _rerun(without_forecasts(company), market, industry, peer_facts, gate)

    weighted: list[float] = []
    for pillar in fundamental.pillars:
        if not (pillar.sufficient and pillar.score is not None):
            continue
        for factor in (1.0 - WEIGHT_SHIFT, 1.0 + WEIGHT_SHIFT):
            weighted.append(rescore_with_weights(fundamental, {pillar.id: pillar.weight * factor}))

    candidates = [score] + [v for v in (down, up) if v is not None] + weighted
    low, high = min(candidates), max(candidates)
    passed = score > gate
    if low > gate:
        state = "clear_pass"
    elif high <= gate:
        state = "clear_fail"
    else:
        state = "borderline_pass" if passed else "borderline_fail"
    forecast_dependent = bool(passed and reported is not None and reported <= gate - FORECAST_MARGIN)

    drivers: list[str] = []
    pct = f"{move * 100:.0f}%"
    if down is not None and up is not None:
        drivers.append(f"The share price moves about {pct} in an ordinary month. {pct} lower, the score would be "
                       f"{down:.0f}; {pct} higher, {up:.0f} (a cheaper share scores better on price).")
    if weighted:
        drivers.append(f"The score blends seven parts. Weighting any one of them a quarter more or less heavily "
                       f"moves it between {min(weighted):.0f} and {max(weighted):.0f}.")
    if reported is not None:
        tail = (" So the pass rests on forecasts, which are opinions, not results." if forecast_dependent
                else "")
        drivers.append(f"Using only figures the company has already reported, and ignoring analysts' forecasts, "
                       f"the score would be {reported:.0f}.{tail}")

    borderline = state.startswith("borderline")
    show = (lambda v: f"{v:.1f}") if borderline else (lambda v: f"{v:.0f}")
    if state == "clear_pass":
        text = (f"{show(score)} out of 100. Ordinary price swings and reasonable changes to the method keep it between "
                f"{show(low)} and {show(high)}, all above the pass mark of {gate:.0f}. The pass is solid.")
    elif state == "clear_fail":
        text = (f"{show(score)} out of 100. Ordinary price swings and reasonable changes to the method keep it between "
                f"{show(low)} and {show(high)}, all at or below the pass mark of {gate:.0f}. It does not pass either way.")
    else:
        side = "just above" if passed else "just below"
        text = (f"{show(score)} out of 100, {side} the pass mark of {gate:.0f} — but it could as easily be anywhere "
                f"from {show(low)} to {show(high)}. The pass mark sits inside that range, so this is a borderline "
                f"case: a small price move could flip it.")
    return ScoreRange(score=score, low=round(low, 1), high=round(high, 1), gate=gate, state=state,   # type: ignore[arg-type]
                      price_move=round(move, 4), reported_only=reported, forecast_dependent=forecast_dependent,
                      text=text, drivers=drivers)
