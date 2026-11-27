"""A second opinion: what professional analysts think, set next to the scanner's own answer.

The scanner is one opinion built from one method. Showing where it agrees and disagrees with the
people paid to follow the company lets a reader see when it is out on its own. Pure.
"""

from __future__ import annotations

from typing import Optional

from nrscanner import fmt
from nrscanner.models import FundamentalReport, SecondOpinion, ValuationReport
from nrscanner.report.plain import QUESTIONS

MIN_ANALYSTS = 3
BUY_MAX, HOLD_MAX = 2.2, 3.2            # mean recommendation: 1 = strong buy ... 5 = sell
CAVEAT = ("Analysts' price targets have a history of running optimistic, so read them as a view, not a forecast.")


def _analyst_view(rating_mean: Optional[float], key: Optional[str], upside: Optional[float]) -> Optional[str]:
    if rating_mean is not None:
        return "buy" if rating_mean <= BUY_MAX else ("hold" if rating_mean <= HOLD_MAX else "sell")
    key = (key or "").lower()
    if key in ("strong_buy", "buy", "outperform"):
        return "buy"
    if key in ("hold", "neutral"):
        return "hold"
    if key in ("sell", "strong_sell", "underperform"):
        return "sell"
    if upside is not None:
        return "buy" if upside >= 0.15 else ("sell" if upside <= -0.05 else "hold")
    return None


def second_opinion(symbol: str, currency: str, fundamental: FundamentalReport,
                   valuation: ValuationReport, *, borderline: bool = False) -> SecondOpinion:
    targets = valuation.analyst_targets
    analysts = targets.analysts if targets else None
    if targets is None or not analysts or analysts < MIN_ANALYSTS:
        return SecondOpinion(available=False, stance="none", analysts=analysts,
                             text=("Fewer than three professional analysts follow this company, so there is no "
                                   "second opinion to compare ours with. That also means fewer people are checking "
                                   "the company's numbers."))
    view = _analyst_view(targets.recommendation_mean, targets.recommendation, targets.upside_pct)
    target = (f" On average they expect about {fmt.price(targets.mean, currency)} within a year "
              f"({fmt.pct(abs(targets.upside_pct), 0)} {'above' if targets.upside_pct >= 0 else 'below'} today's price)."
              if targets.mean and targets.upside_pct is not None else "")
    rated = {"buy": "rate it a buy", "hold": "rate it a hold (neither buy nor sell)", "sell": "lean towards sell"}.get(view or "", "")
    lead = f"{analysts} professional analysts follow {symbol}" + (f" and on average {rated}." if rated else ".") + target

    ours_positive = fundamental.passed_gate
    weakest = min((p for p in fundamental.pillars if p.sufficient and p.score is not None),
                  key=lambda p: p.score, default=None)
    weak_point = f' — its weakest point is "{QUESTIONS.get(weakest.id, weakest.name)}"' if weakest else ""
    if view is None:
        stance, verdict = "none", "They have not published a clear rating, so there is nothing to compare ours with."
    elif ours_positive and view == "buy":
        stance, verdict = "agree", "That agrees with our view that this is a good business."
    elif not ours_positive and view == "sell":
        stance, verdict = "agree", "That agrees with our view: it does not pass our quality check."
    elif not ours_positive and view == "buy" and borderline:
        stance = "mixed"
        verdict = (f"We are more cautious: it falls just short of our pass mark{weak_point}. The gap between their "
                   "view and ours is small.")
    elif not ours_positive and view == "buy":
        stance = "disagree"
        verdict = (f"We disagree: it does not pass our quality check{weak_point}. Analysts judge where a business may "
                   "be in a few years; our score judges what it has already delivered. This is a genuine difference "
                   "of opinion, not proof that either side is right.")
    elif ours_positive and view == "sell":
        stance = "disagree"
        verdict = ("We disagree: it passes our quality check on its reported results. When the people who follow a "
                   "company closely are negative, they may know something the accounts do not show yet — be careful.")
    elif ours_positive:
        stance, verdict = "mixed", "We are more positive than they are: it passes our quality check."
    else:
        stance, verdict = "mixed", "We are more cautious than they are: it does not pass our quality check."
    return SecondOpinion(available=True, stance=stance, analysts=analysts, target=targets.mean,    # type: ignore[arg-type]
                         upside_pct=targets.upside_pct, rating=view, text=f"{lead} {verdict} {CAVEAT}")
