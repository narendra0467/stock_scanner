"""Containers for *fetched* data (the input side of the scanner).

These are plain dataclasses holding pandas objects. They are produced by ``nrscanner.data`` and consumed
by the pure analysis modules (``fundamentals``, ``valuation``, ``technicals``, ``peers.compare``), which
never touch the network. Analysis *results* live in ``nrscanner.models`` (pydantic, JSON-safe).

Currency rule (read this before using any number):

* Statement values and ``info`` money totals (``totalRevenue``, ``freeCashflow``, ``totalDebt``,
  ``totalCash``, ``ebitda``, ``netIncomeToCommon`` ...) are in ``profile.financial_currency``.
* Price, ``marketCap``, ``enterpriseValue``, 52-week range, moving averages, analyst price targets,
  dividends per share and per-share ``info`` fields are in ``profile.currency`` (the trading currency).
* ``CompanyData.to_trade(x)`` converts a financial-currency amount into the trading currency.
  It returns ``None`` when the currencies differ and no FX rate could be fetched.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Optional, Sequence

import pandas as pd

# ``info`` keys that Yahoo reports in percent units (2.44 == 2.44%) while most ratios are fractions.
PERCENT_UNIT_INFO_KEYS = frozenset({"dividendYield", "fiveYearAvgDividendYield", "debtToEquity"})

US_EXCHANGES = frozenset({"NMS", "NGM", "NCM", "NYQ", "ASE", "PCX", "BTS", "NAS", "NYS"})
US_OTC_EXCHANGES = frozenset({"PNK", "OQB", "OQX", "OEM", "OTC", "YHD"})
CA_EXCHANGES = frozenset({"TOR", "VAN", "CNQ", "NEO"})

PRICE_COLUMNS = ("Open", "High", "Low", "Close", "AdjClose", "Volume")


def finite(value: Any) -> Optional[float]:
    """Return ``value`` as a finite float, or None for None / NaN / inf / non-numeric."""
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


@dataclass
class Profile:
    symbol: str
    name: str
    quote_type: str                      # EQUITY, ETF, MUTUALFUND, CRYPTOCURRENCY, ...
    exchange: str                        # Yahoo exchange code: NMS, NYQ, TOR, VAN, CNQ, NEO, PNK ...
    exchange_name: Optional[str]
    market: str                          # listing venue: "US" | "CA" | "OTHER"
    country: Optional[str]               # company domicile as reported by Yahoo
    currency: str                        # trading currency
    financial_currency: str              # reporting currency of the statements
    sector: Optional[str] = None
    industry: Optional[str] = None
    sector_key: Optional[str] = None     # e.g. "technology"
    industry_key: Optional[str] = None   # e.g. "semiconductors"
    summary: Optional[str] = None
    website: Optional[str] = None
    employees: Optional[int] = None
    first_trade_date: Optional[date] = None
    is_otc: bool = False
    is_cdr: bool = False                 # Canadian Depositary Receipt of a foreign company
    is_preferred: bool = False
    is_foreign_issuer: bool = False      # domiciled outside the US and Canada (ADR-like)

    @property
    def is_operating_company(self) -> bool:
        """True for an ordinary common share we can analyse (not a fund, CDR, preferred, crypto...)."""
        return self.quote_type == "EQUITY" and not self.is_cdr and not self.is_preferred


@dataclass
class ExtendedQuote:
    """The latest pre-market or after-hours trade (US listings; Canadian exchanges have no such session)."""

    session: str                         # "pre" | "post"
    price: float                         # trading currency
    change_pct: float                    # vs the last regular-session close, fraction
    time: datetime                       # UTC

    @property
    def label(self) -> str:
        return "Pre-market" if self.session == "pre" else "After hours"


@dataclass
class OptionsSnapshot:
    """Summary of the listed options nearest to ~30 days out (US listings only)."""

    expiry: date
    days_to_expiry: int
    atm_strike: float
    atm_iv: Optional[float]              # annualised implied volatility, fraction (0.55 == 55%)
    implied_move_pct: Optional[float]    # ATM straddle mid / price, fraction, through ``expiry``
    put_call_oi_ratio: Optional[float]
    put_call_volume_ratio: Optional[float]
    total_open_interest: Optional[int]


@dataclass
class CompanyData:
    """Everything fetched for one listing, normalised but not interpreted."""

    symbol: str
    as_of: datetime                      # UTC, when the bundle was assembled
    profile: Profile
    info: dict[str, Any]                 # raw Yahoo ``info`` (units as Yahoo reports them — see info_frac)

    # FX: multiply a financial-currency amount by this to express it in the trading currency.
    fx_fin_to_trade: Optional[float] = 1.0
    fx_history: Optional[pd.Series] = None   # daily closes of the same rate (None when currencies match)

    # Statements. index = Yahoo line-item names, columns = period-end Timestamps, NEWEST FIRST.
    # Values in financial currency. Cells may be NaN; frames may be empty (never None).
    income_a: pd.DataFrame = field(default_factory=pd.DataFrame)
    balance_a: pd.DataFrame = field(default_factory=pd.DataFrame)
    cashflow_a: pd.DataFrame = field(default_factory=pd.DataFrame)
    income_q: pd.DataFrame = field(default_factory=pd.DataFrame)
    balance_q: pd.DataFrame = field(default_factory=pd.DataFrame)
    cashflow_q: pd.DataFrame = field(default_factory=pd.DataFrame)
    # Yahoo's own trailing-twelve-month statements (single column). Use as a cross-check for computed TTM.
    income_ttm: pd.DataFrame = field(default_factory=pd.DataFrame)
    cashflow_ttm: pd.DataFrame = field(default_factory=pd.DataFrame)

    # Daily bars, oldest first, tz-naive DatetimeIndex (exchange-local dates).
    # Open/High/Low/Close are split-adjusted traded prices (what a chart shows, what an order is placed at).
    # AdjClose is additionally dividend-adjusted — use it for returns, never for price levels.
    prices: pd.DataFrame = field(default_factory=lambda: pd.DataFrame(columns=list(PRICE_COLUMNS)))
    dividends: pd.Series = field(default_factory=lambda: pd.Series(dtype=float))   # per share, trading ccy
    splits: pd.Series = field(default_factory=lambda: pd.Series(dtype=float))
    market_state: Optional[str] = None   # "REGULAR" means the last daily bar is still forming

    # Analyst data (None when Yahoo has nothing). Row index of the estimate frames: 0q, +1q, 0y, +1y.
    earnings_estimate: Optional[pd.DataFrame] = None   # avg low high yearAgoEps numberOfAnalysts growth
    revenue_estimate: Optional[pd.DataFrame] = None    # avg low high numberOfAnalysts yearAgoRevenue growth
    eps_trend: Optional[pd.DataFrame] = None           # current 7daysAgo 30daysAgo 60daysAgo 90daysAgo
    eps_revisions: Optional[pd.DataFrame] = None       # upLast7days upLast30days downLast30days downLast7Days
    growth_estimates: Optional[pd.DataFrame] = None    # stockTrend indexTrend (rows incl. LTG)
    earnings_history: Optional[pd.DataFrame] = None    # last 4 quarters: epsActual epsEstimate surprisePercent
    earnings_dates: Optional[pd.DataFrame] = None      # tz-naive index; EPS Estimate, Reported EPS, Surprise(%)
    calendar: dict[str, Any] = field(default_factory=dict)
    price_targets: dict[str, Any] = field(default_factory=dict)   # current low mean median high (trading ccy)
    recommendations: Optional[pd.DataFrame] = None     # period strongBuy buy hold sell strongSell
    upgrades_downgrades: Optional[pd.DataFrame] = None

    # Ownership
    insider_transactions: Optional[pd.DataFrame] = None
    insider_purchases: Optional[pd.DataFrame] = None
    institutional_holders: Optional[pd.DataFrame] = None
    major_holders: dict[str, Any] = field(default_factory=dict)

    options: Optional[OptionsSnapshot] = None
    news: list[dict[str, Any]] = field(default_factory=list)   # title, publisher, published, url

    errors: dict[str, str] = field(default_factory=dict)       # dataset name -> why it is missing
    warnings: list[str] = field(default_factory=list)

    # ------------------------------------------------------------------ info helpers
    def info_num(self, key: str) -> Optional[float]:
        """Raw numeric ``info`` value exactly as Yahoo reports it (finite float or None)."""
        return finite(self.info.get(key))

    def info_frac(self, key: str) -> Optional[float]:
        """Numeric ``info`` value as a fraction: percent-unit keys (dividendYield, debtToEquity,
        fiveYearAvgDividendYield) are divided by 100; everything else is returned unchanged."""
        value = self.info_num(key)
        if value is None:
            return None
        return value / 100.0 if key in PERCENT_UNIT_INFO_KEYS else value

    # ------------------------------------------------------------------ quote helpers
    @property
    def price(self) -> Optional[float]:
        """Last traded price in the trading currency."""
        for key in ("currentPrice", "regularMarketPrice"):
            value = self.info_num(key)
            if value is not None and value > 0:
                return value
        if len(self.prices):
            return finite(self.prices["Close"].iloc[-1])
        return None

    @property
    def extended_quote(self) -> Optional["ExtendedQuote"]:
        """The most recent pre-market / after-hours price, if it is newer than the last regular close.

        ``price`` (above) stays the regular-session close: daily bars, chart levels and Yahoo's ratios are
        all defined on regular sessions. The extended price is shown next to it and checked against the
        trade plan."""
        regular = self.price
        regular_time = self.info_num("regularMarketTime")
        found: list[tuple[float, str, float]] = []
        for session, price_key, time_key in (("pre", "preMarketPrice", "preMarketTime"),
                                             ("post", "postMarketPrice", "postMarketTime")):
            value, stamp = self.info_num(price_key), self.info_num(time_key)
            if value and value > 0 and stamp and (regular_time is None or stamp > regular_time):
                found.append((stamp, session, value))
        if not found or not regular:
            return None
        stamp, session, value = max(found)
        try:
            when = datetime.fromtimestamp(stamp, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
        return ExtendedQuote(session=session, price=value, change_pct=value / regular - 1.0, time=when)

    @property
    def shares_outstanding(self) -> Optional[float]:
        for key in ("impliedSharesOutstanding", "sharesOutstanding"):
            value = self.info_num(key)
            if value is not None and value > 0:
                return value
        return None

    @property
    def market_cap(self) -> Optional[float]:
        """Market capitalisation in the trading currency."""
        value = self.info_num("marketCap")
        if value is not None and value > 0:
            return value
        price, shares = self.price, self.shares_outstanding
        return price * shares if price and shares else None

    @property
    def same_currency(self) -> bool:
        return self.profile.currency == self.profile.financial_currency

    def to_trade(self, amount_fin: Any) -> Optional[float]:
        """Convert a financial-currency amount into the trading currency (None if impossible)."""
        amount = finite(amount_fin)
        if amount is None:
            return None
        if self.same_currency:
            return amount
        return amount * self.fx_fin_to_trade if self.fx_fin_to_trade else None

    def to_fin(self, amount_trade: Any) -> Optional[float]:
        """Convert a trading-currency amount into the financial (reporting) currency."""
        amount = finite(amount_trade)
        if amount is None:
            return None
        if self.same_currency:
            return amount
        return amount / self.fx_fin_to_trade if self.fx_fin_to_trade else None

    # ------------------------------------------------------------------ statement helpers
    def statement(self, kind: str, freq: str = "annual") -> pd.DataFrame:
        """kind: income | balance | cashflow; freq: annual | quarterly | ttm (income/cashflow only)."""
        suffix = {"annual": "a", "quarterly": "q", "ttm": "ttm"}[freq]
        return getattr(self, f"{kind}_{suffix}")

    def line(self, kind: str, names: Sequence[str] | str, freq: str = "annual") -> Optional[pd.Series]:
        """First existing row among ``names`` (ordered fallbacks) with at least one non-NaN value.
        Returned Series is indexed by period-end Timestamp, newest first, NaNs preserved."""
        frame = self.statement(kind, freq)
        if frame.empty:
            return None
        for name in ([names] if isinstance(names, str) else names):
            if name in frame.index:
                series = frame.loc[name]
                if isinstance(series, pd.DataFrame):      # duplicated row label: take the first
                    series = series.iloc[0]
                if series.notna().any():
                    return series.astype(float)
        return None

    @property
    def next_earnings_date(self) -> Optional[date]:
        """Next scheduled earnings date on or after ``as_of`` (None if unknown)."""
        today = self.as_of.date()
        candidates: list[date] = []
        raw = self.calendar.get("Earnings Date") if self.calendar else None
        for item in (raw if isinstance(raw, (list, tuple)) else [raw]):
            if isinstance(item, datetime):
                candidates.append(item.date())
            elif isinstance(item, date):
                candidates.append(item)
        if self.earnings_dates is not None and len(self.earnings_dates):
            candidates.extend(ts.date() for ts in self.earnings_dates.index if not pd.isna(ts))
        future = sorted(d for d in candidates if d >= today)
        return future[0] if future else None

    @property
    def last_earnings_date(self) -> Optional[date]:
        today = self.as_of.date()
        if self.earnings_dates is None or not len(self.earnings_dates):
            return None
        past = sorted(ts.date() for ts in self.earnings_dates.index if not pd.isna(ts) and ts.date() < today)
        return past[-1] if past else None


@dataclass
class IndustrySnapshot:
    """Cheap cross-section of an industry from one screener call (for relative valuation / peer search).

    ``quotes`` columns (all optional, NaN when Yahoo omits them): symbol, name, short_name, exchange,
    currency, financial_currency, market_cap, price, trailing_pe, forward_pe, price_to_book,
    eps_ttm, eps_forward, book_value, dividend_yield (fraction), avg_volume_3m, fifty_day_avg,
    two_hundred_day_avg, fifty_two_week_change (fraction), analyst_rating (1=strong buy .. 5=sell).
    Rows are sorted by market cap, largest first, and already exclude CDRs and preferred shares.
    """

    industry_key: str
    industry_name: Optional[str]
    region: str                          # "us" | "ca"
    quotes: pd.DataFrame = field(default_factory=pd.DataFrame)
    total_in_industry: Optional[int] = None
    error: Optional[str] = None


@dataclass
class MarketContext:
    """Macro / market backdrop shared by every company in a scan."""

    as_of: datetime
    # Daily bars (same shape as CompanyData.prices) keyed by Yahoo symbol:
    # "^GSPC", "^GSPTSE", "^VIX", "^TNX", sector / industry ETFs ...
    series: dict[str, pd.DataFrame] = field(default_factory=dict)
    risk_free_us: Optional[float] = None       # US 10-year Treasury yield, fraction
    risk_free_ca: Optional[float] = None       # Government of Canada 10-year yield, fraction
    risk_free_ca_source: Optional[str] = None  # "bank-of-canada" | "us-10y-minus-spread"
    short_rate_us: Optional[float] = None      # 13-week T-bill, fraction
    vix: Optional[float] = None
    usdcad: Optional[float] = None             # CAD per 1 USD
    benchmark_symbol: dict[str, str] = field(default_factory=dict)   # {"US": "^GSPC", "CA": "^GSPTSE"}
    sector_etf: dict[str, str] = field(default_factory=dict)         # "US:technology" -> "XLK"
    industry_etf: dict[str, str] = field(default_factory=dict)       # "US:semiconductors" -> "SOXX"
    errors: dict[str, str] = field(default_factory=dict)

    def benchmark(self, market: str) -> Optional[pd.DataFrame]:
        """Broad-market index bars for a listing market ("US" / "CA")."""
        symbol = self.benchmark_symbol.get(market) or self.benchmark_symbol.get("US")
        frame = self.series.get(symbol) if symbol else None
        return frame if frame is not None and len(frame) else None

    def sector_series(self, market: str, sector_key: Optional[str],
                      industry_key: Optional[str] = None) -> tuple[Optional[str], Optional[pd.DataFrame]]:
        """Most specific sector / industry ETF available for the listing: (symbol, bars) or (None, None).
        Falls back from the Canadian ETF to the US one when Canada has no equivalent."""
        for mkt in (market, "US"):
            for table, key in ((self.industry_etf, industry_key), (self.sector_etf, sector_key)):
                symbol = table.get(f"{mkt}:{key}") if key else None
                frame = self.series.get(symbol) if symbol else None
                if frame is not None and len(frame):
                    return symbol, frame
        return None, None

    def risk_free(self, market: str) -> Optional[float]:
        if market == "CA" and self.risk_free_ca is not None:
            return self.risk_free_ca
        return self.risk_free_us
