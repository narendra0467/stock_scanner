"""Fundamental analysis: financial facts, sector templates, pillar scoring, red flags.

Public interface (called by ``nrscanner.engine``; both functions are pure — no network, no clock):

    build_facts(company, market)                         -> Facts
    score_fundamentals(company, facts, valuation, ...)   -> FundamentalReport
"""

from nrscanner.fundamentals.builder import build_facts
from nrscanner.fundamentals.scoring import score_fundamentals

__all__ = ["build_facts", "score_fundamentals"]
