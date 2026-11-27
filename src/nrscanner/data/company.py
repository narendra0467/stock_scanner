"""Assemble one ``CompanyData`` bundle from the provider's datasets."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from typing import Any, Callable, Optional

import pandas as pd

from nrscanner.data.provider import (
    YahooProvider,
    listing_market,
    looks_like_cdr,
    looks_like_preferred,
)
from nrscanner.datatypes import US_OTC_EXCHANGES, CompanyData, Profile, finite

MIN_BARS_WARNING = 252


def build_profile(symbol: str, info: dict[str, Any]) -> Profile:
    """Interpret the identifying fields of Yahoo ``info``."""
    exchange = str(info.get("exchange") or "")
    short_name, long_name = info.get("shortName"), info.get("longName")
    currency = str(info.get("currency") or "USD").upper()
    financial_currency = str(info.get("financialCurrency") or currency).upper()
    country = info.get("country")
    market = listing_market(exchange)
    first_trade: Optional[date] = None
    millis = finite(info.get("firstTradeDateMilliseconds"))
    if millis:
        try:
            first_trade = datetime.fromtimestamp(millis / 1000.0, tz=timezone.utc).date()
        except (OverflowError, OSError, ValueError):
            first_trade = None
    employees = finite(info.get("fullTimeEmployees"))
    return Profile(
        symbol=symbol,
        name=str(long_name or short_name or symbol),
        quote_type=str(info.get("quoteType") or "UNKNOWN").upper(),
        exchange=exchange,
        exchange_name=info.get("fullExchangeName"),
        market=market,
        country=country,
        currency=currency,
        financial_currency=financial_currency,
        sector=info.get("sector"),
        industry=info.get("industry"),
        sector_key=info.get("sectorKey"),
        industry_key=info.get("industryKey"),
        summary=info.get("longBusinessSummary"),
        website=info.get("website"),
        employees=int(employees) if employees else None,
        first_trade_date=first_trade,
        is_otc=exchange in US_OTC_EXCHANGES,
        is_cdr=looks_like_cdr(short_name, long_name, exchange=exchange,
                              financial_currency=financial_currency, country=country),
        is_preferred=looks_like_preferred(symbol, short_name, info.get("marketCap")),
        is_foreign_issuer=bool(country) and country not in ("United States", "Canada"),
    )


# What the fundamentals score reads (see nrscanner.rank): a light load fetches only these.
SCORE_ANALYSIS = ("earnings_estimate", "revenue_estimate", "eps_trend", "eps_revisions", "growth_estimates",
                  "earnings_history")
SCORE_OWNERSHIP = ("insider_purchases",)


def load_company(symbol: str, provider: YahooProvider, *, include_options: bool = True,
                 include_news: bool = True, light: bool = False) -> CompanyData:
    """Fetch and normalise everything for one exact Yahoo symbol (e.g. 'AMD', 'SHOP.TO', 'BRK-B').

    Raises ``SymbolNotFound`` if Yahoo has no quote for the symbol. Every other dataset is optional:
    a failure is recorded in ``CompanyData.errors`` and the field keeps its empty default.
    Non-equities (ETFs, funds, crypto) get only ``info`` and prices — callers decide how to reject them.
    ``light`` loads only what the fundamentals score needs (no options, news, calendar or holder lists).
    """
    symbol = symbol.strip().upper()
    info = provider.info(symbol)                       # required; also warms Yahoo's cookie/crumb
    profile = build_profile(symbol, info)
    company = CompanyData(symbol=symbol, as_of=datetime.now(timezone.utc), profile=profile, info=info,
                          market_state=info.get("marketState"))

    ticker = provider.ticker(symbol)                   # shared so yfinance reuses its per-ticker module cache
    jobs: dict[str, Callable[[], Any]] = {"history": lambda: provider.history(symbol)}
    if profile.quote_type == "EQUITY":
        for name in provider._STATEMENT_ATTRS:
            jobs[name] = (lambda n=name: provider.statement(symbol, n, ticker))
        for name in (SCORE_ANALYSIS if light else provider._ANALYSIS_FRAMES):
            jobs[name] = (lambda n=name: provider.analysis_frame(symbol, n, ticker))
        for name in (SCORE_OWNERSHIP if light else provider._OWNERSHIP_FRAMES):
            jobs[name] = (lambda n=name: provider.ownership_frame(symbol, n, ticker))
        jobs["price_targets"] = lambda: provider.price_targets(symbol, ticker)
        if not light:
            jobs["earnings_dates"] = lambda: provider.earnings_dates(symbol, ticker)
            jobs["calendar"] = lambda: provider.calendar(symbol, ticker)
            jobs["major_holders"] = lambda: provider.major_holders(symbol, ticker)
        if include_options and not light and profile.market == "US":
            price = finite(info.get("currentPrice")) or finite(info.get("regularMarketPrice"))
            jobs["options"] = lambda: provider.options_snapshot(symbol, price, ticker)
        if include_news and not light:
            jobs["news"] = lambda: provider.news(symbol, ticker)

    def run(item: tuple[str, Callable[[], Any]]) -> tuple[str, Any, Optional[str]]:
        name, job = item
        try:
            return name, job(), None
        except Exception as exc:  # noqa: BLE001 - recorded, never fatal
            return name, None, f"{type(exc).__name__}: {str(exc)[:200]}"

    with ThreadPoolExecutor(max_workers=provider.max_workers) as pool:
        results = list(pool.map(run, jobs.items()))

    for name, value, error in results:
        if error:
            company.errors[name] = error
            continue
        if name == "history":
            company.prices = value["prices"]
            company.dividends = value["dividends"]
            company.splits = value["splits"]
        elif value is not None:
            setattr(company, name, value)

    _attach_fx(company, provider)
    _add_warnings(company)
    return company


def _attach_fx(company: CompanyData, provider: YahooProvider) -> None:
    profile = company.profile
    if profile.currency == profile.financial_currency:
        company.fx_fin_to_trade, company.fx_history = 1.0, None
        return
    rate, history = provider.fx(profile.financial_currency, profile.currency)
    company.fx_fin_to_trade, company.fx_history = rate, history
    if rate is None:
        company.errors["fx"] = f"no FX rate for {profile.financial_currency}->{profile.currency}"
        company.warnings.append(
            f"Reports in {profile.financial_currency} but trades in {profile.currency}, and no exchange "
            "rate was available: per-share and price-based ratios that mix the two cannot be computed.")
    else:
        company.warnings.append(
            f"Reports in {profile.financial_currency}, trades in {profile.currency} "
            f"(1 {profile.financial_currency} = {rate:.4f} {profile.currency}); statement values are converted.")


def _add_warnings(company: CompanyData) -> None:
    profile = company.profile
    bars = len(company.prices)
    if bars == 0:
        company.warnings.append("No price history available.")
    elif bars < MIN_BARS_WARNING:
        company.warnings.append(f"Short price history ({bars} daily bars): long-term indicators are unavailable.")
    if profile.quote_type == "EQUITY":
        if company.income_a.empty and company.income_q.empty:
            company.warnings.append("No income statements available from Yahoo.")
        if company.balance_a.empty and company.balance_q.empty:
            company.warnings.append("No balance sheets available from Yahoo.")
        if len(company.prices):
            last_bar = company.prices.index[-1].date()
            stale_days = (company.as_of.date() - last_bar).days
            if stale_days > 7:
                company.warnings.append(f"Last price bar is {stale_days} days old ({last_bar}): possibly halted or delisted.")
    if profile.is_otc:
        company.warnings.append("Trades over-the-counter: liquidity and disclosure are weaker than on a major exchange.")
    if profile.is_foreign_issuer:
        company.warnings.append(f"Foreign issuer ({profile.country}) listed in {profile.market}: accounting standards "
                                "and reporting cadence may differ (many report semi-annually).")
    for name in ("income_q", "balance_q", "cashflow_q"):
        frame: pd.DataFrame = getattr(company, name)
        if not frame.empty and frame.shape[1] >= 2:
            gaps = [(frame.columns[i] - frame.columns[i + 1]).days for i in range(frame.shape[1] - 1)]
            if any(gap > 110 for gap in gaps[:4]):
                company.warnings.append(f"Quarterly data has a gap ({name}): trailing-twelve-month figures may fall "
                                        "back to the last fiscal year.")
                break
