"""Statement access: canonical line items, usable periods, TTM windows, and every base quantity.

``Statements`` wraps one ``CompanyData`` and answers questions like "TTM revenue", "net debt at the
most recent quarter", "operating income in fiscal year -2" — always with explicit period keys and
never guessing: an item that is not there is ``None``.

Period keys
    flows     ``"TTM"`` or an int ``k`` meaning fiscal year FY-k (0 = latest reported fiscal year)
    balances  ``"MRQ"`` (most recent balance sheet), ``"YAGO"`` (one year before MRQ) or an int ``k``

All money values are in the company's financial (reporting) currency.
"""

from __future__ import annotations

from typing import Callable, Optional, Union

import pandas as pd

from nrscanner.datatypes import CompanyData, finite

FlowPeriod = Union[str, int]
BalancePoint = Union[str, int]

TTM_GAP_MIN_DAYS, TTM_GAP_MAX_DAYS = 75, 105        # spacing between consecutive quarter ends
YOY_GAP_MIN_DAYS, YOY_GAP_MAX_DAYS = 350, 380       # spacing between a quarter and its year-ago quarter
TTM_MIN_LEAD_DAYS = 45                              # TTM must end at least this long after FY0 to be "newer"
TTM_SANITY_LO, TTM_SANITY_HI = 0.40, 2.50           # TTM revenue / FY0 revenue must lie inside
OPERATING_CASH_PCT_REVENUE = 0.02                   # cash needed to run the business; the rest is excess
IC_MIN_PCT_ASSETS = 0.10                            # invested capital below this share of assets => ROIC n/m
TAX_MIN, TAX_MAX = 0.10, 0.35
TAX_STATUTORY = {"United States": 0.21, "Canada": 0.265}
TAX_STATUTORY_DEFAULT = 0.25

# Canonical line items: id -> (statement, [ordered Yahoo row names], zero_if_missing)
# statement: I = income, B = balance sheet, C = cash flow. ``zero_if_missing`` marks items whose absence
# means "the company has none" (R&D, goodwill, buybacks) rather than "unknown".
ITEMS: dict[str, tuple[str, list[str], bool]] = {
    # ---- income
    "revenue": ("I", ["Total Revenue", "Operating Revenue"], False),
    "cost_of_revenue": ("I", ["Cost Of Revenue", "Reconciled Cost Of Revenue"], False),
    "gross_profit_row": ("I", ["Gross Profit"], False),
    "operating_income_row": ("I", ["Operating Income", "Total Operating Income As Reported"], False),
    "ebit_row": ("I", ["EBIT"], False),
    "ebitda_norm_row": ("I", ["Normalized EBITDA", "EBITDA"], False),
    "rd": ("I", ["Research And Development"], True),
    "sga": ("I", ["Selling General And Administration"], False),
    "da_is": ("I", ["Reconciled Depreciation"], False),
    "interest_expense": ("I", ["Interest Expense", "Interest Expense Non Operating"], False),
    "interest_income": ("I", ["Interest Income", "Interest Income Non Operating"], False),
    "net_interest_income": ("I", ["Net Interest Income"], False),
    "pretax_income": ("I", ["Pretax Income"], False),
    "tax_provision": ("I", ["Tax Provision"], False),
    "net_income": ("I", ["Net Income", "Net Income From Continuing And Discontinued Operation"], False),
    "net_income_common": ("I", ["Net Income Common Stockholders", "Diluted NI Availto Com Stockholders"], False),
    "net_income_cont": ("I", ["Net Income From Continuing Operation Net Minority Interest",
                              "Net Income Continuous Operations"], False),
    "preferred_dividends": ("I", ["Preferred Stock Dividends"], True),
    "eps_diluted": ("I", ["Diluted EPS", "Basic EPS"], False),
    "shares_diluted": ("I", ["Diluted Average Shares", "Basic Average Shares"], False),
    "unusual_items": ("I", ["Total Unusual Items", "Total Unusual Items Excluding Goodwill",
                            "Special Income Charges"], True),
    "claims": ("I", ["Net Policyholder Benefits And Claims", "Loss Adjustment Expense"], False),
    # ---- balance sheet
    "total_assets": ("B", ["Total Assets"], False),
    "current_assets": ("B", ["Current Assets"], False),
    "current_liabilities": ("B", ["Current Liabilities"], False),
    "cash": ("B", ["Cash And Cash Equivalents", "Cash Cash Equivalents And Federal Funds Sold", "Cash Financial"], False),
    "cash_sti_row": ("B", ["Cash Cash Equivalents And Short Term Investments"], False),
    "short_term_investments": ("B", ["Other Short Term Investments"], True),
    "receivables": ("B", ["Accounts Receivable", "Receivables"], False),
    "inventory": ("B", ["Inventory"], True),
    "net_ppe": ("B", ["Net PPE"], False),
    "gross_ppe": ("B", ["Gross PPE"], False),
    "goodwill": ("B", ["Goodwill"], True),
    "goodwill_intangibles_row": ("B", ["Goodwill And Other Intangible Assets"], False),
    "other_intangibles": ("B", ["Other Intangible Assets"], True),
    "total_liabilities": ("B", ["Total Liabilities Net Minority Interest"], False),
    "total_debt_row": ("B", ["Total Debt"], False),
    "ltd_incl_leases": ("B", ["Long Term Debt And Capital Lease Obligation"], False),
    "current_debt_incl_leases": ("B", ["Current Debt And Capital Lease Obligation"], False),
    "long_term_debt": ("B", ["Long Term Debt"], True),
    "current_debt": ("B", ["Current Debt"], True),
    "lease_obligations": ("B", ["Capital Lease Obligations"], True),
    "equity_common": ("B", ["Common Stock Equity"], False),
    "equity_stockholders": ("B", ["Stockholders Equity"], False),
    "equity_total": ("B", ["Total Equity Gross Minority Interest"], False),
    "minority_interest": ("B", ["Minority Interest"], True),
    "preferred_equity": ("B", ["Preferred Stock Equity", "Preferred Stock"], True),
    "retained_earnings": ("B", ["Retained Earnings"], False),
    "tangible_book_row": ("B", ["Tangible Book Value"], False),
    "working_capital_row": ("B", ["Working Capital"], False),
    "shares_period_end": ("B", ["Ordinary Shares Number", "Share Issued"], False),
    "payables": ("B", ["Accounts Payable", "Payables"], False),
    # ---- cash flow
    "ocf": ("C", ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities"], False),
    "capex_row": ("C", ["Capital Expenditure", "Capital Expenditure Reported", "Purchase Of PPE",
                        "Net PPE Purchase And Sale"], False),
    "fcf_row": ("C", ["Free Cash Flow"], False),
    "sbc": ("C", ["Stock Based Compensation"], True),
    "dividends_paid_row": ("C", ["Cash Dividends Paid"], False),
    "common_dividends_row": ("C", ["Common Stock Dividend Paid"], False),
    "preferred_dividends_paid": ("C", ["Preferred Stock Dividend Paid"], True),
    "buybacks_row": ("C", ["Repurchase Of Capital Stock", "Common Stock Payments"], True),
    "issuance_row": ("C", ["Issuance Of Capital Stock", "Common Stock Issuance"], True),
    "acquisitions_row": ("C", ["Purchase Of Business"], True),
    "da_cf": ("C", ["Depreciation Amortization Depletion", "Depreciation And Amortization"], False),
    "operating_gains_losses": ("C", ["Operating Gains Losses"], True),
    "gain_on_sale_ppe": ("C", ["Gain Loss On Sale Of PPE"], True),
    "interest_paid": ("C", ["Interest Paid Supplemental Data"], False),
}

# A column is usable only if at least one of these anchor rows has a number in it.
ANCHORS = {"I": ["Total Revenue", "Net Income", "Pretax Income"], "B": ["Total Assets"],
           "C": ["Operating Cash Flow", "Net Income From Continuing Operations", "Free Cash Flow"]}
_KIND = {"I": "income", "B": "balance", "C": "cashflow"}


class Statements:
    """Canonical, period-explicit view of one company's financial statements."""

    def __init__(self, company: CompanyData):
        self.company = company
        self.info = company.info
        self.cols: dict[tuple[str, str], list[pd.Timestamp]] = {}
        for st in "IBC":
            for fq in ("A", "Q"):
                self.cols[(st, fq)] = self._usable(st, fq)
        self._ttm = {st: self._ttm_window(st) for st in "IC"}

    # ---------------------------------------------------------------------------------- frames
    def frame(self, st: str, fq: str) -> Optional[pd.DataFrame]:
        """fq: 'A' annual | 'Q' quarterly | 'T' Yahoo trailing-twelve-months (income / cash flow only)."""
        if fq == "T" and st == "B":
            return None
        freq = {"A": "annual", "Q": "quarterly", "T": "ttm"}[fq]
        frame = self.company.statement(_KIND[st], freq)
        return frame if frame is not None and frame.shape[0] and frame.shape[1] else None

    def _usable(self, st: str, fq: str) -> list[pd.Timestamp]:
        frame = self.frame(st, fq)
        if frame is None:
            return []
        out = []
        for column in frame.columns:
            if any(a in frame.index and finite(frame.at[a, column]) is not None for a in ANCHORS[st]):
                out.append(column)
        return sorted(out, reverse=True)

    def cell(self, item: str, fq: str, column: pd.Timestamp) -> Optional[float]:
        st, rows, zero = ITEMS[item]
        frame = self.frame(st, fq)
        if frame is None or column not in frame.columns:
            return None
        for row in rows:
            if row in frame.index:
                value = finite(frame.at[row, column])
                if value is not None:
                    return value
        return 0.0 if zero else None

    def has_row(self, item: str) -> bool:
        """True when any of the item's rows exists in the annual or quarterly statement."""
        st, rows, _ = ITEMS[item]
        for fq in ("A", "Q"):
            frame = self.frame(st, fq)
            if frame is not None and any(r in frame.index for r in rows):
                return True
        return False

    # ------------------------------------------------------------------------------------- TTM
    def _ttm_window(self, st: str) -> Optional[tuple[str, object]]:
        """('sum4', [4 quarter columns]) | ('yahoo', end date) | None (use the last fiscal year)."""
        quarters = self.cols[(st, "Q")]
        annual = self.cols[(st, "A")]
        fy0 = annual[0] if annual else None
        if len(quarters) >= 4:
            window = quarters[:4]
            contiguous = all(TTM_GAP_MIN_DAYS <= (a - b).days <= TTM_GAP_MAX_DAYS
                             for a, b in zip(window[:-1], window[1:]))
            if contiguous:
                if fy0 is not None and (window[0] - fy0).days < TTM_MIN_LEAD_DAYS:
                    return None            # quarterlies do not reach past the last fiscal year
                return ("sum4", window)
        frame = self.frame(st, "T")        # Yahoo's own TTM frame: only when the quarterly frame has a gap
        if frame is not None and quarters:
            end = frame.columns[0]
            if (quarters[0] - end).days <= 10 and (fy0 is None or (end - fy0).days >= TTM_MIN_LEAD_DAYS):
                return ("yahoo", end)
        return None

    def ttm_end(self, st: str = "I") -> Optional[pd.Timestamp]:
        window = self._ttm.get(st)
        if not window:
            return None
        return window[1][0] if window[0] == "sum4" else window[1]   # type: ignore[index,return-value]

    def ttm_mode(self, st: str = "I") -> Optional[str]:
        window = self._ttm.get(st)
        return window[0] if window else None

    def _yahoo_ttm(self, item: str, end: pd.Timestamp) -> Optional[float]:
        st, rows, _ = ITEMS[item]
        frame = self.frame(st, "T")
        if frame is None or abs((frame.columns[0] - end).days) > 10:
            return None
        for row in rows:
            if row in frame.index:
                value = finite(frame.at[row, frame.columns[0]])
                if value is not None:
                    return value
        return None

    def ttm(self, item: str) -> Optional[float]:
        st, _, zero = ITEMS[item]
        window = self._ttm.get(st)
        if not window:
            return None
        if window[0] == "sum4":
            columns = window[1]                                        # type: ignore[assignment]
            values = [self.cell(item, "Q", c) for c in columns]       # type: ignore[union-attr]
            if all(v is not None for v in values):
                return float(sum(values))                              # type: ignore[arg-type]
            return self._yahoo_ttm(item, columns[0])                   # type: ignore[index]
        value = self._yahoo_ttm(item, window[1])                       # type: ignore[arg-type]
        return 0.0 if (value is None and zero) else value

    def prior_ttm(self, item: str) -> Optional[float]:
        """The TTM figure one year earlier (quarters 5-8), when 8 contiguous quarters exist. Rare on Yahoo."""
        st, _, _ = ITEMS[item]
        quarters = self.cols[(st, "Q")]
        if len(quarters) < 8:
            return None
        window = quarters[4:8]
        if not all(TTM_GAP_MIN_DAYS <= (a - b).days <= TTM_GAP_MAX_DAYS for a, b in zip(quarters[3:7], quarters[4:8])):
            return None
        values = [self.cell(item, "Q", c) for c in window]
        return float(sum(values)) if all(v is not None for v in values) else None   # type: ignore[arg-type]

    def fy(self, item: str, k: int = 0) -> Optional[float]:
        st, _, _ = ITEMS[item]
        columns = self.cols[(st, "A")]
        return self.cell(item, "A", columns[k]) if k < len(columns) else None

    def fy_date(self, st: str = "I", k: int = 0) -> Optional[pd.Timestamp]:
        columns = self.cols[(st, "A")]
        return columns[k] if k < len(columns) else None

    def n_years(self, st: str = "I") -> int:
        return len(self.cols[(st, "A")])

    def years_between(self, k0: int, k1: int, st: str = "I") -> Optional[float]:
        a, b = self.fy_date(st, k0), self.fy_date(st, k1)
        return None if a is None or b is None else (a - b).days / 365.25

    def aligned(self) -> bool:
        """Income and cash-flow TTM windows end on the same quarter (within 10 days)."""
        a, c = self.ttm_end("I"), self.ttm_end("C")
        return a is not None and c is not None and abs((a - c).days) <= 10

    @property
    def basis(self) -> str:
        """'TTM' when a trustworthy trailing-twelve-month income window exists, else 'FY0'."""
        ttm_rev, fy_rev = self.ttm("revenue"), self.fy("revenue", 0)
        if ttm_rev is None and self.ttm("net_income") is None:
            return "FY0"
        if ttm_rev is not None and fy_rev and fy_rev > 0 and not (TTM_SANITY_LO <= ttm_rev / fy_rev <= TTM_SANITY_HI):
            return "FY0"
        return "TTM"

    @property
    def cf_basis(self) -> str:
        """Basis for cash-flow items: TTM only when the cash-flow window matches the income window."""
        if self.basis == "TTM" and self.aligned() and self.ttm("ocf") is not None:
            return "TTM"
        return "FY0"

    def period_label(self, basis: Optional[str] = None, st: str = "I") -> str:
        basis = basis or self.basis
        if basis == "TTM":
            end = self.ttm_end(st)
            return f"TTM to {str(end)[:10]}" if end is not None else "TTM"
        end = self.fy_date(st, 0)
        return f"FY{end.year} (ended {str(end)[:10]})" if end is not None else "n/a"

    @property
    def basis_note(self) -> str:
        if self.basis == "TTM":
            mode = self.ttm_mode("I")
            return "sum of the last 4 reported quarters" if mode == "sum4" else "Yahoo trailing-twelve-month statement"
        return "latest fiscal year (no complete, newer set of 4 quarters)"

    def cur(self, item: str) -> Optional[float]:
        """Current-period flow: TTM when the basis is TTM, otherwise the latest fiscal year."""
        st = ITEMS[item][0]
        basis = self.cf_basis if st == "C" else self.basis
        return self.ttm(item) if basis == "TTM" else self.fy(item, 0)

    def flow(self, item: str, p: FlowPeriod) -> Optional[float]:
        return self.ttm(item) if p == "TTM" else self.fy(item, int(p))

    @property
    def p_income(self) -> FlowPeriod:
        return "TTM" if self.basis == "TTM" else 0

    @property
    def p_cash(self) -> FlowPeriod:
        return "TTM" if self.cf_basis == "TTM" else 0

    # ---------------------------------------------------------------------------- quarter helpers
    def q(self, item: str, k: int = 0) -> Optional[float]:
        st, _, _ = ITEMS[item]
        columns = self.cols[(st, "Q")]
        return self.cell(item, "Q", columns[k]) if k < len(columns) else None

    def q_yoy_pair(self, item: str) -> tuple[Optional[float], Optional[float]]:
        """(latest quarter, the same quarter a year earlier) — (x, None) when no year-ago quarter exists."""
        st, _, _ = ITEMS[item]
        columns = self.cols[(st, "Q")]
        if not columns:
            return None, None
        latest = columns[0]
        for column in columns[1:]:
            if YOY_GAP_MIN_DAYS <= (latest - column).days <= YOY_GAP_MAX_DAYS:
                return self.cell(item, "Q", latest), self.cell(item, "Q", column)
        return self.cell(item, "Q", latest), None

    # --------------------------------------------------------------------------- balance points
    def mrq_col(self) -> Optional[tuple[str, pd.Timestamp]]:
        quarters, annual = self.cols[("B", "Q")], self.cols[("B", "A")]
        if quarters and annual:
            return ("Q", quarters[0]) if quarters[0] >= annual[0] else ("A", annual[0])
        if quarters:
            return ("Q", quarters[0])
        if annual:
            return ("A", annual[0])
        return None

    def mrq_date(self) -> Optional[pd.Timestamp]:
        ref = self.mrq_col()
        return ref[1] if ref else None

    def year_ago_col(self) -> Optional[tuple[str, pd.Timestamp]]:
        ref = self.mrq_col()
        if ref is None:
            return None
        date0 = ref[1]
        for column in self.cols[("B", "Q")]:
            if YOY_GAP_MIN_DAYS <= (date0 - column).days <= YOY_GAP_MAX_DAYS:
                return ("Q", column)
        best: Optional[tuple[str, pd.Timestamp]] = None
        for column in self.cols[("B", "A")]:
            gap = (date0 - column).days
            if 270 <= gap <= 460 and (best is None or abs(gap - 365) < abs((date0 - best[1]).days - 365)):
                best = ("A", column)
        return best

    def bal(self, item: str, where: BalancePoint = "MRQ") -> Optional[float]:
        if where == "MRQ":
            ref = self.mrq_col()
        elif where == "YAGO":
            ref = self.year_ago_col()
        else:
            columns = self.cols[("B", "A")]
            ref = ("A", columns[int(where)]) if int(where) < len(columns) else None
        return self.cell(item, ref[0], ref[1]) if ref is not None else None

    def avg_bal(self, fn: Callable[[BalancePoint], Optional[float]], p: FlowPeriod) -> Optional[float]:
        """Average of a balance quantity over the flow period ``p`` (end + start) / 2; end alone if no start."""
        end, start = (fn("MRQ"), fn("YAGO")) if p == "TTM" else (fn(int(p)), fn(int(p) + 1))
        if end is None:
            return None
        return (end + start) / 2.0 if start is not None else end

    # ------------------------------------------------------------------------ derived flow items
    def gross_profit(self, p: FlowPeriod) -> Optional[float]:
        value = self.flow("gross_profit_row", p)
        if value is not None:
            return value
        revenue, cost = self.flow("revenue", p), self.flow("cost_of_revenue", p)
        return revenue - cost if revenue is not None and cost is not None else None

    def ebit(self, p: FlowPeriod) -> Optional[float]:
        """Operating income; falls back to EBIT excluding unusual items, then pretax + interest."""
        value = self.flow("operating_income_row", p)
        if value is not None:
            return value
        ebit, unusual = self.flow("ebit_row", p), self.flow("unusual_items", p)
        if ebit is not None:
            return ebit - (unusual or 0.0)
        pretax, interest = self.flow("pretax_income", p), self.flow("interest_expense", p)
        if pretax is not None and interest is not None:
            return pretax + abs(interest) - (unusual or 0.0)
        return None

    def da(self, p: FlowPeriod) -> Optional[float]:
        for item in ("da_cf", "da_is"):
            value = self.flow(item, p)
            if value is not None and value >= 0:
                return value
        return None

    def ebitda(self, p: FlowPeriod) -> Optional[float]:
        ebit, da = self.ebit(p), self.da(p)
        if ebit is not None and da is not None:
            return ebit + da
        return self.flow("ebitda_norm_row", p)

    def capex(self, p: FlowPeriod) -> Optional[float]:
        value = self.flow("capex_row", p)
        return abs(value) if value is not None else None

    def capex_absent(self) -> bool:
        return not self.has_row("capex_row")

    def fcf(self, p: FlowPeriod) -> Optional[float]:
        ocf, capex = self.flow("ocf", p), self.capex(p)
        if ocf is not None and capex is not None:
            return ocf - capex
        if ocf is not None and self.capex_absent():
            return ocf
        return self.flow("fcf_row", p)

    def _cf_has_period(self, p: FlowPeriod) -> bool:
        return (self._ttm["C"] is not None) if p == "TTM" else (int(p) < len(self.cols[("C", "A")]))

    def dividends_paid(self, p: FlowPeriod) -> Optional[float]:
        """Cash dividends paid (positive number); 0.0 when the cash-flow statement exists but shows none."""
        value = self.flow("dividends_paid_row", p)
        if value is None:
            common = self.flow("common_dividends_row", p)
            if common is None:
                return 0.0 if self._cf_has_period(p) else None
            value = abs(common) + abs(self.flow("preferred_dividends_paid", p) or 0.0)
        return abs(value)

    def common_dividends(self, p: FlowPeriod) -> Optional[float]:
        common = self.flow("common_dividends_row", p)
        if common is not None:
            return abs(common)
        total = self.dividends_paid(p)
        if total is None:
            return None
        preferred = abs(self.flow("preferred_dividends_paid", p) or 0.0) or abs(self.flow("preferred_dividends", p) or 0.0)
        return max(total - preferred, 0.0)

    def buybacks(self, p: FlowPeriod) -> Optional[float]:
        value = self.flow("buybacks_row", p)
        return abs(value) if value is not None else None

    def issuance(self, p: FlowPeriod) -> Optional[float]:
        value = self.flow("issuance_row", p)
        return abs(value) if value is not None else None

    def interest_expense(self, p: FlowPeriod) -> Optional[float]:
        value = self.flow("interest_expense", p)
        if value is not None:
            return abs(value)
        value = self.flow("interest_paid", p)
        return abs(value) if value is not None else None

    def net_income_common(self, p: FlowPeriod) -> Optional[float]:
        value = self.flow("net_income_common", p)
        if value is not None:
            return value
        net = self.flow("net_income", p)
        return None if net is None else net - abs(self.flow("preferred_dividends", p) or 0.0)

    def eps(self, p: FlowPeriod) -> Optional[float]:
        """Diluted EPS; when Yahoo omits the row, net income to common / diluted average shares."""
        value = self.flow("eps_diluted", p)
        if value is not None:
            return value
        net = self.net_income_common(p)
        shares = self.flow("shares_diluted", p) if p != "TTM" else (self.q("shares_diluted", 0) or self.fy("shares_diluted", 0))
        if net is None or not shares or shares <= 0:
            return None
        return net / shares

    def ffo(self, p: FlowPeriod) -> Optional[float]:
        """REIT funds from operations (approximation): net income to common + D&A - gains on property sales."""
        net, da = self.net_income_common(p), self.da(p)
        if net is None or da is None:
            return None
        gains = self.flow("gain_on_sale_ppe", p) or 0.0     # cash-flow statement shows gains as a negative add-back
        return net + da + gains

    # --------------------------------------------------------------------- derived balance items
    def cash_sti(self, w: BalancePoint = "MRQ") -> Optional[float]:
        value = self.bal("cash_sti_row", w)
        if value is not None:
            return value
        cash = self.bal("cash", w)
        return None if cash is None else cash + (self.bal("short_term_investments", w) or 0.0)

    def total_debt(self, w: BalancePoint = "MRQ") -> Optional[float]:
        """Interest-bearing debt including lease obligations."""
        value = self.bal("total_debt_row", w)
        if value is not None:
            return value
        long_term, current = self.bal("ltd_incl_leases", w), self.bal("current_debt_incl_leases", w)
        if long_term is not None or current is not None:
            return (long_term or 0.0) + (current or 0.0)
        if self.bal("total_assets", w) is None:
            return None
        return (self.bal("long_term_debt", w) or 0.0) + (self.bal("current_debt", w) or 0.0) \
            + (self.bal("lease_obligations", w) or 0.0)

    def current_debt(self, w: BalancePoint = "MRQ") -> Optional[float]:
        value = self.bal("current_debt_incl_leases", w)
        if value is not None:
            return value
        if self.bal("total_assets", w) is None:
            return None
        return self.bal("current_debt", w) or 0.0

    def net_debt(self, w: BalancePoint = "MRQ") -> Optional[float]:
        debt, cash = self.total_debt(w), self.cash_sti(w)
        return None if debt is None or cash is None else debt - cash

    def equity_common(self, w: BalancePoint = "MRQ") -> Optional[float]:
        value = self.bal("equity_common", w)
        if value is not None:
            return value
        stockholders = self.bal("equity_stockholders", w)
        return None if stockholders is None else stockholders - (self.bal("preferred_equity", w) or 0.0)

    def equity_total(self, w: BalancePoint = "MRQ") -> Optional[float]:
        value = self.bal("equity_total", w)
        if value is not None:
            return value
        stockholders = self.bal("equity_stockholders", w)
        return None if stockholders is None else stockholders + (self.bal("minority_interest", w) or 0.0)

    def goodwill_intangibles(self, w: BalancePoint = "MRQ") -> Optional[float]:
        value = self.bal("goodwill_intangibles_row", w)
        if value is not None:
            return value
        if self.bal("total_assets", w) is None:
            return None
        return (self.bal("goodwill", w) or 0.0) + (self.bal("other_intangibles", w) or 0.0)

    def tangible_book(self, w: BalancePoint = "MRQ") -> Optional[float]:
        equity, intangibles = self.equity_common(w), self.goodwill_intangibles(w)
        if equity is not None and intangibles is not None:
            return equity - intangibles
        return self.bal("tangible_book_row", w)

    def working_capital(self, w: BalancePoint = "MRQ") -> Optional[float]:
        assets, liabilities = self.bal("current_assets", w), self.bal("current_liabilities", w)
        if assets is not None and liabilities is not None:
            return assets - liabilities
        return self.bal("working_capital_row", w)

    def _revenue_for(self, w: BalancePoint) -> Optional[float]:
        """Revenue of the period ending at balance point ``w``."""
        ttm = self.ttm("revenue")
        if w == "MRQ":
            return ttm if ttm is not None else self.fy("revenue", 0)
        if w == "YAGO":
            return self.fy("revenue", 0) if ttm is not None else self.fy("revenue", 1)
        return self.fy("revenue", int(w))

    def invested_capital(self, w: BalancePoint = "MRQ") -> Optional[float]:
        """Debt + total equity - excess cash (cash beyond 2% of revenue). None when not meaningful
        (missing inputs, or below 10% of assets — e.g. equity wiped out by buybacks)."""
        debt, equity, cash = self.total_debt(w), self.equity_total(w), self.cash_sti(w)
        assets = self.bal("total_assets", w)
        if debt is None or equity is None or assets is None:
            return None
        revenue = self._revenue_for(w) or 0.0
        excess = max(0.0, (cash or 0.0) - OPERATING_CASH_PCT_REVENUE * max(revenue, 0.0))
        capital = debt + equity - excess
        return capital if capital >= IC_MIN_PCT_ASSETS * assets else None

    # ------------------------------------------------------------------------------ tax
    def tax_rate(self, floor: float = TAX_MIN) -> tuple[float, str]:
        """(rate, 'effective' | 'statutory'). Effective = tax / pretax, clamped; statutory when pretax <= 0."""
        tax, pretax = self.cur("tax_provision"), self.cur("pretax_income")
        if tax is not None and pretax is not None and pretax > 0:
            return max(floor, min(TAX_MAX, tax / pretax)), "effective"
        return TAX_STATUTORY.get(self.info.get("country"), TAX_STATUTORY_DEFAULT), "statutory"

    # --------------------------------------------------------------------------- yearly series
    def annual_series(self, fn: Callable[[int], Optional[float]], st: str = "I") -> pd.Series:
        """fn(k) for every usable fiscal year, indexed by period end, OLDEST first (NaN where missing)."""
        columns = self.cols[(st, "A")]
        values = [fn(k) for k in range(len(columns))]
        series = pd.Series([float("nan") if v is None else v for v in values], index=columns, dtype=float)
        return series.sort_index()

    def quarterly_series(self, item: str) -> pd.Series:
        st, _, _ = ITEMS[item]
        columns = self.cols[(st, "Q")]
        values = [self.cell(item, "Q", c) for c in columns]
        series = pd.Series([float("nan") if v is None else v for v in values], index=columns, dtype=float)
        return series.sort_index()
