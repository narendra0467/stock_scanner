"""The fundamentals score for many companies at once, so the screener can sort by it.

    score_company(company, market, industry)        -> CompanyScore      (pure)
    score_symbols(symbols, provider)                -> dict[str, CompanyScore]   (network, cached)

It is the same 0-100 score as the full check — the company's statements, its valuation against its own
industry, the same red-flag penalties and caps — with two differences: the three hand-picked competitors
are not loaded (they feed only one of the valuation models, which also uses the industry), and nothing is
written to the track record. Scores are kept for six hours.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Optional

from nrscanner import fundamentals, valuation
from nrscanner.data import load_company, load_market
from nrscanner.datatypes import CompanyData, IndustrySnapshot, MarketContext
from nrscanner.errors import ScanFailure
from nrscanner.models import CompanyScore, ScanSettings

log = logging.getLogger("nrscanner.rank")

SCORE_TTL = 6 * 3600.0
CACHE_PREFIX = "fscore:v1:"
PARALLEL = 3                       # companies loaded at once (each load runs its own requests in parallel)


def cached_score(cache: Any, symbol: str) -> Optional[CompanyScore]:
    if cache is None:
        return None
    try:
        from nrscanner.data.cache import _MISS
        value = cache.get(CACHE_PREFIX + symbol, SCORE_TTL)
        return None if value is _MISS or value is None else CompanyScore.model_validate(value)
    except Exception:  # noqa: BLE001 - a bad cache entry is just a miss
        return None


def score_company(company: CompanyData, market: MarketContext, industry: Optional[IndustrySnapshot]) -> CompanyScore:
    gate = ScanSettings().gate_threshold
    facts = fundamentals.build_facts(company, market)
    value = valuation.evaluate(company, facts, market, industry=industry, peer_facts=[])
    report = fundamentals.score_fundamentals(company, facts, value, gate_threshold=gate)
    return CompanyScore(symbol=company.symbol, score=report.score, grade=report.grade, passed=report.score > gate,
                        confidence=report.confidence, template=report.template_label,
                        strength=(report.strengths or [""])[0], weakness=(report.weaknesses or [""])[0],
                        as_of=datetime.now(timezone.utc).isoformat(timespec="seconds"))


def _load(symbol: str, provider: Any) -> CompanyData | CompanyScore:
    from nrscanner.engine import _validate_target
    try:
        company = load_company(symbol, provider, light=True)
        _validate_target(company, symbol)
        return company
    except ScanFailure as failure:
        return CompanyScore(symbol=symbol, error=failure.message)
    except Exception as exc:  # noqa: BLE001
        return CompanyScore(symbol=symbol, error=f"Yahoo Finance did not return its data ({type(exc).__name__}).")


def score_symbols(symbols: list[str], provider: Any) -> dict[str, CompanyScore]:
    """Score ``symbols`` (cached ones are reused). Never raises: a company that cannot be scored gets an
    ``error`` instead of a score."""
    from nrscanner.engine import _industry_for
    cache = getattr(provider, "cache", None)
    out: dict[str, CompanyScore] = {}
    missing = []
    for symbol in dict.fromkeys(symbols):
        hit = cached_score(cache, symbol)
        if hit is not None:
            out[symbol] = hit
        else:
            missing.append(symbol)
    if not missing:
        return out
    with ThreadPoolExecutor(max_workers=PARALLEL) as pool:
        loaded = list(pool.map(lambda s: _load(s, provider), missing))
    companies = [c for c in loaded if isinstance(c, CompanyData)]
    market = load_market(provider, companies) if companies else None
    for symbol, item in zip(missing, loaded):
        if isinstance(item, CompanyScore):
            result = item
        else:
            try:
                result = score_company(item, market, _industry_for(item, provider))
            except Exception as exc:  # noqa: BLE001
                log.exception("scoring failed for %s", symbol)
                result = CompanyScore(symbol=symbol, error=f"The score could not be worked out ({type(exc).__name__}).")
        out[symbol] = result
        if cache is not None and (result.score is not None or result.error):
            cache.set(CACHE_PREFIX + symbol, result.model_dump())
    return out
