"""Offline fixtures: real Yahoo data recorded by scripts/record_fixtures.py.

    company("AMD")      -> CompanyData        (session-cached; treat as read-only)
    market              -> MarketContext
    industries          -> {(industry_key, region): IndustrySnapshot}

Recorded basket (see scripts/record_fixtures.py): AMD NVDA AVGO INTC TSM MSFT AAPL COST KO LLY JPM RY.TO
TD.TO MFC.TO BRK-B O ENB.TO CNQ.TO SHOP.TO CSU.TO RIVN GME WEED.TO ARM, plus non-equities SPY and NVDA.TO.
"""

from __future__ import annotations

import pickle
from functools import lru_cache
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"

EQUITY_SYMBOLS = [
    "AMD", "NVDA", "AVGO", "INTC", "TSM", "MSFT", "AAPL", "COST", "KO", "LLY",
    "JPM", "RY.TO", "TD.TO", "MFC.TO", "BRK-B", "O", "ENB.TO", "CNQ.TO",
    "SHOP.TO", "CSU.TO", "RIVN", "GME", "WEED.TO", "ARM",
]
NON_EQUITY_SYMBOLS = ["SPY", "NVDA.TO"]


@pytest.fixture(autouse=True)
def _private_home(monkeypatch, tmp_path_factory):
    """Tests never touch the real track-record ledger in the user's home folder."""
    monkeypatch.setenv("NRSCANNER_HOME", str(tmp_path_factory.getbasetemp() / "nrscanner-home"))


@lru_cache(maxsize=None)
def load_fixture(name: str):
    path = FIXTURES / f"{name}.pkl"
    if not path.exists():
        pytest.skip(f"fixture {path.name} not recorded (run scripts/record_fixtures.py)")
    with path.open("rb") as handle:
        return pickle.load(handle)


@pytest.fixture(scope="session")
def company():
    """Factory: company('AMD') -> recorded CompanyData."""
    return load_fixture


@pytest.fixture(scope="session")
def market():
    return load_fixture("_market")


@pytest.fixture(scope="session")
def industries():
    return load_fixture("_industries")


@pytest.fixture(scope="session")
def all_companies():
    """Every recorded operating company, keyed by symbol."""
    return {symbol: load_fixture(symbol) for symbol in EQUITY_SYMBOLS}
