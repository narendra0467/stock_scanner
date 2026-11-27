"""The trust layer: how much weight a scan can bear, and why.

A score is only worth acting on if (1) the numbers under it are right, (2) the answer would not flip on
a small change, (3) the reader can see where it stands against other opinions, and (4) the method has a
record. ``assess`` answers the first three for one company; the track record (``ledger``) answers the
fourth over time. None of it changes the score: it says how far the score can be relied on, and it can
withhold a buy answer when the data fails a critical check.

    official = EdgarClient.for_provider(provider).load(company)        # network, cached, never raises
    report   = assess(company, facts, fundamental, valuation, market, official=official, ...)   # pure
"""

from __future__ import annotations

from typing import Optional, Sequence

from nrscanner.datatypes import CompanyData, IndustrySnapshot, MarketContext
from nrscanner.facts import Facts
from nrscanner.fundamentals.statements import Statements
from nrscanner.models import FundamentalReport, TrustCheck, TrustPoint, TrustReport, ValuationReport
from nrscanner.report.plain import EVIDENCE
from nrscanner.trust.checks import internal_checks, official_checks
from nrscanner.trust.edgar import EdgarClient, OfficialFacts
from nrscanner.trust.ledger import Ledger, history_text, review
from nrscanner.trust.opinion import second_opinion
from nrscanner.trust.stability import assess_stability

__all__ = ["assess", "EdgarClient", "OfficialFacts", "Ledger", "review", "history_text", "METHOD_EVIDENCE"]

HIGH_CONFIDENCE, LOW_CONFIDENCE = 80.0, 55.0
LABELS = {"high": "High", "medium": "Medium", "low": "Low", "blocked": "Do not rely on this"}

METHOD_EVIDENCE = EVIDENCE      # what has, and has not, been tested about the method itself


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def assess(company: CompanyData, facts: Facts, fundamental: FundamentalReport, valuation: ValuationReport,
           market: MarketContext, *, industry: Optional[IndustrySnapshot] = None, peer_facts: Sequence[Facts] = (),
           official: Optional[OfficialFacts] = None, gate: float = 70.0) -> TrustReport:
    st = Statements(company)
    official_rows, source = official_checks(company, st, official, facts.template)
    checks: list[TrustCheck] = official_rows + internal_checks(company, st, facts, fundamental.coverage)
    ran = [c for c in checks if c.status != "skip"]
    passed = [c for c in ran if c.status == "pass"]
    warned = [c for c in ran if c.status == "warn"]
    failed = [c for c in ran if c.status == "fail"]
    critical = [c for c in failed if c.critical]

    score_range = assess_stability(company, fundamental, market, industry=industry, peer_facts=peer_facts, gate=gate)
    borderline = score_range.state.startswith("borderline")
    opinion = second_opinion(company.symbol, company.profile.currency, fundamental, valuation, borderline=borderline)

    # ---- 1. are the numbers right?
    tally = f"{len(passed)} of {_plural(len(ran), 'check')} passed"
    notes = ""
    if warned or failed:
        named = "; ".join(c.title.lower() for c in (failed + warned)[:3])
        notes = f" To note: {named}."
    if critical:
        data = TrustPoint(id="data", question="Are the numbers right?", answer="No — the data failed a basic check",
                          tone="negative", text=f"{critical[0].title}. {critical[0].detail}")
    elif failed:
        data = TrustPoint(id="data", question="Are the numbers right?", answer="Not entirely — a check failed",
                          tone="negative", text=f"{tally}. {failed[0].title}: {failed[0].detail}")
    elif source.available:
        filed = f" filed on {_long(source.filed)}" if source.filed else ""
        form = {"10-K": "annual report (10-K)", "40-F": "annual report (40-F)", "20-F": "annual report (20-F)"}.get(
            (source.form or "").replace("/A", ""), "report")
        data = TrustPoint(
            id="data", question="Are the numbers right?",
            answer="Yes — they match the company's official filings" if not warned else "Mostly — they match the official filings, with a point to note",
            tone="positive" if len(warned) <= 1 else "neutral",
            text=(f"{tally}. The key figures were compared with the {form} the company{filed} with the US regulator "
                  f"(the SEC).{notes}"))
    else:
        data = TrustPoint(
            id="data", question="Are the numbers right?", answer="Probably — but nothing independent confirms them",
            tone="neutral",
            text=(f"{tally}, so the figures are consistent with each other. They could not be compared with official "
                  f"filings: {source.reason or 'no filings were found'}. Everything here rests on one source, Yahoo Finance.{notes}"))

    # ---- 2. is the answer firm?
    if borderline:
        firm = TrustPoint(id="score", question="Is the answer firm?", answer="No — the score is on the pass mark",
                          tone="neutral", text=score_range.text)
    elif score_range.forecast_dependent:
        firm = TrustPoint(id="score", question="Is the answer firm?", answer="Only if the forecasts come true",
                          tone="neutral",
                          text=(f"{score_range.text} But on reported results alone the score would be "
                                f"{score_range.reported_only:.0f}: the pass depends on analysts' forecasts."))
    else:
        firm = TrustPoint(id="score", question="Is the answer firm?", answer="Yes — it would not flip on a small change",
                          tone="positive", text=score_range.text)

    # ---- 3. do the professionals agree?
    answer, tone = {"agree": ("Yes", "positive"), "disagree": ("No — they see it differently", "neutral"),
                    "mixed": ("Partly", "neutral")}.get(opinion.stance, ("No second opinion available", "neutral"))
    pros = TrustPoint(id="opinion", question="Do the professionals agree?", answer=answer, tone=tone, text=opinion.text)   # type: ignore[arg-type]

    # ---- 4. has the method proved itself?  (the engine replaces the text with the live track record)
    record = TrustPoint(id="record", question="Has this scanner proved itself?", answer="Not yet", tone="neutral",
                        text=METHOD_EVIDENCE[1])

    # ---- overall
    reasons: list[str] = []
    if not source.available:
        reasons.append("the figures could not be checked against official filings")
    if borderline:
        reasons.append("the score sits on the pass mark")
    if score_range.forecast_dependent:
        reasons.append("the pass depends on analysts' forecasts")
    if len(warned) > 1:
        reasons.append(f"{len(warned)} checks raised a point to note")
    if fundamental.confidence < HIGH_CONFIDENCE:
        reasons.append("some of the data the score needs is missing or old")

    blocking_reason = None
    if critical:
        level = "blocked"
        blocking_reason = f"{critical[0].title}. {critical[0].detail}"
        headline = ("Do not act on this report. The data failed a basic check, so the score and any prices below "
                    "may be built on wrong numbers.")
    elif failed or fundamental.confidence < LOW_CONFIDENCE or (not source.available and len(warned) >= 2):
        level = "low"
        why = failed[0].title.lower() if failed else (reasons[0] if reasons else "too much of the data is missing")
        headline = f"Treat this report with caution: {why}."
    elif not reasons:
        level = "high"
        headline = ("The numbers match the company's official filings and the answer would not change with ordinary "
                    "price moves. That makes this an accurate picture of the business — not a promise about the share price.")
    else:
        level = "medium"
        headline = "Reasonable, with limits: " + _join(reasons) + "."
    return TrustReport(level=level, label=LABELS[level], headline=headline, points=[data, firm, pros, record],   # type: ignore[arg-type]
                       checks=checks, checks_passed=len(passed), checks_run=len(ran), official=source,
                       score_range=score_range, second_opinion=opinion, blocking=bool(critical),
                       blocking_reason=blocking_reason)


def _join(parts: list[str]) -> str:
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def _long(day: Optional[str]) -> str:
    from datetime import date
    try:
        value = date.fromisoformat(str(day))
    except ValueError:
        return str(day)
    return f"{value:%B} {value.day}, {value.year}"
