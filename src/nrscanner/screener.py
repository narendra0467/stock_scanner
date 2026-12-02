"""Stock screener: filter every US or Canadian company by its reported figures, using Yahoo's screener.

The screener only narrows the field. Each row links to the full check, which is where a company is judged.

    spec()                                  -> ScreenerSpec (filters, presets, sectors, sort options)
    run_screen(provider, values, ...)       -> ScreenResult

Sorting by the fundamentals score: Yahoo cannot sort by our score, so the largest RANK_POOL matching
companies are returned together and scored (see nrscanner.rank); the page ranks them as scores arrive.
"""

from __future__ import annotations

from typing import Any, Optional

import yfinance as yf

from nrscanner import fmt
from nrscanner.data.provider import REFUSED_MESSAGE, company_data_refused, normalise_screen_quotes
from nrscanner.models import ScreenerSpec, ScreenFilter, ScreenPreset, ScreenResult, ScreenRow
from nrscanner.rank import cached_score

PAGE = 50
RANK_POOL = 100                    # companies scored when sorting by the fundamentals score
SCORE_SORT = "score"
SECTORS = ["Basic Materials", "Communication Services", "Consumer Cyclical", "Consumer Defensive", "Energy",
           "Financial Services", "Healthcare", "Industrials", "Real Estate", "Technology", "Utilities"]
# Yahoo takes percentages as whole numbers (ROE 15 = 15%) and market cap in the region's currency.
FILTERS = [
    ScreenFilter(id="cap_min", label="Market value at least", field="intradaymarketcap", op="gte", unit="B",
                 hint="In billions of the market's currency. Bigger companies are usually steadier."),
    ScreenFilter(id="pe_max", label="Price / earnings at most", field="peratio.lasttwelvemonths", op="lte", unit="x",
                 hint="What you pay for each dollar of last year's profit. Companies with losses are left out."),
    ScreenFilter(id="roe_min", label="Return on equity at least", field="returnonequity.lasttwelvemonths", op="gte",
                 unit="%", hint="Profit made on the owners' money. 15% or more is good."),
    ScreenFilter(id="growth_min", label="Revenue growth at least", field="totalrevenues1yrgrowth.lasttwelvemonths",
                 op="gte", unit="%", hint="Sales growth over the last year."),
    ScreenFilter(id="margin_min", label="Net profit margin at least", field="netincomemargin.lasttwelvemonths",
                 op="gte", unit="%", hint="Profit kept from every dollar of sales."),
    ScreenFilter(id="debt_max", label="Debt / equity at most", field="totaldebtequity.lasttwelvemonths", op="lte",
                 unit="%", hint="Borrowing compared with the owners' money. Under 100% is moderate."),
    ScreenFilter(id="yield_min", label="Dividend yield at least", field="forward_dividend_yield", op="gte", unit="%",
                 hint="Yearly dividend as a share of the price."),
    ScreenFilter(id="div_years_min", label="Years of dividend growth at least",
                 field="consecutive_years_of_dividend_growth_count", op="gte", unit="years",
                 hint="How many years in a row the dividend has been raised."),
    ScreenFilter(id="insider_min", label="Owned by insiders at least", field="pctheldinsider", op="gte", unit="%",
                 hint="Founders and managers with their own money in the company."),
    ScreenFilter(id="drop_min", label="Down from a year ago by at least", field="fiftytwowkpercentchange", op="lte",
                 unit="%", hint="Shares that have fallen, e.g. 25 = down 25% or more — good companies at lower prices."),
]
BY_ID = {f.id: f for f in FILTERS}
PRESETS = [
    ScreenPreset(id="quality", name="Quality at a fair price",
                 text="Large, very profitable companies, not heavily indebted, at a moderate price.",
                 values={"cap_min": 10, "roe_min": 15, "margin_min": 10, "pe_max": 25, "debt_max": 100}),
    ScreenPreset(id="growth", name="Fast growers",
                 text="Sales up 20% or more in a year, and already profitable.",
                 values={"cap_min": 2, "growth_min": 20, "margin_min": 5}),
    ScreenPreset(id="dividend", name="Dividend growers",
                 text="At least ten years of rising dividends, with a yield of 2% or more.",
                 values={"cap_min": 5, "div_years_min": 10, "yield_min": 2}),
    ScreenPreset(id="value", name="Cheap and profitable",
                 text="Low price for the profit, with a decent return on the owners' money.",
                 values={"cap_min": 5, "pe_max": 14, "roe_min": 12}),
    ScreenPreset(id="fallen", name="Good companies that have fallen",
                 text="Profitable companies whose shares are down 25% or more from a year ago.",
                 values={"cap_min": 5, "roe_min": 15, "margin_min": 10, "drop_min": 25}),
    ScreenPreset(id="owners", name="Run by owners",
                 text="Insiders own 10% or more, and the business is profitable.",
                 values={"cap_min": 2, "insider_min": 10, "roe_min": 10}),
]
SORTS = {SCORE_SORT: "Fundamentals score, best first", "intradaymarketcap": "Largest first", "peratio.lasttwelvemonths": "Cheapest (P/E) first",
         "forward_dividend_yield": "Highest dividend first", "totalrevenues1yrgrowth.lasttwelvemonths": "Fastest growth first",
         "returnonequity.lasttwelvemonths": "Most profitable first", "fiftytwowkpercentchange": "Biggest fall first"}
ASCENDING = {"peratio.lasttwelvemonths", "fiftytwowkpercentchange"}


def spec() -> ScreenerSpec:
    return ScreenerSpec(filters=FILTERS, presets=PRESETS, sectors=SECTORS, sorts=SORTS)


def clauses(values: dict[str, float], region: str) -> tuple[list[Any], list[str]]:
    """Yahoo query clauses and a plain description for the chosen filter values."""
    out, words = [], []
    for key, raw in values.items():
        flt = BY_ID.get(key)
        if flt is None or raw is None:
            continue
        value = float(raw)
        if flt.unit == "B":
            value *= 1e9
        if key == "drop_min":                      # "down by at least 25%" = a 52-week change of -25% or worse
            value, raw = -abs(value), abs(float(raw))
        out.append(yf.EquityQuery(flt.op, [flt.field, value]))
        shown = f"{raw:g}{'%' if flt.unit == '%' else 'B' if flt.unit == 'B' else '×' if flt.unit == 'x' else ''}"
        if flt.unit == "years":
            shown = f"{raw:g} years"
        words.append(f"{flt.label.lower()} {shown}")
        if key == "pe_max":                        # a P/E cap must not let loss-makers (no P/E) through
            out.append(yf.EquityQuery("gt", [flt.field, 0]))
    return out, words


def run_screen(provider: Any, values: dict[str, float], *, region: str = "us", sector: Optional[str] = None,
               sort: str = SCORE_SORT, offset: int = 0) -> ScreenResult:
    region = "ca" if region.lower() == "ca" else "us"
    query, words = clauses(values, region)
    if sector:
        if sector not in SECTORS:
            return ScreenResult(error=f"Unknown sector {sector!r}.")
        query.append(yf.EquityQuery("eq", ["sector", sector]))
        words.append(f"in {sector}")
    if not values.get("cap_min"):
        query.append(yf.EquityQuery("gt", ["intradaymarketcap", 3e8]))     # leave out the tiniest shares
    sort = sort if sort in SORTS else SCORE_SORT
    ranked = sort == SCORE_SORT
    try:
        if ranked:                                  # the next RANK_POOL largest matches, all at once
            quotes, total = [], None
            offset = max(offset, 0)
            for start in range(offset, offset + RANK_POOL, PAGE):
                page, total = provider.screen_query(region, query, size=PAGE, offset=start,
                                                    sort_field="intradaymarketcap", sort_asc=False)
                quotes.extend(page)
                if len(page) < PAGE or (total is not None and start + PAGE >= total):
                    break
        else:
            quotes, total = provider.screen_query(region, query, size=PAGE, offset=max(offset, 0), sort_field=sort,
                                                  sort_asc=sort in ASCENDING)
    except Exception as exc:  # noqa: BLE001
        if company_data_refused(provider):
            return ScreenResult(error=f"The screener cannot run here. {REFUSED_MESSAGE}")
        return ScreenResult(error=f"Yahoo Finance's screener did not answer ({type(exc).__name__}). Try again shortly.")
    frame = normalise_screen_quotes(quotes)
    order = {q.get("symbol"): i for i, q in enumerate(quotes)}
    frame = frame.assign(_order=frame["symbol"].map(order)).sort_values("_order") if len(frame) else frame
    rows = [ScreenRow(symbol=r["symbol"], name=r.get("name") or r["symbol"], exchange=r.get("exchange"),
                      currency=r.get("currency"), price=r.get("price"), market_cap=r.get("market_cap"),
                      trailing_pe=r.get("trailing_pe"), forward_pe=r.get("forward_pe"),
                      price_to_book=r.get("price_to_book"), dividend_yield=r.get("dividend_yield"),
                      change_52w=r.get("fifty_two_week_change"), analyst_rating=r.get("analyst_rating"),
                      fscore=cached_score(getattr(provider, "cache", None), r["symbol"]))
            for r in frame.to_dict("records")]
    market = "Canadian" if region == "ca" else "US"
    description = f"{market} companies" + (": " + ", ".join(words) if words else "") + "."
    if total is not None:
        description = f"{fmt.count(total)} {description}"
    note = ""
    if ranked:
        rows.sort(key=lambda r: -(r.fscore.score if r.fscore and r.fscore.score is not None else -1))
        loaded = offset + len(rows)
        if total is not None and total > loaded:
            note = (f"Ranked: the {loaded} largest of the {fmt.count(total)} matches. Narrow the filters (a sector, "
                    "a smaller size) to rank the others.")
    return ScreenResult(total=total, offset=offset, rows=rows, description=description, sort=sort, ranked=ranked,
                        note=note)
