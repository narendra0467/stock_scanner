"""Data layer: normalisers, cache, classification helpers and the shape of recorded bundles."""

from __future__ import annotations

import time

import numpy as np
import pandas as pd
import pytest

from nrscanner.data.cache import _MISS, DiskCache
from nrscanner.data.company import build_profile
from nrscanner.data.provider import (
    listing_market,
    looks_like_cdr,
    looks_like_preferred,
    normalise_prices,
    normalise_statement,
    slugify_industry,
)
from nrscanner.datatypes import PRICE_COLUMNS, finite
from tests.conftest import EQUITY_SYMBOLS


# ----------------------------------------------------------------------------------- pure helpers
def test_finite_rejects_non_numbers():
    assert finite(1) == 1.0
    assert finite("2.5") == 2.5
    for bad in (None, float("nan"), float("inf"), -float("inf"), "abc", True, [], {}):
        assert finite(bad) is None


@pytest.mark.parametrize("display,key", [
    ("Oil & Gas E&P", "oil-gas-e-p"),
    ("Software—Application", "software-application"),
    ("Banks—Diversified", "banks-diversified"),
    ("Drug Manufacturers—Specialty & Generic", "drug-manufacturers-specialty-generic"),
    ("Semiconductors", "semiconductors"),
])
def test_slugify_industry_matches_yahoo_keys(display, key):
    assert slugify_industry(display) == key


def test_cdr_and_preferred_detection():
    assert looks_like_cdr("NVIDIA CDR (CAD HEDGED)")
    assert not looks_like_cdr("NVIDIA Corporation")
    # BMO receipts carry no "CDR" in the name: detect by name shape and by a foreign company on Cboe Canada
    assert looks_like_cdr("ADVANCED MICRO DEVICES (AMD) BM", "Advanced Micro Devices, Inc.")
    assert looks_like_cdr("SOME FOREIGN CO", exchange="NEO", financial_currency="USD")
    assert looks_like_cdr("SOME FOREIGN CO", exchange="NEO", country="United States")
    assert not looks_like_cdr("KEEL INFRASTRUCTURE CORP", exchange="TOR", financial_currency="USD",
                              country="United States")           # a real US company listed on the TSX
    assert not looks_like_cdr("SHOPIFY INC", exchange="TOR", financial_currency="USD", country="Canada")
    assert not looks_like_cdr("LOCAL CO", exchange="NEO", financial_currency="CAD", country="Canada")
    assert looks_like_preferred("BMO-PE.TO", "BMO PREF SHARES SERIES 44", None)
    assert looks_like_preferred("ENB-PFV.TO", "ENBRIDGE INC", 1e9)
    assert looks_like_preferred("XYZ-WT.TO", "XYZ WARRANTS", None)
    # share classes and REIT units are common equity, not preferreds
    for symbol in ("RCI-B.TO", "TECK-B.TO", "CAR-UN.TO", "BRK-B", "CTC-A.TO"):
        assert not looks_like_preferred(symbol, "SOME COMPANY", 1e9)


def test_listing_market():
    assert listing_market("NMS") == "US" and listing_market("NYQ") == "US" and listing_market("PNK") == "US"
    assert listing_market("TOR") == "CA" and listing_market("NEO") == "CA" and listing_market("VAN") == "CA"
    assert listing_market("LSE") == "OTHER" and listing_market(None) == "OTHER"


def test_normalise_prices_cleans_and_orders():
    index = pd.to_datetime(["2026-01-05", "2026-01-02", "2026-01-05", "2026-01-06"]).tz_localize("America/New_York")
    raw = pd.DataFrame({
        "Open": [10, 9, 10.5, np.nan], "High": [11, 9.5, 11.5, np.nan], "Low": [9.5, 8.5, 10, np.nan],
        "Close": [10.5, 9.2, 11.0, 12.0], "Adj Close": [10.4, 9.1, 10.9, np.nan], "Volume": [100, 200, 300, np.nan],
        "Dividends": [0, 0, 0, 0], "Stock Splits": [0, 0, 0, 0],
    }, index=index)
    out = normalise_prices(raw)
    assert list(out.columns) == list(PRICE_COLUMNS)
    assert out.index.tz is None and out.index.is_monotonic_increasing and out.index.is_unique
    assert len(out) == 3                                   # duplicate date collapsed (last wins)
    assert out.loc["2026-01-05", "Close"] == 11.0
    last = out.iloc[-1]                                    # bar with only a close is repaired, not dropped
    assert last["Open"] == last["High"] == last["Low"] == last["Close"] == 12.0
    assert last["AdjClose"] == 12.0 and last["Volume"] == 0.0
    assert (out["High"] >= out[["Open", "Close"]].max(axis=1)).all()
    assert (out["Low"] <= out[["Open", "Close"]].min(axis=1)).all()


def test_normalise_prices_empty():
    assert list(normalise_prices(None).columns) == list(PRICE_COLUMNS)
    assert len(normalise_prices(pd.DataFrame())) == 0


def test_normalise_statement_orders_newest_first_and_drops_empty():
    raw = pd.DataFrame(
        {pd.Timestamp("2024-12-31"): [1.0, np.nan, np.nan], pd.Timestamp("2025-12-31"): [2.0, 5.0, np.nan],
         pd.Timestamp("2023-12-31"): [np.nan, np.nan, np.nan]},
        index=["Total Revenue", "Net Income", "Empty Row"])
    out = normalise_statement(raw)
    assert list(out.columns) == [pd.Timestamp("2025-12-31"), pd.Timestamp("2024-12-31")]
    assert list(out.index) == ["Total Revenue", "Net Income"]
    assert out.loc["Total Revenue"].tolist() == [2.0, 1.0]
    assert normalise_statement(None).empty and normalise_statement(pd.DataFrame()).empty


# ----------------------------------------------------------------------------------- cache
def test_disk_cache_roundtrip_ttl_and_refresh(tmp_path):
    cache = DiskCache(tmp_path)
    calls = []

    def loader():
        calls.append(1)
        return {"value": len(calls)}

    assert cache.cached("k", 60, loader) == {"value": 1}
    assert cache.cached("k", 60, loader) == {"value": 1}            # hit
    assert cache.cached("k", 60, loader, refresh=True) == {"value": 2}
    assert cache.get("k", ttl=-1) is _MISS                           # expired
    assert cache.get("missing", 60) is _MISS
    assert cache.clear() == 1


def test_disk_cache_does_not_store_failures(tmp_path):
    cache = DiskCache(tmp_path)

    def boom():
        raise RuntimeError("yahoo down")

    with pytest.raises(RuntimeError):
        cache.cached("k", 60, boom)
    assert cache.cached("k", 60, lambda: 7) == 7


def test_disk_cache_disabled(tmp_path):
    cache = DiskCache(tmp_path / "never", enabled=False)
    assert cache.cached("k", 60, lambda: time.time()) != cache.cached("k", 60, lambda: time.time() + 1)
    assert not (tmp_path / "never").exists()


# ----------------------------------------------------------------------------------- recorded bundles
@pytest.mark.parametrize("symbol", EQUITY_SYMBOLS)
def test_recorded_bundle_shape(company, symbol):
    c = company(symbol)
    assert c.profile.is_operating_company, symbol
    assert c.profile.market in ("US", "CA")
    assert c.price and c.price > 0 and c.market_cap and c.market_cap > 0
    prices = c.prices
    assert list(prices.columns) == list(PRICE_COLUMNS) and len(prices) > 500
    assert prices.index.is_monotonic_increasing and prices.index.is_unique and prices.index.tz is None
    assert prices["Close"].notna().all() and (prices["High"] >= prices["Low"]).all()
    for frame in (c.income_a, c.balance_a, c.cashflow_a, c.income_q, c.balance_q, c.cashflow_q):
        assert not frame.empty, symbol
        columns = list(frame.columns)
        assert columns == sorted(columns, reverse=True), "statement columns must be newest first"
    assert c.line("income", ["Total Revenue", "Operating Revenue"]) is not None
    assert c.line("income", "No Such Row") is None
    assert c.fx_fin_to_trade and c.fx_fin_to_trade > 0


def test_currency_conversion_for_cad_traded_usd_reporter(company):
    shop = company("SHOP.TO")
    assert (shop.profile.currency, shop.profile.financial_currency) == ("CAD", "USD")
    assert not shop.same_currency and 1.0 < shop.fx_fin_to_trade < 2.0
    assert shop.to_trade(100.0) == pytest.approx(100.0 * shop.fx_fin_to_trade)
    assert shop.to_fin(shop.to_trade(100.0)) == pytest.approx(100.0)
    assert shop.fx_history is not None and len(shop.fx_history) > 1000
    amd = company("AMD")
    assert amd.same_currency and amd.to_trade(5.0) == 5.0 and amd.fx_history is None


def test_percent_unit_info_keys_are_normalised(company):
    ry = company("RY.TO")
    raw, frac = ry.info_num("dividendYield"), ry.info_frac("dividendYield")
    assert raw > 1.0 and frac == pytest.approx(raw / 100.0) and 0.005 < frac < 0.12
    amd = company("AMD")
    assert amd.info_frac("debtToEquity") == pytest.approx(amd.info_num("debtToEquity") / 100.0)
    assert amd.info_frac("returnOnEquity") == amd.info_num("returnOnEquity")      # already a fraction
    assert ry.info_frac("debtToEquity") is None                                     # banks have none


def test_non_equities_are_flagged(company):
    assert company("SPY").profile.quote_type == "ETF" and not company("SPY").profile.is_operating_company
    cdr = company("NVDA.TO")
    assert cdr.profile.is_cdr and not cdr.profile.is_operating_company


def test_build_profile_handles_sparse_info():
    profile = build_profile("XYZ", {"quoteType": "EQUITY", "exchange": "NMS"})
    assert profile.name == "XYZ" and profile.market == "US" and profile.currency == "USD"
    assert profile.financial_currency == "USD" and profile.first_trade_date is None


def test_market_and_industry_fixtures(market, industries):
    assert 0.0 < market.risk_free_us < 0.2 and 0.0 < market.risk_free_ca < 0.2
    assert market.benchmark("US") is not None and market.benchmark("CA") is not None
    symbol, frame = market.sector_series("US", "technology", "semiconductors")
    assert symbol == "SOXX" and len(frame) > 500
    assert market.sector_series("CA", "no-such-sector")[0] is None
    semis = industries[("semiconductors", "us")]
    assert semis.error is None and len(semis.quotes) >= 20
    assert {"NVDA", "AMD", "AVGO"} <= set(semis.quotes["symbol"])
    banks = industries[("banks-diversified", "ca")]
    assert all(not s.endswith(".NE") for s in banks.quotes["symbol"]), "CDRs must be filtered out"
    assert {"RY.TO", "TD.TO"} <= set(banks.quotes["symbol"])
