"""Valuation: multiples through three lenses, intrinsic-value models, fair-value range, valuation score.

Public interface (pure — no network, no clock):

    evaluate(company, facts, market, industry=..., peer_facts=...) -> ValuationReport
"""

from nrscanner.valuation.engine import evaluate

__all__ = ["evaluate"]
