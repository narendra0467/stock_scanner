"""Technical analysis: indicators, support / resistance, regime + setup, trade plan, chart payload.

Public interface (pure — no network, no clock; "now" is the last price bar):

    analyze(company, market, settings=..., ...) -> TechnicalReport      (only called past the gate)
    build_chart(company, market, technical)     -> ChartData            (always called)

Price columns: ``company.prices`` has Open / High / Low / Close (split-adjusted traded prices — used for
every level, entry, stop and target) and AdjClose (dividend-adjusted — used only for returns).
"""

from nrscanner.technicals.adapter import analyze, build_chart

__all__ = ["analyze", "build_chart"]
