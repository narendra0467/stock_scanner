"""Market / macro backdrop: benchmarks, volatility, rates, FX, sector and industry ETFs."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable, Optional

from nrscanner.data.provider import YahooProvider
from nrscanner.datatypes import CompanyData, MarketContext, finite

BENCHMARKS = {"US": "^GSPC", "CA": "^GSPTSE"}
MACRO_SERIES = ("^VIX", "^TNX", "^IRX", "USDCAD=X")

# Sector ETFs by Yahoo sectorKey.
US_SECTOR_ETF = {
    "technology": "XLK", "financial-services": "XLF", "healthcare": "XLV", "consumer-cyclical": "XLY",
    "consumer-defensive": "XLP", "energy": "XLE", "industrials": "XLI", "basic-materials": "XLB",
    "utilities": "XLU", "real-estate": "XLRE", "communication-services": "XLC",
}
CA_SECTOR_ETF = {
    "technology": "XIT.TO", "financial-services": "XFN.TO", "energy": "XEG.TO", "basic-materials": "XMA.TO",
    "real-estate": "XRE.TO", "utilities": "XUT.TO", "consumer-defensive": "XST.TO", "industrials": "ZIN.TO",
    "consumer-cyclical": "XCD.TO",
}
# More specific industry ETFs by Yahoo industryKey (used in preference to the sector ETF).
US_INDUSTRY_ETF = {
    "semiconductors": "SOXX", "semiconductor-equipment-materials": "SOXX",
    "software-application": "IGV", "software-infrastructure": "IGV",
    "biotechnology": "XBI", "banks-diversified": "KBE", "banks-regional": "KRE",
    "gold": "GDX", "oil-gas-e-p": "XOP",
}
CA_INDUSTRY_ETF = {"banks-diversified": "ZEB.TO", "gold": "XGD.TO"}

# Used only when the Bank of Canada API is unreachable: Canada 10y ~= US 10y minus this spread.
CA_US_10Y_FALLBACK_SPREAD = 0.010
MIN_RISK_FREE = 0.005


def load_market(provider: YahooProvider, companies: Iterable[CompanyData] = ()) -> MarketContext:
    """Load the backdrop needed to analyse ``companies``. Never raises: failures land in ``errors``."""
    context = MarketContext(as_of=datetime.now(timezone.utc), benchmark_symbol=dict(BENCHMARKS))
    wanted: list[str] = list(BENCHMARKS.values()) + list(MACRO_SERIES)

    for company in companies:
        profile = company.profile
        for market, sector_table, industry_table in (("US", US_SECTOR_ETF, US_INDUSTRY_ETF),
                                                     ("CA", CA_SECTOR_ETF, CA_INDUSTRY_ETF)):
            if market == "CA" and profile.market != "CA":
                continue                      # Canadian ETFs only matter for Canadian listings
            sector_symbol = sector_table.get(profile.sector_key or "")
            if sector_symbol:
                context.sector_etf[f"{market}:{profile.sector_key}"] = sector_symbol
                wanted.append(sector_symbol)
            industry_symbol = industry_table.get(profile.industry_key or "")
            if industry_symbol:
                context.industry_etf[f"{market}:{profile.industry_key}"] = industry_symbol
                wanted.append(industry_symbol)

    symbols = list(dict.fromkeys(wanted))
    for symbol, result in zip(symbols, provider.map(provider.bars, symbols)):
        if isinstance(result, Exception):
            context.errors[symbol] = f"{type(result).__name__}: {str(result)[:160]}"
        elif result is None or not len(result):
            context.errors[symbol] = "no data"
        else:
            context.series[symbol] = result

    def last(symbol: str) -> Optional[float]:
        frame = context.series.get(symbol)
        return finite(frame["Close"].iloc[-1]) if frame is not None and len(frame) else None

    tnx, irx = last("^TNX"), last("^IRX")
    context.risk_free_us = max(tnx / 100.0, MIN_RISK_FREE) if tnx is not None else None
    context.short_rate_us = irx / 100.0 if irx is not None else None
    context.vix = last("^VIX")
    context.usdcad = last("USDCAD=X")

    canada = provider.canada_10y_yield()
    if canada is not None and 0.0 < canada < 0.25:
        context.risk_free_ca = max(canada, MIN_RISK_FREE)
        context.risk_free_ca_source = "bank-of-canada"
    elif context.risk_free_us is not None:
        context.risk_free_ca = max(context.risk_free_us - CA_US_10Y_FALLBACK_SPREAD, MIN_RISK_FREE)
        context.risk_free_ca_source = "us-10y-minus-spread"
        context.errors["canada-10y"] = "Bank of Canada yield unavailable; approximated from the US 10-year"
    return context
