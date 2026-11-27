"""Risk overlay, market regime, company card, comparison matrix, ranking and the final verdict.

Public interface (pure — no network, no clock; "now" is ``company.as_of`` / ``market.as_of``):

    build_card(company, facts, market, ...)            -> CompanyCard
    assess_risk(company, facts, market)                -> RiskReport
    summarize_market(market)                           -> MarketSummary
    compare(stocks, facts_by_symbol)                   -> Comparison
    decide(stocks, facts_by_symbol, market, settings)  -> FinalVerdict   (also fills each stock.verdict)
"""

from nrscanner.verdict.decide import compare, decide
from nrscanner.verdict.risk import assess_risk, build_card, summarize_market

__all__ = ["build_card", "assess_risk", "summarize_market", "compare", "decide"]
