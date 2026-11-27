"""Data layer: the only part of the scanner that talks to the network.

    provider.YahooProvider   raw, cached, retried Yahoo Finance datasets
    company.load_company     one fully normalised CompanyData bundle
    market.load_market       benchmarks, rates, volatility, FX
"""

from nrscanner.data.cache import DiskCache
from nrscanner.data.company import load_company
from nrscanner.data.market import load_market
from nrscanner.data.provider import DataError, SymbolNotFound, YahooProvider

__all__ = ["DiskCache", "YahooProvider", "DataError", "SymbolNotFound", "load_company", "load_market"]
