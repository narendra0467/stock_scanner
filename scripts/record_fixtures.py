"""Record real Yahoo data as offline test fixtures.

    uv run python scripts/record_fixtures.py                 # the default basket
    uv run python scripts/record_fixtures.py AMD RY.TO       # specific symbols (exact Yahoo symbols)

Writes tests/fixtures/<SYMBOL>.pkl (a pickled CompanyData), tests/fixtures/_market.pkl (MarketContext)
and tests/fixtures/_industries.pkl ({(industry_key, region): IndustrySnapshot}). Tests load these with
``tests/conftest.py`` so the whole analysis stack runs without the network.
"""

from __future__ import annotations

import pickle
import sys
import time
from pathlib import Path

from nrscanner.data import DiskCache, YahooProvider, load_company, load_market

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"

# Chosen to cover every scoring template and every data trap.
BASKET = [
    # semis + the user's own example
    "AMD", "NVDA", "AVGO", "INTC", "TSM",
    # quality compounders / mega caps
    "MSFT", "AAPL", "COST", "KO", "LLY",
    # banks, insurers, conglomerate
    "JPM", "RY.TO", "TD.TO", "MFC.TO", "BRK-B",
    # REIT, pipeline/utility, energy
    "O", "ENB.TO", "CNQ.TO",
    # CAD-traded, USD-reporting
    "SHOP.TO", "CSU.TO",
    # weak / distressed / odd
    "RIVN", "GME", "WEED.TO", "ARM",
    # non-equities and receipts (must be rejected cleanly)
    "SPY", "NVDA.TO",
]


def main(argv: list[str]) -> int:
    symbols = [s.upper() for s in argv] or BASKET
    FIXTURES.mkdir(parents=True, exist_ok=True)
    provider = YahooProvider(DiskCache())
    companies = []
    for symbol in symbols:
        started = time.time()
        try:
            company = load_company(symbol, provider)
        except Exception as exc:  # noqa: BLE001
            print(f"  {symbol:10s} FAILED  {type(exc).__name__}: {exc}")
            continue
        path = FIXTURES / f"{symbol}.pkl"
        with path.open("wb") as handle:
            pickle.dump(company, handle, protocol=pickle.HIGHEST_PROTOCOL)
        companies.append(company)
        p = company.profile
        print(f"  {symbol:10s} ok  {time.time() - started:5.1f}s  {p.quote_type:6s} {p.exchange:4s} "
              f"{p.currency}/{p.financial_currency} bars={len(company.prices):5d} "
              f"A={company.income_a.shape[1]} Q={company.income_q.shape[1]} "
              f"errors={sorted(company.errors)} ")

    equities = [c for c in companies if c.profile.is_operating_company]
    market = load_market(provider, equities)
    with (FIXTURES / "_market.pkl").open("wb") as handle:
        pickle.dump(market, handle, protocol=pickle.HIGHEST_PROTOCOL)
    print(f"  market: series={sorted(market.series)} rf_us={market.risk_free_us} rf_ca={market.risk_free_ca} "
          f"({market.risk_free_ca_source}) vix={market.vix} errors={market.errors}")

    industries = {}
    for company in equities:
        key = company.profile.industry_key
        if not key:
            continue
        for region in {"us", "ca" if company.profile.market == "CA" else "us"}:
            if (key, region) not in industries:
                industries[(key, region)] = provider.screen_industry(key, region)
    with (FIXTURES / "_industries.pkl").open("wb") as handle:
        pickle.dump(industries, handle, protocol=pickle.HIGHEST_PROTOCOL)
    print(f"  industries: {len(industries)} snapshots; "
          f"errors={[(k, v.error) for k, v in industries.items() if v.error]}")
    print(f"done: {len(companies)}/{len(symbols)} companies, {provider.request_count} uncached requests")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
