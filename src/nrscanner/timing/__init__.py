"""Timing: when, not which. A stock's own price cycle and its seasonal windows, each tested against its history.

    analyze_timing(symbol, closes, today, currency)  -> TimingReport   (pure)
    load_timing(symbol, provider, currency)          -> TimingReport   (network: monthly prices)

Both measures are descriptive: they say where the stock is and what followed in the past, with the evidence.
Neither is a forecast, and the market scan (``timing.scan``) tests whether they have worked at all.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Optional

import pandas as pd

from nrscanner.models import TimingReport
from nrscanner.timing.cycle import analyze_cycle
from nrscanner.timing.seasonal import analyze_seasonal

MARKET_SYMBOL = "^GSPC"
NOTES = [
    "Prices include dividends reinvested. Seasonal returns also have a 0.3% trading cost taken off each year.",
    "Both measures describe the past. A pattern can stop working, especially once many people trade on it.",
    "Timing is the second question. Whether the business is worth owning — the score above — comes first.",
]


def _summary(report: TimingReport) -> tuple[str, str]:
    cycle, seasonal = report.cycle, report.seasonal
    parts, tone = [], "neutral"
    if cycle.available:
        parts.append(f"{cycle.headline} ({cycle.confidence_label.lower()})")
        if cycle.confidence != "low" and cycle.edge in ("better", "worse"):
            tone = "positive" if cycle.edge == "better" else "negative"
    upcoming = [w for w in seasonal.windows if w.status in ("open", "next")]
    ending = [w for w in seasonal.windows if w.status == "ending"]
    later = [w for w in seasonal.windows if w.status == "later"]
    if upcoming:
        w = upcoming[0]
        parts.append(f"a seasonal window that rose in {w.hits} of {w.years} years is "
                     f"{'open now' if w.status == 'open' else 'opening next month'} ({w.label})")
    elif ending:
        w = ending[0]
        parts.append(f"its seasonal window ({w.label}) closes at the end of this month")
    elif later:
        w = later[0]
        parts.append(f"its next seasonal window ({w.label}) is {w.months_to_start} months away")
    elif seasonal.available:
        parts.append("no reliable seasonal pattern")
    if not parts:
        return "Not enough price history to judge timing.", "neutral"
    text = parts[0][0].upper() + parts[0][1:]
    if len(parts) > 1:
        text += "; " + "; ".join(parts[1:])
    return text + ".", tone


def analyze_timing(symbol: str, closes: pd.Series, today: Optional[date] = None, *,
                   currency: str = "USD", market: Optional[pd.Series] = None) -> TimingReport:
    """``market``: monthly S&P 500 closes, to separate the company's seasons from the whole market's."""
    today = today or datetime.now(timezone.utc).date()
    closes = closes.dropna() if closes is not None else pd.Series(dtype=float)
    report = TimingReport(symbol=symbol, as_of=today.isoformat(), currency=currency or "USD",
                          price=float(closes.iloc[-1]) if len(closes) else None, notes=list(NOTES))
    report.cycle = analyze_cycle(closes)
    report.seasonal = analyze_seasonal(closes, today, market)
    report.summary, report.tone = _summary(report)
    return report


def load_timing(symbol: str, provider: Any, *, currency: str = "USD", today: Optional[date] = None) -> TimingReport:
    """Monthly prices from the provider, then ``analyze_timing``. Raises if the prices cannot be loaded."""
    try:
        market = provider.monthly(MARKET_SYMBOL)
    except Exception:  # noqa: BLE001 - the market comparison is optional
        market = None
    report = analyze_timing(symbol, provider.monthly(symbol), today, currency=currency, market=market)
    from nrscanner.timing.scan import latest_evidence
    attach_evidence(report, latest_evidence(getattr(provider, "cache", None)))
    return report


def attach_evidence(report: TimingReport, evidence: Optional[dict[str, Any]]) -> TimingReport:
    """Add what the latest market-wide test found about these signals (or say there is no test yet)."""
    if not evidence:
        report.method_test = ("Whether these signals have worked across the market is tested by the timing scan "
                              "(Scans page). Run it once to see the result here.")
        return report
    cycle, seasonal = evidence.get("cycle_verdict"), (evidence.get("seasonal") or {}).get("verdict")
    verdicts = [v for v in (cycle, seasonal) if v and v != "unknown"]
    report.method_verdict = ("fails" if verdicts and all(v == "fails" for v in verdicts)
                             else "works" if verdicts and all(v == "works" for v in verdicts) else "weak" if verdicts else None)
    stocks = evidence.get("stocks")
    lead = {"fails": f"Tested across {stocks:,} large companies, neither signal has predicted the next months better than "
                     "a coin toss. Read this section as background, not as a reason to buy or sell.",
            "works": f"Tested across {stocks:,} large companies, both signals have had a modest edge.",
            "weak": f"Tested across {stocks:,} large companies, these signals have had at most a small edge."}
    report.method_test = lead.get(report.method_verdict or "", "") if stocks else ""
    return report
