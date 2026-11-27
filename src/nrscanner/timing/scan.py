"""The market-wide timing scan: every large US and Canadian company, its cycle phase and seasonal windows,
and an honest test of whether either has worked.

    scan = run_timing_scan(provider, progress=...)     -> TimingScan     (network: ~1,000 monthly price histories)

Takes about a minute the first time (prices are then cached for 12 hours, the method test for the month).
"""

from __future__ import annotations

import calendar
import logging
import re
from datetime import date, datetime, timezone
from typing import Any, Callable, Optional

import pandas as pd

from nrscanner.models import ScanPick, SeasonalEvidence, TimingScan
from nrscanner.timing import MARKET_SYMBOL
from nrscanner.timing.cycle import MIN_MONTHS, analyze_cycle, oscillator
from nrscanner.timing.evidence import BUY_PHASES, cycle_evidence, phase_counts, seasonal_evidence
from nrscanner.timing.seasonal import evaluate, pick_windows, status, to_window, window_table

log = logging.getLogger("nrscanner.timing.scan")

UNIVERSE = (("ca", 5e9, "CA"), ("us", 10e9, "US"))        # Canada first: an interlisted company keeps its TSX listing
UNIVERSE_TEXT = "US companies worth more than $10 billion and Canadian companies worth more than C$5 billion"
LIST_LIMIT = 60
EVIDENCE_KEY = "timing:evidence"
EVIDENCE_TTL = 40 * 86400.0
STRENGTH_ORDER = {"strong": 0, "moderate": 1, "weak": 2}

Progress = Callable[[str, float], None]


def latest_evidence(cache: Any) -> Optional[dict[str, Any]]:
    """The most recent method test, for the per-stock timing card. None before the first market scan."""
    try:
        from nrscanner.data.cache import _MISS
        value = cache.get(EVIDENCE_KEY, EVIDENCE_TTL)
        return None if value is _MISS else value
    except Exception:  # noqa: BLE001
        return None


def run_timing_scan(provider: Any, *, today: Optional[date] = None,
                    progress: Optional[Progress] = None) -> TimingScan:
    today = today or datetime.now(timezone.utc).date()
    errors: list[str] = []

    def tick(label: str, pct: float) -> None:
        if progress:
            try:
                progress(label, pct)
            except Exception:  # noqa: BLE001
                pass

    # 1. who is in the scan
    tick("Listing every large US and Canadian company…", 2)
    universe: list[dict[str, Any]] = []
    seen: set[str] = set()
    for region, cap, market in UNIVERSE:
        try:
            rows = provider.universe(region, cap)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"The {market} company list could not be loaded ({type(exc).__name__}).")
            continue
        for row in rows:
            key = re.sub(r"[^a-z0-9]", "", str(row.get("name") or row["symbol"]).lower())
            if key not in seen:                             # TRI after TRI.TO, SHOP after SHOP.TO ...
                seen.add(key)
                universe.append(dict(row, market=market))
    if not universe:
        raise RuntimeError("Yahoo Finance's screener returned no companies. Try again in a few minutes.")
    by_symbol = {row["symbol"]: row for row in universe}

    # 2. prices
    tick(f"Loading monthly price history for {len(universe):,} companies…", 6)
    closes = provider.monthly_many(list(by_symbol),
                                   progress=lambda done, total: tick(f"Loading prices: {done:,} of {total:,} companies…",
                                                                     6 + 60 * done / max(total, 1)))
    try:
        market_table = window_table(provider.monthly(MARKET_SYMBOL), today)
    except Exception:  # noqa: BLE001
        market_table = None
        errors.append("The S&P 500 history could not be loaded, so windows are not compared with the market.")

    # 3. every stock
    tick("Measuring each company's price cycle and seasonal windows…", 68)
    frames: dict[str, pd.DataFrame] = {}
    tables: dict[str, pd.DataFrame] = {}
    cycle_picks, seasonal_open, seasonal_next, phases = [], [], [], []
    for position, (symbol, series) in enumerate(closes.items()):
        row = by_symbol[symbol]
        base = dict(symbol=symbol, name=row.get("name") or symbol, sector=row.get("sector") or "",
                    market=row.get("market") or "US", currency=row.get("currency") or "USD",
                    price=float(series.iloc[-1]) if len(series) else row.get("price"), market_cap=row.get("market_cap"))
        try:
            table = window_table(series, today)
            tables[symbol] = table
            if len(series) >= MIN_MONTHS:
                frame = oscillator(series)
                frames[symbol] = frame
                cycle = analyze_cycle(series, frame=frame)
                phases.append(cycle.phase or "")
                if cycle.phase in BUY_PHASES and cycle.confidence in ("high", "medium"):
                    cycle_picks.append(ScanPick(**base, phase=cycle.phase, phase_label=cycle.phase_label,
                                                confidence=cycle.confidence, episodes=cycle.episodes,
                                                episodes_up=cycle.episodes_up, median_forward=cycle.median_forward,
                                                reward_risk=cycle.reward_risk, vs_average=cycle.vs_average,
                                                typical_months=cycle.typical_months,
                                                text=f"{cycle.headline}. {cycle.text}"))
            for _, stats_row in pick_windows(evaluate(table)).iterrows():
                where = status(int(stats_row["start"]), int(stats_row["length"]), today)["status"]
                if where not in ("open", "next"):
                    continue
                window = to_window(stats_row, table, today, market_table)
                window.history = []                         # keep the scan small; the stock page has the years
                pick = ScanPick(**base, window=window, text=window.text)
                (seasonal_open if where == "open" else seasonal_next).append(pick)
        except Exception as exc:  # noqa: BLE001 - one odd price history must not stop the scan
            log.warning("timing scan: %s failed (%s)", symbol, exc)
        if position % 100 == 0:
            tick(f"Measuring cycles and seasons: {position:,} of {len(closes):,}…", 68 + 14 * position / max(len(closes), 1))

    # 4. does any of it work?
    tick("Testing whether these signals have worked in the past…", 84)
    key = f"{EVIDENCE_KEY}:v2:{today:%Y-%m}:{len(closes) // 50}"
    cache = getattr(provider, "cache", None)

    def compute() -> dict[str, Any]:
        evidence, verdict, text = cycle_evidence(frames)
        complete_year = today.year - 1
        seasonal = seasonal_evidence(tables, complete_year)
        return {"cycle": [e.model_dump() for e in evidence], "cycle_verdict": verdict, "cycle_text": text,
                "seasonal": seasonal.model_dump(), "as_of": today.isoformat(), "stocks": len(closes)}
    found = cache.get(key, EVIDENCE_TTL) if cache is not None else None
    if not isinstance(found, dict):
        found = compute()
        if cache is not None:
            cache.set(key, found)
            cache.set(EVIDENCE_KEY, found)
    seasonal_ev = SeasonalEvidence.model_validate(found["seasonal"])

    # 5. the lists
    tick("Ranking…", 97)
    cycle_picks.sort(key=lambda p: ({"high": 0, "medium": 1}.get(p.confidence or "", 2),
                                    -(p.reward_risk or 0), p.symbol))
    for group in (seasonal_open, seasonal_next):
        group.sort(key=lambda p: (STRENGTH_ORDER.get(p.window.strength, 3),
                                  -(p.window.hit_rate - p.window.base_rate), p.symbol))
    counts = phase_counts(phases)
    near_low = counts.get("trough", 0) + counts.get("early_rise", 0)
    month = calendar.month_name[today.month]
    next_month = calendar.month_name[today.month % 12 + 1]
    scan = TimingScan(
        as_of=datetime.now(timezone.utc).isoformat(timespec="seconds"), month_label=f"{month} {today.year}",
        next_month_label=next_month, universe=len(universe), analysed=len(closes), universe_text=UNIVERSE_TEXT,
        cycle_picks=cycle_picks[:LIST_LIMIT], cycle_evidence=found["cycle"], cycle_verdict=found["cycle_verdict"],
        cycle_evidence_text=found["cycle_text"], phase_counts=counts,
        seasonal_open=seasonal_open[:LIST_LIMIT], seasonal_next=seasonal_next[:LIST_LIMIT],
        seasonal_evidence=seasonal_ev, errors=errors)
    scan.cycle_headline = (f"{len(cycle_picks)} of {len(frames):,} companies are near the low point of their usual swing, "
                           "with a clear enough swing to measure.")
    scan.cycle_text = (f"In all, {near_low:,} of {sum(counts.values()):,} companies are at the low point of their "
                       "swing or just climbing out of it. Listed here are those whose swing is regular and clear, best "
                       "first by how earlier entries into this phase turned out for that stock.")
    scan.seasonal_headline = (f"{len(seasonal_next)} companies have a tested seasonal window opening in {next_month}; "
                              f"{len(seasonal_open)} have one open now.")
    scan.seasonal_text = ("A window is listed only if it rose in at least 70% of at least ten years, clearly more often "
                          "than the stock's other windows, in both the earlier and later years, by at least 1% after "
                          "costs — and strictly enough that made-up random prices pass only about 1 time in 20. "
                          "About 1 real company in 10 passes, so roughly half of these could still be luck.")
    scan.notes = [
        "These are today's large companies. They all survived and grew, so their past looks better than a random "
        "stock's did at the time (survivorship bias). The tests compare them with each other, which is fairer.",
        "Prices include dividends reinvested. Seasonal returns have a 0.3% trading cost taken off each year.",
        "A timing signal is never a reason to buy a business you have not checked. Open a company to run the full check.",
    ]
    tick("Done", 100)
    return scan
