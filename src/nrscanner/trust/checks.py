"""Verification of the data behind a scan. Pure: no network, no clock (``company.as_of`` is "now").

Two families of checks, each returning ``TrustCheck`` rows written for a beginner:

* ``official_checks``  the figures the score was built from, compared with the company's own filings
                       at the regulator (SEC EDGAR). Independent source, same period, same currency.
* ``internal_checks``  things that must be true of any correct data set: the balance sheet adds up,
                       the price is current, market value = price x shares, no impossible values.

A check that cannot be run is reported as ``skip`` with the reason — never silently dropped, and never
counted as a pass. A ``critical`` failure means the report must not give a buy answer.
"""

from __future__ import annotations

from datetime import date
from typing import Optional

import pandas as pd

from nrscanner import fmt
from nrscanner.datatypes import CompanyData, finite
from nrscanner.facts import Facts
from nrscanner.fundamentals.statements import Statements
from nrscanner.models import OfficialSource, TrustCheck
from nrscanner.trust.edgar import ANNUAL_FORMS, OfficialFacts, OfficialValue

MATCH, CLOSE = 0.01, 0.05              # relative difference: <= 1% is a match, <= 5% is close
BLOCKING_GAP = 0.10                    # a core figure this far from the filing blocks the answer
EPS_ABS_TOLERANCE = 0.011              # filings round earnings per share to the cent
PRICE_STALE_DAYS, PRICE_DEAD_DAYS = 5, 10
STATEMENT_WARN_DAYS, STATEMENT_FAIL_DAYS = 140, 230
OPERATING_TOLERANCE = 0.10             # Yahoo strips one-off items from operating profit: small gaps are expected
REVENUE_FAIL_GAP = 0.25                # beyond this, a sales figure is not "another definition" any more
SHARES_MAX_AGE_DAYS = 150              # compare share counts only with a cover page this recent
LOOSE_REVENUE_TEMPLATES = ("bank", "insurer", "reit")   # these state "revenue" in several legitimate ways


def _split_factor(company: CompanyData, after: date) -> float:
    """Product of the share splits that took effect after ``after`` (1.0 when there were none)."""
    factor = 1.0
    for when, ratio in company.splits.items():
        if when.date() > after and ratio and ratio > 0:
            factor *= float(ratio)
    return factor


def _gap(ours: float, reference: float) -> float:
    scale = max(abs(reference), abs(ours), 1e-9)
    return abs(ours - reference) / scale


def _closest(ours: float, candidates: list[OfficialValue]) -> Optional[tuple[float, OfficialValue]]:
    best: Optional[tuple[float, OfficialValue]] = None
    for candidate in candidates:
        gap = _gap(ours, candidate.value)
        if best is None or gap < best[0]:
            best = (gap, candidate)
    return best


def _status(gap: float) -> str:
    return "pass" if gap <= MATCH else ("warn" if gap <= CLOSE else "fail")


def _day(value: date) -> str:
    return f"{value:%B} {value.day}, {value.year}"


# ============================================================================================ official
# (item in the filing, Yahoo statement item, statement, noun, core?)
ANNUAL_ROWS = [
    ("revenue", "revenue", "I", "Sales", True),
    ("net_income", "net_income", "I", "Profit", True),
    ("total_assets", "total_assets", "B", "Total assets", True),
    ("equity", "equity_stockholders", "B", "Shareholders' equity", True),
    ("ocf", "ocf", "C", "Cash from operations", False),
    ("eps_diluted", "eps_diluted", "I", "Earnings per share", False),
    ("operating_income", "operating_income_row", "I", "Operating profit", False),
]


def official_checks(company: CompanyData, st: Statements, official: Optional[OfficialFacts],
                    template: str = "general") -> tuple[list[TrustCheck], OfficialSource]:
    """Compare the statements the scanner used with the company's filings. Returns (checks, source)."""
    if official is None:
        return [], OfficialSource(available=False, reason="the cross-check was not run")
    if not official.available:
        return [], OfficialSource(available=False, reason=official.reason, entity=official.entity, url=official.url)

    fin = company.profile.financial_currency
    checks: list[TrustCheck] = []

    def in_currency(values: list[OfficialValue], per_share: bool = False) -> list[OfficialValue]:
        unit = f"{fin}/shares" if per_share else fin
        return [v for v in values if v.unit.upper() == unit.upper()]

    # ---- the newest fiscal year present on both sides
    chosen: Optional[tuple[int, pd.Timestamp, list[OfficialValue]]] = None
    for k in range(st.n_years("I")):
        column = st.fy_date("I", k)
        if column is None:
            continue
        anchors = in_currency(official.annual("net_income", column.date())) or in_currency(official.annual("revenue", column.date()))
        if anchors:
            chosen = (k, column, anchors)
            break
    if chosen is None:
        years = ", ".join(str(st.fy_date("I", k).year) for k in range(st.n_years("I")) if st.fy_date("I", k) is not None)
        return [], OfficialSource(available=False, entity=official.entity, url=official.url,
                                  reason=f"the SEC's database has no {fin} figures for the fiscal years Yahoo shows ({years or 'none'})")
    k, column, anchors = chosen
    fy_label = f"fiscal {column.year}"
    filing = min(anchors, key=lambda v: v.filed or date.max)
    annual_filing = next((v for v in sorted(anchors, key=lambda v: v.filed or date.max) if v.form in ANNUAL_FORMS), filing)
    source = OfficialSource(available=True, entity=official.entity, form=annual_filing.form or None,
                            filed=annual_filing.filed.isoformat() if annual_filing.filed else None,
                            period=column.date().isoformat(), url=official.url)
    if k > 0:
        checks.append(TrustCheck(
            id="official_year", group="official", status="warn", title="The newest year could not be checked",
            detail=f"The SEC's database does not yet hold Yahoo's newest fiscal year, so {fy_label} was checked instead."))

    loose_revenue = template in LOOSE_REVENUE_TEMPLATES
    splits_since = _split_factor(company, column.date())
    core_gaps: list[TrustCheck] = []
    for item, yahoo_item, statement, noun, core in ANNUAL_ROWS:
        per_share = item == "eps_diluted"
        if per_share and company.profile.is_foreign_issuer:
            continue                       # depositary receipts stand for several shares: not comparable
        bal_columns = st.cols[("B", "A")]
        col = column if statement != "B" else next((c for c in bal_columns if abs((c - column).days) <= 6), None)
        ours = st.cell(yahoo_item, "A", col) if col is not None else None
        candidates = in_currency(official.annual(item, column.date()), per_share)
        plural = noun in ("Sales", "Total assets", "Earnings per share")
        if ours is None or not candidates:
            if core:
                why = "Yahoo has no figure" if ours is None else "the filing does not report this as a single figure"
                checks.append(TrustCheck(id=f"official_{item}", group="official", status="skip",
                                         title=f"{noun}: could not be compared", detail=f"For {fy_label}, {why}."))
            continue
        gap, best = _closest(ours, candidates)          # type: ignore[misc]
        show = (lambda v: fmt.price(v, fin)) if per_share else (lambda v: fmt.money(v, fin, 2))
        split_note = ""
        if per_share:
            if abs(ours - best.value) <= EPS_ABS_TOLERANCE:
                gap = 0.0
            elif splits_since != 1.0 and _gap(ours * splits_since, best.value) <= 0.02:
                gap, split_note = 0.0, f" (after allowing for the {splits_since:g}-for-1 share split since)"
        both = f"the scanner used {show(ours)}; the filing says {show(best.value)}"
        title = f"{noun} match{'' if plural else 'es'} the official filing"
        detail = f"{show(ours)} for {fy_label}, the same as in the company's filing{split_note}."
        status = _status(gap)
        if item == "operating_income":
            # Yahoo standardises operating profit (it strips some one-off charges); filings do not.
            if gap <= OPERATING_TOLERANCE:
                status = "pass"
                if gap > MATCH:
                    title = "Operating profit is in line with the official filing"
                    detail = f"For {fy_label} {both}. Yahoo leaves out a few one-off items; the gap is small."
            else:
                status, title = "warn", "Operating profit: Yahoo's figure is not the one in the filing"
                detail = (f"For {fy_label} {both}. Yahoo leaves out one-off charges such as restructuring, so the "
                          "profit margins in this report look better than the company's own accounts.")
        elif item == "revenue" and status != "pass":
            if gap <= CLOSE:
                title = "Sales: close to the official filing"
                detail = f"For {fy_label} {both} ({gap * 100:.1f}% apart). Close, but not identical."
            else:
                status = "fail" if (gap > REVENUE_FAIL_GAP and not loose_revenue) else "warn"
                title = "Sales: Yahoo's figure is not the one in the filing"
                detail = (f"For {fy_label} {both}. Companies can state sales in more than one way — before or after "
                          "royalties and sales taxes, and for banks, insurers and property companies with or without "
                          "interest and other income. Figures that depend on sales are on Yahoo's basis.")
                if gap > BLOCKING_GAP and not loose_revenue:
                    core_gaps.append(TrustCheck(id="official_revenue", group="official", title=title))
        elif status == "warn":
            title = f"{noun}: close to the official filing"
            detail = f"For {fy_label} {both} ({gap * 100:.1f}% apart). Close, but not identical."
        elif status == "fail":
            title = f"{noun}: differ{'' if plural else 's'} from the official filing"
            detail = (f"For {fy_label} {both} ({gap * 100:.0f}% apart). The data Yahoo supplied does not agree with "
                      "what the company filed.")
        check = TrustCheck(id=f"official_{item}", group="official", status=status, title=title, detail=detail,   # type: ignore[arg-type]
                           ours=show(ours), reference=show(best.value))
        if core and item != "revenue" and gap > BLOCKING_GAP:
            core_gaps.append(check)
        checks.append(check)
    # One figure far from the filing is usually a difference of definition. Two or more means the data
    # set itself is wrong (another company, another currency, another year): the answer must be withheld.
    if len(core_gaps) >= 2:
        for check in checks:
            if any(check.id == gap_check.id for gap_check in core_gaps):
                check.status, check.critical = "fail", True

    # ---- the latest quarter
    quarter_cols = st.cols[("I", "Q")]
    if quarter_cols and quarter_cols[0] > column:
        q = quarter_cols[0]
        compared: dict[str, tuple[float, float, float]] = {}
        for item, yahoo_item, noun in (("revenue", "revenue", "sales"), ("net_income", "net_income", "profit")):
            ours = st.cell(yahoo_item, "Q", q)
            candidates = in_currency(official.quarter(item, q.date()))
            if ours is None or not candidates:
                continue
            gap, best = _closest(ours, candidates)      # type: ignore[misc]
            compared[noun] = (gap, ours, best.value)
        if compared:
            when = f"the three months to {_day(q.date())}"
            profit, sales = compared.get("profit"), compared.get("sales")
            names = " and ".join(compared)
            if all(row[0] <= MATCH for row in compared.values()):
                status, title = "pass", "The latest quarter matches the official filing"
                detail = f"{names.capitalize()} for {when} are the same as in the company's quarterly filing."
            elif profit is not None and profit[0] > CLOSE:
                status, title = "fail", "The latest quarter differs from the official filing"
                detail = (f"For {when}, profit is {fmt.money(profit[1], fin, 2)} in the scanner's data and "
                          f"{fmt.money(profit[2], fin, 2)} in the filing ({profit[0] * 100:.0f}% apart).")
            else:
                worst_name, worst = max(compared.items(), key=lambda kv: kv[1][0])
                status, title = "warn", "The latest quarter: close to the official filing"
                detail = (f"For {when}, {worst_name} is {fmt.money(worst[1], fin, 2)} in the scanner's data and "
                          f"{fmt.money(worst[2], fin, 2)} in the filing ({worst[0] * 100:.1f}% apart)."
                          + (" Profit matches; sales can be stated in more than one way." if sales is not None and profit is not None
                             and profit[0] <= MATCH else ""))
            checks.append(TrustCheck(id="official_quarter", group="official", status=status, title=title, detail=detail))   # type: ignore[arg-type]

    # ---- is Yahoo behind the filings?
    newest_filed, ours_newest = official.latest_balance_date(), st.mrq_date()
    if newest_filed is not None and ours_newest is not None:
        behind = (newest_filed - ours_newest.date()).days
        if behind > 20:
            checks.append(TrustCheck(
                id="official_fresh", group="freshness", status="warn", title="Newer results exist than the ones used here",
                detail=(f"The company has filed results up to {_day(newest_filed)}, but Yahoo's statements stop at "
                        f"{_day(ours_newest.date())}. This report is missing the latest period.")))
        elif behind >= -20:
            checks.append(TrustCheck(
                id="official_fresh", group="freshness", status="pass", title="Uses the company's latest filed results",
                detail=f"The newest results on file with the regulator (to {_day(newest_filed)}) are the ones this report uses."))

    # ---- share count on the cover page of the latest filing (only when that filing is recent)
    ours_shares = finite(company.info.get("sharesOutstanding")) or company.shares_outstanding
    if official.shares and ours_shares and not company.profile.is_foreign_issuer:
        latest = max(official.shares, key=lambda v: v.end)
        gap = _gap(ours_shares, latest.value)
        if (company.as_of.date() - latest.end).days <= SHARES_MAX_AGE_DAYS:
            if gap <= 0.03:
                checks.append(TrustCheck(
                    id="official_shares", group="official", status="pass", title="Share count matches the official filing",
                    detail=f"{fmt.compact(ours_shares, 2)} shares, as stated on the cover of the latest filing.",
                    ours=fmt.compact(ours_shares, 2), reference=fmt.compact(latest.value, 2)))
            elif gap <= 0.15:
                # Further apart than this is a second share class or a depositary-receipt ratio, not an error.
                checks.append(TrustCheck(
                    id="official_shares", group="official", status="warn", title="Share count: not the figure in the filing",
                    detail=(f"The scanner used {fmt.compact(ours_shares, 2)} shares; the latest filing ({_day(latest.end)}) "
                            f"states {fmt.compact(latest.value, 2)}. Buybacks, newly issued shares or shares held in "
                            "trust can explain a gap this size."),
                    ours=fmt.compact(ours_shares, 2), reference=fmt.compact(latest.value, 2)))
    return checks, source


# ============================================================================================ internal
def _business_days_between(start: date, end: date) -> int:
    if end <= start:
        return 0
    return max(len(pd.bdate_range(start, end)) - 1, 0)


def internal_checks(company: CompanyData, st: Statements, facts: Facts, coverage: float) -> list[TrustCheck]:
    """Checks that need nothing but the data itself."""
    checks: list[TrustCheck] = []
    profile = company.profile
    fin, trade = profile.financial_currency, profile.currency
    today = company.as_of.date()

    def add(id: str, group: str, status: str, title: str, detail: str, *, critical: bool = False,
            ours: Optional[str] = None, reference: Optional[str] = None) -> None:
        checks.append(TrustCheck(id=id, group=group, status=status, title=title, detail=detail,     # type: ignore[arg-type]
                                 critical=critical and status == "fail", ours=ours, reference=reference))

    # ---- impossible values
    problems: list[str] = []
    price = company.price
    if price is None or price <= 0:
        problems.append("there is no valid share price")
    assets = st.bal("total_assets")
    if assets is not None and assets <= 0:
        problems.append("total assets are zero or negative")
    revenue, gross = st.cur("revenue"), st.gross_profit(st.p_income)
    if revenue is not None and gross is not None and revenue > 0 and gross > revenue * 1.001:
        problems.append("gross profit is larger than sales")
    shares = company.shares_outstanding
    if shares is not None and shares <= 0:
        problems.append("the share count is zero or negative")
    future = [c for key in (("I", "A"), ("I", "Q"), ("B", "Q")) for c in st.cols[key] if c.date() > today]
    if future:
        problems.append(f"a statement is dated in the future ({future[0].date()})")
    if problems:
        add("sane", "internal", "fail", "The data contains impossible values",
            "Found: " + "; ".join(problems) + ". Numbers like these mean the data feed is broken for this company.", critical=True)
    else:
        add("sane", "internal", "pass", "No impossible values",
            "Price, sales, assets and share count are all in a believable range, and no statement is dated in the future.")

    # ---- price freshness and consistency
    if len(company.prices):
        last_bar = company.prices.index[-1].date()
        gap_days = _business_days_between(last_bar, today)
        last_close = finite(company.prices["Close"].iloc[-1])
        drift = abs(price / last_close - 1.0) if price and last_close else None
        if gap_days > PRICE_DEAD_DAYS:
            add("price", "freshness", "fail", "The share price is out of date",
                f"The last price on record is from {_day(last_bar)}, {gap_days} trading days ago. The shares may be "
                "halted or delisted.", critical=True)
        elif drift is not None and drift > 0.25:
            add("price", "freshness", "fail", "Two price sources disagree",
                f"The quote says {fmt.price(price, trade)} but the last bar of the price history closed at "
                f"{fmt.price(last_close, trade)}. A share split or a bad quote would cause this.", critical=True)
        elif gap_days > PRICE_STALE_DAYS:
            add("price", "freshness", "warn", "The share price may be stale",
                f"The last price on record is from {_day(last_bar)}, {gap_days} trading days ago.")
        else:
            add("price", "freshness", "pass", "The share price is current",
                f"Last traded price {fmt.price(price, trade)}, from {_day(last_bar)}.")
    else:
        add("price", "freshness", "fail", "No price history", "Yahoo returned no price history for this company.", critical=True)

    # ---- statement freshness
    mrq = st.mrq_date()
    if mrq is None:
        add("statements", "freshness", "fail", "No financial statements",
            "Yahoo returned no balance sheet for this company, so its finances cannot be judged.", critical=True)
    else:
        age = (today - mrq.date()).days
        if age > STATEMENT_FAIL_DAYS:
            add("statements", "freshness", "fail", "The financial statements are old",
                f"The newest statements are for the period ending {_day(mrq.date())}, {age} days ago. "
                "A lot can change in that time.")
        elif age > STATEMENT_WARN_DAYS:
            add("statements", "freshness", "warn", "The financial statements are getting old",
                f"The newest statements are for the period ending {_day(mrq.date())}, {age} days ago. "
                "Newer results are probably due soon.")
        else:
            add("statements", "freshness", "pass", "The financial statements are recent",
                f"The newest statements are for the period ending {_day(mrq.date())}.")

    # ---- the balance sheet adds up
    liabilities = st.bal("total_liabilities")
    equity_total = st.bal("equity_total") if st.bal("equity_total") is not None else st.bal("equity_stockholders")
    if assets and liabilities is not None and equity_total is not None:
        gap = _gap(assets, liabilities + equity_total)
        detail = (f"Assets {fmt.money(assets, fin, 2)} = what it owes {fmt.money(liabilities, fin, 2)} + what belongs "
                  f"to owners {fmt.money(equity_total, fin, 2)}.")
        if gap <= MATCH:
            add("balance", "internal", "pass", "The balance sheet adds up", detail)
        else:
            add("balance", "internal", "warn" if gap <= CLOSE else "fail", "The balance sheet does not add up",
                f"Assets are {fmt.money(assets, fin, 2)}, but debts plus owners' share come to "
                f"{fmt.money(liabilities + equity_total, fin, 2)} ({gap * 100:.1f}% apart). In correct accounts these are equal.",
                critical=gap > BLOCKING_GAP)
    else:
        add("balance", "internal", "skip", "Balance sheet: could not be checked",
            "Yahoo's balance sheet is missing total assets, liabilities or equity.")

    # ---- market value = price x shares
    cap = finite(company.info.get("marketCap"))
    if cap and price and shares:
        gap = _gap(cap, price * shares)
        if gap <= 0.05:
            add("market_value", "internal", "pass", "Company value = share price x number of shares",
                f"{fmt.price(price, trade)} x {fmt.compact(shares, 2)} shares = {fmt.money(price * shares, trade, 2)}, "
                "in line with the quoted market value.")
        else:
            add("market_value", "internal", "warn" if gap <= 0.25 else "fail", "Company value and share count disagree",
                f"The quoted market value is {fmt.money(cap, trade, 2)}, but price x shares gives "
                f"{fmt.money(price * shares, trade, 2)} ({gap * 100:.0f}% apart). More than one class of share can "
                "cause this; so can a stale share count.")
    else:
        add("market_value", "internal", "skip", "Company value: could not be checked",
            "The quoted market value or the share count is missing.")

    # ---- the last twelve months add up (two separate Yahoo data sets)
    ttm_sum = st.ttm("revenue") if st.ttm_mode("I") == "sum4" else None
    yahoo_ttm = None
    frame = st.frame("I", "T")
    end = st.ttm_end("I")
    if frame is not None and end is not None and abs((frame.columns[0] - end).days) <= 10:
        for row in ("Total Revenue", "Operating Revenue"):
            if row in frame.index:
                yahoo_ttm = finite(frame.at[row, frame.columns[0]])
                if yahoo_ttm is not None:
                    break
    if ttm_sum and yahoo_ttm:
        gap = _gap(ttm_sum, yahoo_ttm)
        if gap <= 0.02:
            add("ttm", "internal", "pass", "The last four quarters add up",
                f"Sales of the last four quarters total {fmt.money(ttm_sum, fin, 2)}, the same as the twelve-month figure.")
        else:
            add("ttm", "internal", "warn" if gap <= 0.08 else "fail", "The last four quarters do not add up",
                f"The four quarters total {fmt.money(ttm_sum, fin, 2)}, but the twelve-month figure is "
                f"{fmt.money(yahoo_ttm, fin, 2)} ({gap * 100:.1f}% apart). A quarter may be missing or counted twice.")

    # ---- profit / shares = earnings per share
    net = st.fy("net_income_common", 0) if st.fy("net_income_common", 0) is not None else st.fy("net_income", 0)
    diluted, eps = st.fy("shares_diluted", 0), st.fy("eps_diluted", 0)
    if net is not None and diluted and eps is not None and abs(eps) >= 0.10 and not profile.is_foreign_issuer:
        implied = net / diluted
        gap = _gap(implied, eps)
        if gap <= 0.06:
            add("eps", "internal", "pass", "Profit per share is consistent",
                f"Profit {fmt.money(net, fin, 2)} divided by {fmt.compact(diluted, 2)} shares gives "
                f"{fmt.price(implied, fin)} a share, matching the reported {fmt.price(eps, fin)}.")
        else:
            add("eps", "internal", "warn" if gap <= 0.25 else "fail", "Profit per share is inconsistent",
                f"Profit divided by the share count gives {fmt.price(implied, fin)} a share, but the reported figure is "
                f"{fmt.price(eps, fin)}. A share split recorded on one figure and not the other would cause this.")

    # ---- share splits
    recent_splits = company.splits[company.splits.index >= pd.Timestamp(today) - pd.Timedelta(days=370)] if len(company.splits) else []
    if len(recent_splits):
        when, ratio = recent_splits.index[-1].date(), float(recent_splits.iloc[-1])
        add("split", "internal", "warn", "The shares were split recently",
            f"A {ratio:g}-for-1 split took effect on {_day(when)}. Data providers sometimes mix figures from before "
            "and after a split, so treat per-share history with extra care.")

    # ---- currency
    if company.same_currency:
        add("currency", "internal", "pass", "One currency throughout", f"The company reports and trades in {trade}.")
    elif company.fx_fin_to_trade:
        add("currency", "internal", "pass", "Currencies are converted",
            f"It reports in {fin} and trades in {trade}; figures are converted at 1 {fin} = {company.fx_fin_to_trade:.4f} {trade}.")
    else:
        add("currency", "internal", "fail", "Currencies could not be converted",
            f"It reports in {fin} but trades in {trade}, and no exchange rate was available. Every figure that compares "
            "the share price with the accounts is unusable.", critical=True)

    # ---- enough history, enough data
    years = st.n_years("I")
    if years >= 3:
        add("history", "internal", "pass", "Enough history to judge", f"{years} fiscal years of statements are available.")
    else:
        add("history", "internal", "warn", "Very little history",
            f"Only {years} fiscal year{'s' if years != 1 else ''} of statements are available — too little to judge "
            "whether results are steady.")
    missing = sorted(name for name in company.errors if name.startswith(("income", "balance", "cashflow", "history")))
    if coverage >= 0.80 and not missing:
        add("complete", "internal", "pass", "The data is complete",
            f"{coverage * 100:.0f}% of the figures the score needs were available.")
    else:
        add("complete", "internal", "warn" if coverage >= 0.60 else "fail", "Some data is missing",
            f"Only {coverage * 100:.0f}% of the figures the score needs were available"
            + (f"; Yahoo did not return: {', '.join(missing)}." if missing else "."))
    return checks
