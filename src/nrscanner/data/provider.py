"""Yahoo Finance access: every network call the scanner makes goes through ``YahooProvider``.

Each dataset is fetched independently, normalised to a predictable shape, cached on disk with its own
TTL and retried on throttling. A failure in one optional dataset never fails the scan — callers get the
exception and record it (see ``company.load_company``).
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Optional, Sequence

import numpy as np
import pandas as pd
import yfinance as yf

from nrscanner.data.cache import DiskCache
from nrscanner.fundkind import is_fund_name
from nrscanner.fundkind import leverage as fund_leverage
from nrscanner.datatypes import (
    CA_EXCHANGES,
    PRICE_COLUMNS,
    US_EXCHANGES,
    IndustrySnapshot,
    OptionsSnapshot,
    finite,
)

log = logging.getLogger("nrscanner.data")
logging.getLogger("yfinance").setLevel(logging.CRITICAL)   # yfinance logs every 404 at ERROR

MINUTE, HOUR, DAY = 60.0, 3600.0, 86400.0

# How long each dataset stays fresh.
TTL = {
    "info": 15 * MINUTE,             # carries the live quote
    "history": 15 * MINUTE,
    "statements": 1 * DAY,
    "analysis": 6 * HOUR,
    "ownership": 1 * DAY,
    "options": 1 * HOUR,
    "news": 1 * HOUR,
    "search": 1 * DAY,
    "industry": 1 * DAY,
    "screen": 6 * HOUR,
    "also_watched": 7 * DAY,
    "fx": 1 * HOUR,
    "rates": 6 * HOUR,
    "monthly": 12 * HOUR,
    "universe": 1 * DAY,
    "screener": 1 * HOUR,
    "daily_panel": 4 * DAY,          # daily bars for many symbols; also checked against the trading day
    "funds2x": 14 * DAY,             # which 2x funds follow a stock (looked up one stock at a time)
    "leveraged_etfs": 3 * DAY,       # every leveraged equity ETF, from the fund screener
}
MONTHLY_CHUNK = 80                   # symbols per bulk download request
DAILY_CHUNK = 60
MARKET_ZONE = "America/New_York"

US_SCREEN_EXCHANGES = ("NMS", "NYQ", "NGM", "NCM", "ASE")
CA_SCREEN_EXCHANGES = ("TOR", "VAN", "CNQ", "NEO")

_CDR_RE = re.compile(r"\bCDR\b", re.IGNORECASE)
_BMO_RECEIPT_RE = re.compile(r"\([A-Z][A-Z.\-]{0,5}\)\s*BM")       # "ADVANCED MICRO DEVICES (AMD) BM[O CDR]"
_PREF_NAME_RE = re.compile(r"\bPREF(ERRED)?\b|\bPFD\b|\bPRF\b", re.IGNORECASE)
# Canadian non-common suffixes: preferred series (-PA, -PE, -PFA ...), warrants, rights, debentures, notes.
_NON_COMMON_SYMBOL_RE = re.compile(r"-(P[A-Z]{1,3}|PF[A-Z]|WT[A-Z]?|RT|DB[A-Z]?|NT[A-Z]?|IR)\.(TO|V|CN|NE)$")


LEVERAGED_CATEGORIES = ("Trading--Leveraged Equity", "Trading - Leveraged/Inverse Equity")
REFUSAL_CANARY = "AAPL"             # a company Yahoo always has: no profile for it means no profiles at all
REFUSED_MESSAGE = ("Yahoo Finance is refusing to give this server company details, although it still answers "
                   "searches. Yahoo does this to many cloud hosting services; the scanner on your own computer "
                   "is not affected. Open /api/yahoo-check to see exactly what Yahoo allows here.")


def company_data_refused(provider: Any) -> bool:
    """``provider.company_data_refused()`` for any provider; stand-ins without the check are never refused."""
    check = getattr(provider, "company_data_refused", None)
    return bool(check()) if callable(check) else False


class DataError(Exception):
    """A dataset could not be fetched."""


class SymbolNotFound(DataError):
    """Yahoo does not know this symbol (or it has no quote)."""


def looks_like_cdr(short_name: Optional[str], long_name: Optional[str] = None, *,
                   exchange: Optional[str] = None, financial_currency: Optional[str] = None,
                   country: Optional[str] = None) -> bool:
    """True for a Canadian Depositary Receipt (a CAD-traded wrapper around a foreign company).

    CIBC receipts say "CDR" in the name ("NVIDIA CDR (CAD HEDGED)"); BMO receipts do not — they look like
    "ADVANCED MICRO DEVICES (AMD) BM" under a Z-prefixed symbol on Cboe Canada. So, besides the name, a
    Cboe Canada (NEO) listing of a company that is foreign-domiciled or does not report in CAD is a receipt.
    """
    short_name = short_name if isinstance(short_name, str) else ""
    long_name = long_name if isinstance(long_name, str) else ""
    if _CDR_RE.search(short_name) or _CDR_RE.search(long_name):
        return True
    if _BMO_RECEIPT_RE.search(short_name):
        return True
    if exchange == "NEO":
        if country and country != "Canada":
            return True
        if financial_currency and financial_currency.upper() != "CAD":
            return True
    return False


def looks_like_preferred(symbol: str, short_name: Optional[str], market_cap: Any = None) -> bool:
    if _NON_COMMON_SYMBOL_RE.search(symbol if isinstance(symbol, str) else ""):
        return True
    return bool(_PREF_NAME_RE.search(short_name if isinstance(short_name, str) else "")) and not finite(market_cap)


def fix_quote_type(info: dict[str, Any]) -> dict[str, Any]:
    """Yahoo files some funds (Cboe Canada's BetaPro ETFs among them) as company shares. Relabel a share
    whose name says it is an ETF or ETN, keeping Yahoo's own label in ``quoteTypeYahoo``."""
    if str(info.get("quoteType") or "").upper() == "EQUITY" and (
            is_fund_name(info.get("longName")) or is_fund_name(info.get("shortName"))):
        return dict(info, quoteType="ETF", quoteTypeYahoo="EQUITY")
    return info


def slugify_industry(display_name: str) -> str:
    """'Oil & Gas E&P' -> 'oil-gas-e-p', 'Software—Application' -> 'software-application'."""
    return re.sub(r"[^a-z0-9]+", "-", display_name.lower()).strip("-")


# --------------------------------------------------------------------------------------- normalisers
def _naive_index(index: pd.Index) -> pd.DatetimeIndex:
    idx = pd.DatetimeIndex(pd.to_datetime(index))
    if idx.tz is not None:
        idx = idx.tz_localize(None)      # keep exchange-local wall time, drop the zone
    return idx


def normalise_prices(raw: Optional[pd.DataFrame]) -> pd.DataFrame:
    """Yahoo history -> Open High Low Close AdjClose Volume, oldest first, tz-naive dates, no NaN closes."""
    if raw is None or len(raw) == 0:
        return pd.DataFrame(columns=list(PRICE_COLUMNS))
    frame = raw.copy()
    if isinstance(frame.columns, pd.MultiIndex):
        frame.columns = frame.columns.get_level_values(0)
    frame.index = _naive_index(frame.index).normalize()
    frame = frame.rename(columns={"Adj Close": "AdjClose"})
    if "AdjClose" not in frame.columns:
        frame["AdjClose"] = frame["Close"]
    for column in PRICE_COLUMNS:
        if column not in frame.columns:
            frame[column] = np.nan
    frame = frame[list(PRICE_COLUMNS)].apply(pd.to_numeric, errors="coerce")
    frame = frame[frame["Close"].notna() & (frame["Close"] > 0)]
    frame = frame[~frame.index.duplicated(keep="last")].sort_index()
    # A bar with a close but missing O/H/L (seen on thin Canadian names) is repaired from the close.
    for column in ("Open", "High", "Low"):
        frame[column] = frame[column].fillna(frame["Close"])
    frame["High"] = frame[["High", "Open", "Close"]].max(axis=1)
    frame["Low"] = frame[["Low", "Open", "Close"]].min(axis=1)
    frame["AdjClose"] = frame["AdjClose"].fillna(frame["Close"])
    frame["Volume"] = frame["Volume"].fillna(0.0)
    frame.index.name = "Date"
    return frame


def repair_splits(prices: pd.DataFrame, splits: Optional[pd.Series]) -> pd.DataFrame:
    """Adjust history for a split Yahoo recorded but did not apply to the earlier prices.

    Yahoo's daily prices are normally split-adjusted. For some listings (Cboe Canada funds that consolidate
    often, for one) a split shows up as a one-day crash or jump of exactly the split ratio, which would read as
    a real -67% day. When the move across a recorded split matches its ratio, the earlier prices are divided
    by the ratio (and volumes multiplied). Already-adjusted history is left alone."""
    if prices is None or len(prices) < 2 or splits is None or not len(splits):
        return prices
    frame = None
    for when, ratio in sorted(splits.items()):
        ratio = finite(ratio)
        if not ratio or ratio <= 0 or abs(ratio - 1.0) < 0.2:
            continue
        current = frame if frame is not None else prices
        before = current[current.index < pd.Timestamp(when)]
        after = current[current.index >= pd.Timestamp(when)]
        if not len(before) or not len(after):
            continue
        move = float(after["Close"].iloc[0]) / float(before["Close"].iloc[-1])
        if not 0.75 <= move * ratio <= 1.33:                 # the move does not match: already adjusted
            continue
        frame = current.copy()
        earlier = frame.index < pd.Timestamp(when)
        for column in ("Open", "High", "Low", "Close", "AdjClose"):
            frame.loc[earlier, column] = frame.loc[earlier, column] / ratio
        frame.loc[earlier, "Volume"] = frame.loc[earlier, "Volume"] * ratio
    return frame if frame is not None else prices


def last_closed_session(now: Optional[datetime] = None) -> date:
    """The latest weekday whose US trading session has finished (holidays are not known here: on a holiday
    this names a day with no bar, which is harmless — the data simply ends one session earlier)."""
    from zoneinfo import ZoneInfo
    local = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(MARKET_ZONE))
    day = local.date()
    if local.weekday() >= 5 or (local.hour, local.minute) < (16, 10):
        day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def daily_frame(raw: Optional[pd.DataFrame], session: date) -> pd.DataFrame:
    """Yahoo daily bars -> Open High Low Close Volume as float32, no bar after ``session``, no empty rows."""
    columns = ["Open", "High", "Low", "Close", "Volume"]
    if raw is None or len(raw) == 0 or "Close" not in raw.columns:
        return pd.DataFrame(columns=columns)
    frame = raw[[c for c in columns if c in raw.columns]].apply(pd.to_numeric, errors="coerce")
    frame.index = _naive_index(frame.index).normalize()
    frame = frame[frame["Close"].notna() & (frame["Close"] > 0)]
    frame = frame[~frame.index.duplicated(keep="last")].sort_index()
    frame = frame[frame.index <= pd.Timestamp(session)]
    for column in columns:
        if column not in frame.columns:
            frame[column] = frame["Close"] if column != "Volume" else 0.0
    return frame[columns].astype("float32")


def monthly_series(raw: Optional[pd.DataFrame]) -> pd.Series:
    """Yahoo monthly bars (already adjusted for splits and dividends) -> closes indexed by the first day of
    each month, oldest first. The last value is the latest price inside the current month."""
    if raw is None or len(raw) == 0 or "Close" not in raw.columns:
        return pd.Series(dtype=float)
    close = pd.to_numeric(raw["Close"], errors="coerce")
    close.index = _naive_index(close.index)
    close = close[close.notna() & (close > 0)]
    close.index = close.index.to_period("M").to_timestamp()
    close = close[~close.index.duplicated(keep="last")].sort_index()
    close.name = "close"
    return close.astype(float)


def normalise_statement(raw: Optional[pd.DataFrame]) -> pd.DataFrame:
    """Yahoo statement -> float frame, index = line items, columns = period-end Timestamps newest first."""
    if raw is None or not isinstance(raw, pd.DataFrame) or raw.empty:
        return pd.DataFrame()
    frame = raw.copy()
    frame.columns = _naive_index(frame.columns)
    frame = frame.apply(pd.to_numeric, errors="coerce")
    frame = frame.loc[~frame.index.duplicated(keep="first")]
    frame = frame.dropna(axis=1, how="all").dropna(axis=0, how="all")
    frame = frame.loc[:, ~frame.columns.duplicated(keep="first")]
    frame = frame.reindex(sorted(frame.columns, reverse=True), axis=1)
    frame.index = [str(label) for label in frame.index]
    return frame


def _frame_or_none(raw: Any) -> Optional[pd.DataFrame]:
    if raw is None or not isinstance(raw, pd.DataFrame) or raw.empty:
        return None
    return raw.copy()


def _json_safe(value: Any) -> Any:
    """Recursively convert numpy / pandas scalars and containers to plain JSON-compatible Python."""
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(v) for v in value]
    if isinstance(value, (np.floating, float)):
        out = float(value)
        return out if np.isfinite(out) else None
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, (pd.Timestamp, datetime, date)):
        return value.isoformat()
    return value


SCREEN_COLUMNS = (
    "symbol", "name", "short_name", "exchange", "currency", "financial_currency", "market_cap", "price",
    "trailing_pe", "forward_pe", "price_to_book", "eps_ttm", "eps_forward", "book_value", "dividend_yield",
    "avg_volume_3m", "fifty_day_avg", "two_hundred_day_avg", "fifty_two_week_change", "analyst_rating",
)


def normalise_screen_quotes(raw_quotes: Sequence[dict[str, Any]]) -> pd.DataFrame:
    """Raw screener / quote rows -> the ``IndustrySnapshot.quotes`` frame (common shares only)."""
    rows = []
    for q in raw_quotes:
        symbol = q.get("symbol")
        short, long_ = q.get("shortName"), q.get("longName")
        if not symbol or q.get("quoteType") not in (None, "EQUITY") or is_fund_name(long_) or is_fund_name(short):
            continue
        if looks_like_cdr(short, long_, exchange=q.get("exchange"), financial_currency=q.get("financialCurrency")) \
                or looks_like_preferred(symbol, short, q.get("marketCap")):
            continue
        rating = None
        text = q.get("averageAnalystRating")
        if isinstance(text, str):
            match = re.match(r"\s*([0-9.]+)", text)
            rating = finite(match.group(1)) if match else None
        dividend_yield = finite(q.get("dividendYield"))
        change_52w = finite(q.get("fiftyTwoWeekChangePercent"))
        rows.append({
            "symbol": symbol, "name": long_ or short, "short_name": short,
            "exchange": q.get("exchange"), "currency": q.get("currency"),
            "financial_currency": q.get("financialCurrency"),
            "market_cap": finite(q.get("marketCap")), "price": finite(q.get("regularMarketPrice")),
            "trailing_pe": finite(q.get("trailingPE")), "forward_pe": finite(q.get("forwardPE")),
            "price_to_book": finite(q.get("priceToBook")),
            "eps_ttm": finite(q.get("epsTrailingTwelveMonths")), "eps_forward": finite(q.get("epsForward")),
            "book_value": finite(q.get("bookValue")),
            "dividend_yield": dividend_yield / 100.0 if dividend_yield is not None else None,
            "avg_volume_3m": finite(q.get("averageDailyVolume3Month")),
            "fifty_day_avg": finite(q.get("fiftyDayAverage")),
            "two_hundred_day_avg": finite(q.get("twoHundredDayAverage")),
            "fifty_two_week_change": change_52w / 100.0 if change_52w is not None else None,
            "analyst_rating": rating,
        })
    frame = pd.DataFrame(rows, columns=list(SCREEN_COLUMNS))
    if len(frame):
        frame = frame.sort_values("market_cap", ascending=False, na_position="last").reset_index(drop=True)
    return frame


class YahooProvider:
    """Cached, retried access to Yahoo Finance (via yfinance) plus the Bank of Canada yield API."""

    def __init__(self, cache: Optional[DiskCache] = None, *, max_workers: int = 6,
                 retries: int = 2, refresh: bool = False):
        self.cache = cache if cache is not None else DiskCache()
        self.max_workers = max_workers
        self.retries = retries
        self.refresh = refresh               # True = ignore cached entries (still writes new ones)
        self.request_count = 0               # uncached loader invocations, for diagnostics
        self._refused: tuple[float, bool] = (0.0, False)     # when Yahoo was last asked, and its answer

    # ------------------------------------------------------------------------------ plumbing
    def _call(self, loader: Callable[[], Any]) -> Any:
        """Run a loader with backoff on throttling / transient network errors."""
        delay = 1.5
        for attempt in range(self.retries + 1):
            try:
                self.request_count += 1
                return loader()
            except SymbolNotFound:
                raise
            except Exception as exc:  # noqa: BLE001
                name = type(exc).__name__
                transient = "RateLimit" in name or "Timeout" in name or "Connection" in name \
                    or "Too Many Requests" in str(exc) or "429" in str(exc)
                if not transient or attempt == self.retries:
                    raise
                log.warning("transient Yahoo error (%s); retrying in %.1fs", name, delay)
                time.sleep(delay)
                delay *= 2.5
        raise DataError("unreachable")  # pragma: no cover

    def _cached(self, kind: str, key: str, loader: Callable[[], Any]) -> Any:
        return self.cache.cached(f"{kind}:{key}", TTL[kind], lambda: self._call(loader), refresh=self.refresh)

    def map(self, fn: Callable[[Any], Any], items: Sequence[Any]) -> list[Any]:
        """Run ``fn`` over ``items`` on the provider's thread pool; exceptions are returned, not raised."""
        def guarded(item: Any) -> Any:
            try:
                return fn(item)
            except Exception as exc:  # noqa: BLE001
                return exc
        if not items:
            return []
        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            return list(pool.map(guarded, items))

    @staticmethod
    def ticker(symbol: str) -> yf.Ticker:
        return yf.Ticker(symbol)

    # ------------------------------------------------------------------------------ quote / profile
    def info(self, symbol: str) -> dict[str, Any]:
        """Yahoo ``info`` dict. Raises SymbolNotFound when Yahoo has no quote for the symbol."""
        def load() -> dict[str, Any]:
            raw = self.ticker(symbol).info
            if not isinstance(raw, dict):
                raise SymbolNotFound(symbol)
            has_name = bool(raw.get("longName") or raw.get("shortName"))
            has_quote = any(finite(raw.get(k)) for k in
                            ("regularMarketPrice", "currentPrice", "previousClose", "regularMarketPreviousClose"))
            if not (has_name and has_quote and raw.get("quoteType")):
                raise SymbolNotFound(symbol)
            return _json_safe(raw)
        return fix_quote_type(self._cached("info", symbol, load))

    def company_data_refused(self) -> bool:
        """True when Yahoo will not give this computer any company's profile — its answer to many cloud
        hosts, which can still search and read prices. A lookup that found nothing asks this before it
        blames the symbol. Yahoo is asked at most once every five minutes."""
        asked, refused = self._refused
        if time.time() - asked < 5 * MINUTE:
            return refused
        try:
            raw = self.ticker(REFUSAL_CANARY).info
            refused = not (isinstance(raw, dict) and raw.get("quoteType") and finite(raw.get("regularMarketPrice")))
        except Exception:  # noqa: BLE001
            refused = True
        self._refused = (time.time(), refused)
        if refused:
            log.warning("Yahoo Finance is refusing company details to this computer (asked for %s)", REFUSAL_CANARY)
        return refused

    def try_info(self, symbol: str) -> Optional[dict[str, Any]]:
        """``info`` or None (never raises) — for vetting many candidate symbols."""
        try:
            return self.info(symbol)
        except Exception:  # noqa: BLE001
            return None

    def infos(self, symbols: Sequence[str]) -> dict[str, Optional[dict[str, Any]]]:
        """``info`` for many symbols in parallel; missing / failing symbols map to None."""
        unique = list(dict.fromkeys(symbols))
        return dict(zip(unique, self.map(self.try_info, unique)))

    # ------------------------------------------------------------------------------ prices
    def history(self, symbol: str, period: str = "10y", interval: str = "1d") -> dict[str, Any]:
        """{'prices': normalised bars, 'dividends': Series, 'splits': Series}. Empty frames if no data."""
        def load() -> dict[str, Any]:
            raw = self.ticker(symbol).history(period=period, interval=interval, auto_adjust=False,
                                              actions=True, raise_errors=False)
            prices = normalise_prices(raw)
            dividends = pd.Series(dtype=float)
            splits = pd.Series(dtype=float)
            if raw is not None and len(raw):
                actions = raw.copy()
                actions.index = _naive_index(actions.index).normalize()
                if "Dividends" in actions.columns:
                    dividends = actions["Dividends"][actions["Dividends"] > 0].astype(float)
                if "Stock Splits" in actions.columns:
                    splits = actions["Stock Splits"][actions["Stock Splits"] > 0].astype(float)
            return {"prices": prices, "dividends": dividends, "splits": splits}
        found = self._cached("history", f"{symbol}:{period}:{interval}", load)
        repaired = repair_splits(found["prices"], found.get("splits"))
        return found if repaired is found["prices"] else dict(found, prices=repaired)

    def bars(self, symbol: str, period: str = "10y") -> pd.DataFrame:
        """Daily bars only (benchmarks, ETFs, indices, FX)."""
        return self.history(symbol, period)["prices"]

    def monthly(self, symbol: str) -> pd.Series:
        """All available monthly closes with dividends reinvested (see ``monthly_series``)."""
        def load() -> pd.Series:
            raw = self.ticker(symbol).history(period="max", interval="1mo", auto_adjust=True, actions=False,
                                              raise_errors=False)
            return monthly_series(raw)
        return self._cached("monthly", symbol, load)

    def monthly_many(self, symbols: Sequence[str],
                     progress: Optional[Callable[[int, int], None]] = None) -> dict[str, pd.Series]:
        """``monthly`` for many symbols, downloading the uncached ones in bulk. Symbols Yahoo has no
        prices for are left out. ``progress(done, total)`` is called after each batch."""
        unique = list(dict.fromkeys(symbols))
        out: dict[str, pd.Series] = {}
        missing = []
        for symbol in unique:
            hit = self.cache.get(f"monthly:{symbol}", TTL["monthly"]) if not self.refresh else None
            if isinstance(hit, pd.Series):
                out[symbol] = hit
            else:
                missing.append(symbol)
        done = len(unique) - len(missing)
        if progress:
            progress(done, len(unique))
        for start in range(0, len(missing), MONTHLY_CHUNK):
            batch = missing[start:start + MONTHLY_CHUNK]
            try:
                raw = self._call(lambda: yf.download(batch, period="max", interval="1mo", auto_adjust=True,
                                                     group_by="ticker", threads=True, progress=False,
                                                     actions=False))
            except Exception as exc:  # noqa: BLE001 - one failed batch must not stop the rest
                log.warning("bulk monthly download failed (%s)", type(exc).__name__)
                raw = None
            for symbol in batch:
                frame = None
                if raw is not None and len(raw):
                    if isinstance(raw.columns, pd.MultiIndex):
                        if symbol in raw.columns.get_level_values(0):
                            frame = raw[symbol]
                    else:
                        frame = raw
                series = monthly_series(frame)
                if len(series):
                    out[symbol] = series
                    self.cache.set(f"monthly:{symbol}", series)
            done += len(batch)
            if progress:
                progress(done, len(unique))
        return out

    def daily_many(self, symbols: Sequence[str], *, start: str = "2010-01-01", tag: str = "swing",
                   progress: Optional[Callable[[int, int], None]] = None,
                   now: Optional[datetime] = None) -> dict[str, pd.DataFrame]:
        """Daily Open/High/Low/Close/Volume (adjusted for splits and dividends) for many symbols since
        ``start``, up to the last COMPLETE trading day: a bar for a session still in progress is left out.
        Kept together in one cache entry per ``tag`` and reused until a newer session has closed. Symbols
        Yahoo has no prices for are left out. ``progress(done, total)`` is called after each batch."""
        unique = list(dict.fromkeys(symbols))
        session = last_closed_session(now)
        key = f"daily_panel:{tag}:{start}"
        hit = self.cache.get(key, TTL["daily_panel"]) if not self.refresh else None
        have: dict[str, pd.DataFrame] = {}
        if isinstance(hit, dict) and hit.get("session") == session.isoformat():
            have = {s: f for s, f in hit.get("frames", {}).items() if s in unique}
        missing = [s for s in unique if s not in have]
        done = len(unique) - len(missing)
        if progress:
            progress(done, len(unique))
        for at in range(0, len(missing), DAILY_CHUNK):
            batch = missing[at:at + DAILY_CHUNK]
            try:
                raw = self._call(lambda: yf.download(batch, start=start, interval="1d", auto_adjust=True,
                                                     group_by="ticker", threads=True, progress=False, actions=False))
            except Exception as exc:  # noqa: BLE001 - one failed batch must not stop the rest
                log.warning("bulk daily download failed (%s)", type(exc).__name__)
                raw = None
            for symbol in batch:
                frame = None
                if raw is not None and len(raw):
                    if isinstance(raw.columns, pd.MultiIndex):
                        if symbol in raw.columns.get_level_values(0):
                            frame = raw[symbol]
                    else:
                        frame = raw
                bars = daily_frame(frame, session)
                if len(bars):
                    have[symbol] = bars
            done += len(batch)
            if progress:
                progress(done, len(unique))
        if missing and have:
            self.cache.set(key, {"session": session.isoformat(), "frames": have})
        return have

    def leveraged_etfs(self) -> list[dict[str, Any]]:
        """Every US-listed leveraged equity ETF in Yahoo's fund screener, most traded first:
        [{symbol, name, price, dollar_volume}] (dollars traded a day, three-month average). Three requests.
        Raises when the screener does not answer."""
        def load() -> list[dict[str, Any]]:
            query = yf.ETFQuery("and", [yf.ETFQuery("eq", ["region", "us"]),
                                        yf.ETFQuery("is-in", ["categoryname", *LEVERAGED_CATEGORIES])])
            out: list[dict[str, Any]] = []
            offset = 0
            while offset < 3000:
                result = yf.screen(query, size=250, offset=offset, sortField="avgdailyvol3m", sortAsc=False) or {}
                page = result.get("quotes") or []
                for q in page:
                    price, volume = finite(q.get("regularMarketPrice")), finite(q.get("averageDailyVolume3Month"))
                    if q.get("symbol"):
                        out.append({"symbol": str(q["symbol"]), "name": str(q.get("longName") or q.get("shortName") or ""),
                                    "price": price, "dollar_volume": price * volume if price and volume else None})
                offset += len(page)
                if not page or offset >= int(finite(result.get("total")) or 0):
                    break
            if not out:
                raise DataError("Yahoo's fund screener listed no leveraged funds")
            return out
        return list(self._cached("leveraged_etfs", "us", load))

    def leveraged_funds(self, symbol: str) -> list[dict[str, str]]:
        """US-listed funds that aim at 2x a stock's daily move: [{symbol, name}] (NVDA -> NVDL, NVDU ...)."""
        ticker = symbol.upper().strip()
        named = re.compile(rf"(?:\blong|\bultra)\s+{re.escape(ticker)}\b|\bdaily\s+{re.escape(ticker)}\s+bull\b", re.IGNORECASE)

        def load() -> list[dict[str, str]]:
            found: dict[str, str] = {}
            for query in (f"2X Long {ticker}", f"{ticker} Bull 2X"):
                quotes = yf.Search(query, max_results=12, news_count=0).quotes or []
                for q in quotes:
                    fund, name = str(q.get("symbol") or ""), str(q.get("longname") or q.get("shortname") or "")
                    if not fund or fund == ticker or not re.fullmatch(r"[A-Z]{2,5}", fund):
                        continue                         # US listings only (no .MX, no index symbols)
                    if q.get("quoteType") not in ("ETF", "EQUITY") or not named.search(name):
                        continue
                    if len(name) >= 30 and name.upper().endswith(ticker) and not q.get("longname"):
                        continue                         # a name cut short: "…2X Long O" is ORCL's fund, not O's
                    if fund_leverage(name) == 2.0:
                        found.setdefault(fund, name)
            return [{"symbol": fund, "name": name} for fund, name in sorted(found.items())]
        try:
            return list(self._cached("funds2x", f"v2:{ticker}", load))
        except Exception as exc:  # noqa: BLE001 - a failed lookup is "none found" for this scan
            log.warning("2x fund lookup failed for %s (%s)", ticker, type(exc).__name__)
            return []

    # ------------------------------------------------------------------------------ funds
    def fund_profile(self, symbol: str) -> dict[str, Any]:
        """What an ETF holds and costs, as plain data:
        {description, category, family, legal_type, expense_ratio, turnover, top_holdings: [{symbol, name, weight}],
         sectors: {key: weight}, asset_classes: {key: weight}, bond_ratings: {key: weight}, holdings_pe}.
        Fractions stay fractions. Yahoo publishes the holdings' valuation ratios inverted (earnings / price),
        so P/E is converted back. Missing parts are empty, never an error."""
        def load() -> dict[str, Any]:
            data = self.ticker(symbol).funds_data
            out: dict[str, Any] = {"top_holdings": [], "sectors": {}, "asset_classes": {}, "bond_ratings": {}}

            def attempt(name: str) -> Any:
                try:
                    return getattr(data, name)
                except Exception:  # noqa: BLE001 - each part is optional
                    return None

            overview = attempt("fund_overview") or {}
            out["description"] = attempt("description") or None
            out["category"] = overview.get("categoryName")
            out["family"] = overview.get("family")
            out["legal_type"] = overview.get("legalType")
            operations = _frame_or_none(attempt("fund_operations"))
            if operations is not None and len(operations.columns):
                column = operations.columns[0]
                for key, row in (("expense_ratio", "Annual Report Expense Ratio"), ("turnover", "Annual Holdings Turnover")):
                    out[key] = finite(operations.at[row, column]) if row in operations.index else None
            holdings = _frame_or_none(attempt("top_holdings"))
            if holdings is not None:
                for sym, row in holdings.iterrows():
                    weight = finite(row.get("Holding Percent"))
                    if weight is not None:
                        out["top_holdings"].append({"symbol": str(sym) if sym else None,
                                                    "name": str(row.get("Name") or sym), "weight": weight})
            for key, name in (("sectors", "sector_weightings"), ("asset_classes", "asset_classes"),
                              ("bond_ratings", "bond_ratings")):
                raw = attempt(name) or {}
                out[key] = {str(k): v for k, value in raw.items() if (v := finite(value)) is not None}
            equity = _frame_or_none(attempt("equity_holdings"))
            earnings_yield = None
            if equity is not None and len(equity.columns) and "Price/Earnings" in equity.index:
                earnings_yield = finite(equity.at["Price/Earnings", equity.columns[0]])
            out["holdings_pe"] = 1.0 / earnings_yield if earnings_yield and earnings_yield > 0.005 else None
            return out
        return self._cached("statements", f"{symbol}:fund", load)

    # ------------------------------------------------------------------------------ statements
    _STATEMENT_ATTRS = {
        "income_a": "income_stmt", "balance_a": "balance_sheet", "cashflow_a": "cashflow",
        "income_q": "quarterly_income_stmt", "balance_q": "quarterly_balance_sheet",
        "cashflow_q": "quarterly_cashflow",
        "income_ttm": "ttm_income_stmt", "cashflow_ttm": "ttm_cashflow",
    }

    def statement(self, symbol: str, name: str, ticker: Optional[yf.Ticker] = None) -> pd.DataFrame:
        """One normalised statement; ``name`` is a key of ``_STATEMENT_ATTRS``."""
        attr = self._STATEMENT_ATTRS[name]
        return self._cached("statements", f"{symbol}:{name}",
                            lambda: normalise_statement(getattr(ticker or self.ticker(symbol), attr)))

    # ------------------------------------------------------------------------------ analyst data
    _ANALYSIS_FRAMES = ("earnings_estimate", "revenue_estimate", "eps_trend", "eps_revisions",
                        "growth_estimates", "earnings_history", "recommendations", "upgrades_downgrades")

    def analysis_frame(self, symbol: str, name: str, ticker: Optional[yf.Ticker] = None) -> Optional[pd.DataFrame]:
        def load() -> Optional[pd.DataFrame]:
            frame = _frame_or_none(getattr(ticker or self.ticker(symbol), name))
            if frame is not None and name == "upgrades_downgrades":
                frame.index = _naive_index(frame.index)
                frame = frame.sort_index(ascending=False)
            return frame
        return self._cached("analysis", f"{symbol}:{name}", load)

    def earnings_dates(self, symbol: str, ticker: Optional[yf.Ticker] = None) -> Optional[pd.DataFrame]:
        def load() -> Optional[pd.DataFrame]:
            frame = _frame_or_none((ticker or self.ticker(symbol)).get_earnings_dates(limit=28))
            if frame is None:
                return None
            frame.index = _naive_index(frame.index)
            return frame[~frame.index.duplicated(keep="first")].sort_index(ascending=False)
        return self._cached("analysis", f"{symbol}:earnings_dates", load)

    def calendar(self, symbol: str, ticker: Optional[yf.Ticker] = None) -> dict[str, Any]:
        def load() -> dict[str, Any]:
            raw = (ticker or self.ticker(symbol)).calendar
            return dict(raw) if isinstance(raw, dict) else {}
        return self._cached("analysis", f"{symbol}:calendar", load)

    def price_targets(self, symbol: str, ticker: Optional[yf.Ticker] = None) -> dict[str, Any]:
        def load() -> dict[str, Any]:
            raw = (ticker or self.ticker(symbol)).analyst_price_targets
            return {k: finite(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
        return self._cached("analysis", f"{symbol}:price_targets", load)

    # ------------------------------------------------------------------------------ ownership
    _OWNERSHIP_FRAMES = ("insider_transactions", "insider_purchases", "institutional_holders")

    def ownership_frame(self, symbol: str, name: str, ticker: Optional[yf.Ticker] = None) -> Optional[pd.DataFrame]:
        def load() -> Optional[pd.DataFrame]:
            frame = _frame_or_none(getattr(ticker or self.ticker(symbol), name))
            if frame is not None and name == "insider_transactions" and "Start Date" in frame.columns:
                frame["Start Date"] = pd.to_datetime(frame["Start Date"], errors="coerce")
                frame = frame.sort_values("Start Date", ascending=False).reset_index(drop=True)
            return frame
        return self._cached("ownership", f"{symbol}:{name}", load)

    def major_holders(self, symbol: str, ticker: Optional[yf.Ticker] = None) -> dict[str, Any]:
        def load() -> dict[str, Any]:
            frame = _frame_or_none((ticker or self.ticker(symbol)).major_holders)
            if frame is None:
                return {}
            column = frame.columns[0]
            return {str(k): finite(v) for k, v in frame[column].items()}
        return self._cached("ownership", f"{symbol}:major_holders", load)

    # ------------------------------------------------------------------------------ options / news
    def options_snapshot(self, symbol: str, price: Optional[float],
                         ticker: Optional[yf.Ticker] = None) -> Optional[OptionsSnapshot]:
        """ATM implied vol / implied move / put-call ratios for the expiry nearest 30 days. None if no chain."""
        def load() -> Optional[OptionsSnapshot]:
            if not price or price <= 0:
                return None
            tk = ticker or self.ticker(symbol)
            expiries = list(tk.options or [])
            today = datetime.now(timezone.utc).date()
            dated = []
            for text in expiries:
                try:
                    expiry = date.fromisoformat(text)
                except ValueError:
                    continue
                days = (expiry - today).days
                if days >= 7:
                    dated.append((abs(days - 30), days, text, expiry))
            if not dated:
                return None
            _, days, text, expiry = min(dated)
            chain = tk.option_chain(text)
            calls, puts = chain.calls, chain.puts
            if calls is None or puts is None or calls.empty or puts.empty:
                return None
            common = sorted(set(calls["strike"]).intersection(puts["strike"]))
            if not common:
                return None
            strike = min(common, key=lambda s: abs(s - price))
            call = calls[calls["strike"] == strike].iloc[0]
            put = puts[puts["strike"] == strike].iloc[0]

            def mid(row: pd.Series) -> Optional[float]:
                bid, ask, last = finite(row.get("bid")), finite(row.get("ask")), finite(row.get("lastPrice"))
                if bid and ask and bid > 0 and ask >= bid:
                    return (bid + ask) / 2.0
                return last if last and last > 0 else None

            ivs = [v for v in (finite(call.get("impliedVolatility")), finite(put.get("impliedVolatility")))
                   if v and 0.02 < v < 5.0]
            call_mid, put_mid = mid(call), mid(put)
            move = (call_mid + put_mid) / price if call_mid and put_mid else None

            def total(frame: pd.DataFrame, column: str) -> float:
                return float(pd.to_numeric(frame.get(column), errors="coerce").fillna(0).sum()) \
                    if column in frame.columns else 0.0

            call_oi, put_oi = total(calls, "openInterest"), total(puts, "openInterest")
            call_vol, put_vol = total(calls, "volume"), total(puts, "volume")
            return OptionsSnapshot(
                expiry=expiry, days_to_expiry=days, atm_strike=float(strike),
                atm_iv=float(np.mean(ivs)) if ivs else None,
                implied_move_pct=move if move and 0 < move < 1.5 else None,
                put_call_oi_ratio=put_oi / call_oi if call_oi > 0 else None,
                put_call_volume_ratio=put_vol / call_vol if call_vol > 0 else None,
                total_open_interest=int(call_oi + put_oi) if (call_oi + put_oi) > 0 else None,
            )
        return self._cached("options", symbol, load)

    def news(self, symbol: str, ticker: Optional[yf.Ticker] = None, limit: int = 10) -> list[dict[str, Any]]:
        def load() -> list[dict[str, Any]]:
            items = []
            for raw in ((ticker or self.ticker(symbol)).news or [])[:limit]:
                content = raw.get("content") if isinstance(raw, dict) else None
                if not isinstance(content, dict) or not content.get("title"):
                    continue
                url = ((content.get("canonicalUrl") or {}).get("url")
                       or (content.get("clickThroughUrl") or {}).get("url"))
                items.append({
                    "title": content.get("title"),
                    "publisher": (content.get("provider") or {}).get("displayName"),
                    "published": content.get("pubDate") or content.get("displayTime"),
                    "url": url,
                    "summary": content.get("summary") or content.get("description"),
                })
            return items
        return self._cached("news", symbol, load)

    # ------------------------------------------------------------------------------ discovery
    def search(self, query: str, max_results: int = 10) -> list[dict[str, Any]]:
        """Yahoo symbol search: [{symbol, exchange, quote_type, name, score}], best match first."""
        def load() -> list[dict[str, Any]]:
            quotes = yf.Search(query, max_results=max_results, news_count=0).quotes or []
            return [{
                "symbol": q.get("symbol"),
                "exchange": q.get("exchange"),
                "quote_type": q.get("quoteType"),
                "name": q.get("longname") or q.get("shortname"),
                "short_name": q.get("shortname"),
                "score": finite(q.get("score")),
            } for q in quotes if q.get("symbol")]
        rows = self._cached("search", f"{query.strip().lower()}:{max_results}", load)
        return [dict(r, quote_type="ETF") if r.get("quote_type") == "EQUITY" and
                (is_fund_name(r.get("name")) or is_fund_name(r.get("short_name"))) else r for r in rows]

    def industry_top_companies(self, industry_key: str) -> pd.DataFrame:
        """US-listed leaders of an industry: index = symbol; columns name, rating, market_weight.
        Empty frame when Yahoo has nothing for the key."""
        def load() -> pd.DataFrame:
            frame = _frame_or_none(yf.Industry(industry_key).top_companies)
            if frame is None:
                return pd.DataFrame(columns=["name", "rating", "market_weight"])
            frame = frame.rename(columns={"market weight": "market_weight"})
            frame.index = [str(s) for s in frame.index]
            frame.index.name = "symbol"
            return frame
        return self._cached("industry", f"top:{industry_key}", load)

    def industry_display_names(self) -> dict[str, tuple[str, str]]:
        """industry_key -> (screener sector name, screener industry name), e.g.
        'banks-diversified' -> ('Financial Services', 'Banks—Diversified')."""
        def load() -> dict[str, tuple[str, str]]:
            values = yf.EquityQuery("eq", ["region", "us"]).valid_values
            mapping: dict[str, tuple[str, str]] = {}
            for sector, industries in (values.get("industry") or {}).items():
                for display in industries:
                    mapping[slugify_industry(display)] = (sector, display)
            return mapping
        return self._cached("industry", "display-names", load)

    def sector_display_names(self) -> dict[str, str]:
        """sector_key -> screener sector name, e.g. 'financial-services' -> 'Financial Services'."""
        def load() -> dict[str, str]:
            values = yf.EquityQuery("eq", ["region", "us"]).valid_values
            return {slugify_industry(name): name for name in (values.get("sector") or [])}
        return self._cached("industry", "sector-display-names", load)

    def screen(self, region: str = "us", *, industry_keys: Sequence[str] = (), sector_key: Optional[str] = None,
               size: int = 100, min_market_cap: Optional[float] = None,
               max_market_cap: Optional[float] = None
               ) -> tuple[pd.DataFrame, Optional[int], Optional[str]]:
        """Screener cross-section: common shares on major exchanges of ``region`` ('us' | 'ca') in the given
        industries (keys; several = any of them) or sector, largest market cap first.

        Returns ``(quotes, total_matches, error)``. ``quotes`` has the columns documented on
        ``IndustrySnapshot`` (CDRs / preferreds / warrants already removed). Never raises: on failure the
        frame is empty and ``error`` says why. ``min_market_cap`` / ``max_market_cap`` are in the region's
        local currency (use ``max_market_cap`` = the smallest cap of a full page to fetch the next page).
        """
        region = region.lower()
        empty = pd.DataFrame(columns=list(SCREEN_COLUMNS))
        try:
            names = self.industry_display_names()
            sectors = self.sector_display_names()
        except Exception as exc:  # noqa: BLE001
            return empty, None, f"screener names unavailable: {exc}"
        displays = [names[key][1] for key in industry_keys if key in names]
        unknown = [key for key in industry_keys if key not in names]
        if industry_keys and not displays:
            return empty, None, f"unknown industry key(s) {unknown}"
        sector_display = sectors.get(sector_key) if sector_key else None
        if not displays and not sector_display:
            return empty, None, "nothing to screen for"
        exchanges = CA_SCREEN_EXCHANGES if region == "ca" else US_SCREEN_EXCHANGES
        size = min(max(size, 1), 250)
        # The top of every Canadian screen is CDRs of US mega-caps (NVDA.TO, AAPL.NE ...), which are removed
        # afterwards — so Canada always fetches the full page and is trimmed to ``size`` after filtering.
        fetch_size = 250 if region == "ca" else size

        def load() -> tuple[list[dict[str, Any]], Optional[int]]:
            clauses = [yf.EquityQuery("eq", ["region", region]),
                       yf.EquityQuery("is-in", ["exchange", *exchanges])]
            if displays:
                clauses.append(yf.EquityQuery("eq", ["industry", displays[0]]) if len(displays) == 1
                               else yf.EquityQuery("is-in", ["industry", *displays]))
            else:
                clauses.append(yf.EquityQuery("eq", ["sector", sector_display]))
            if min_market_cap:
                clauses.append(yf.EquityQuery("gt", ["intradaymarketcap", float(min_market_cap)]))
            if max_market_cap:
                clauses.append(yf.EquityQuery("lt", ["intradaymarketcap", float(max_market_cap)]))
            result = yf.screen(yf.EquityQuery("and", clauses), size=fetch_size,
                               sortField="intradaymarketcap", sortAsc=False)
            return _json_safe(result.get("quotes") or []), result.get("total")

        key = f"{region}:{','.join(sorted(industry_keys)) or 'sector=' + str(sector_key)}:{fetch_size}:{min_market_cap or 0:.0f}:{max_market_cap or 0:.0f}"
        try:
            raw_quotes, total = self._cached("screen", key, load)
        except Exception as exc:  # noqa: BLE001
            return empty, None, f"{type(exc).__name__}: {exc}"
        return normalise_screen_quotes(raw_quotes).head(size).reset_index(drop=True), total, None

    def screen_query(self, region: str, clauses: Sequence[Any], *, size: int = 100, offset: int = 0,
                     sort_field: str = "intradaymarketcap", sort_asc: bool = False,
                     kind: str = "screener") -> tuple[list[dict[str, Any]], Optional[int]]:
        """Raw screener page: common shares on the main exchanges of ``region`` matching every clause
        (``yf.EquityQuery`` objects). Returns (Yahoo quotes, total matches). Raises on network failure."""
        region = region.lower()
        exchanges = CA_SCREEN_EXCHANGES if region == "ca" else US_SCREEN_EXCHANGES
        query = yf.EquityQuery("and", [yf.EquityQuery("eq", ["region", region]),
                                       yf.EquityQuery("is-in", ["exchange", *exchanges]), *clauses])
        size = min(max(size, 1), 250)

        def load() -> tuple[list[dict[str, Any]], Optional[int]]:
            result = yf.screen(query, size=size, offset=offset, sortField=sort_field, sortAsc=sort_asc)
            return _json_safe(result.get("quotes") or []), result.get("total")
        key = f"{region}:{json.dumps(query.to_dict(), sort_keys=True)}:{size}:{offset}:{sort_field}:{sort_asc}"
        return self._cached(kind, key, load)

    def universe(self, region: str, min_market_cap: float) -> list[dict[str, Any]]:
        """Every common share in ``region`` worth more than ``min_market_cap`` (local currency), one sector at
        a time so each row carries its sector: [{symbol, name, sector, market_cap, currency, exchange, price}].
        CDRs, preferreds and duplicate share classes are left out. Sectors that fail are skipped."""
        rows: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        for sector in sorted(set(self.sector_display_names().values())):
            offset = 0
            while True:
                try:
                    quotes, total = self.screen_query(region, [yf.EquityQuery("eq", ["sector", sector]),
                                                               yf.EquityQuery("gt", ["intradaymarketcap", float(min_market_cap)])],
                                                      size=250, offset=offset, kind="universe")
                except Exception as exc:  # noqa: BLE001
                    log.warning("universe: sector %s failed (%s)", sector, type(exc).__name__)
                    break
                frame = normalise_screen_quotes(quotes)
                for row in frame.to_dict("records"):
                    name_key = re.sub(r"[^a-z0-9]", "", str(row.get("name") or row["symbol"]).lower())
                    if name_key in seen_names:
                        continue                         # GOOG after GOOGL, BRK-A after BRK-B ...
                    seen_names.add(name_key)
                    rows.append({"symbol": row["symbol"], "name": row.get("name") or row["symbol"], "sector": sector,
                                 "market_cap": row.get("market_cap"), "currency": row.get("currency"),
                                 "exchange": row.get("exchange"), "price": row.get("price")})
                offset += 250
                if not quotes or total is None or offset >= total:
                    break
        return rows

    def screen_industry(self, industry_key: str, region: str = "us", size: int = 60) -> IndustrySnapshot:
        """Cross-section of one industry in one region ('us' | 'ca'), largest market cap first,
        common shares only (CDRs / preferreds / warrants removed). Never raises: on failure the
        snapshot has an empty ``quotes`` frame and ``error`` set."""
        region = region.lower()
        quotes, total, error = self.screen(region, industry_keys=[industry_key], size=size)
        display = None
        try:
            display = self.industry_display_names().get(industry_key, (None, None))[1]
        except Exception:  # noqa: BLE001
            pass
        return IndustrySnapshot(industry_key, display, region, quotes=quotes, total_in_industry=total, error=error)

    def also_watched(self, symbol: str) -> list[tuple[str, float]]:
        """Yahoo 'people also watch' symbols with relevance scores (noisy: may include non-peers)."""
        def load() -> list[tuple[str, float]]:
            from yfinance.data import YfData
            response = YfData().get(
                f"https://query2.finance.yahoo.com/v6/finance/recommendationsbysymbol/{symbol}")
            payload = response.json()
            result = (payload.get("finance") or {}).get("result") or []
            if not result:
                return []
            return [(item["symbol"], float(item.get("score") or 0.0))
                    for item in result[0].get("recommendedSymbols") or [] if item.get("symbol")]
        try:
            return self._cached("also_watched", symbol, load)
        except Exception:  # noqa: BLE001
            return []

    # ------------------------------------------------------------------------------ FX / rates
    def fx(self, from_ccy: str, to_ccy: str) -> tuple[Optional[float], Optional[pd.Series]]:
        """(latest rate, daily history) such that amount_in_from * rate = amount_in_to.
        (1.0, None) for identical currencies; (None, None) if Yahoo has neither direction."""
        from_ccy, to_ccy = (from_ccy or "").upper(), (to_ccy or "").upper()
        if not from_ccy or not to_ccy:
            return None, None
        if from_ccy == to_ccy:
            return 1.0, None

        def load() -> Optional[pd.Series]:
            direct = self.ticker(f"{from_ccy}{to_ccy}=X").history(period="10y", interval="1d", raise_errors=False)
            series = normalise_prices(direct)["Close"]
            if len(series) < 5:
                inverse = self.ticker(f"{to_ccy}{from_ccy}=X").history(period="10y", interval="1d",
                                                                      raise_errors=False)
                inv = normalise_prices(inverse)["Close"]
                series = (1.0 / inv) if len(inv) >= 5 else pd.Series(dtype=float)
            return series.astype(float) if len(series) else None

        try:
            series = self._cached("fx", f"{from_ccy}{to_ccy}", load)
        except Exception:  # noqa: BLE001
            return None, None
        if series is None or not len(series):
            return None, None
        rate = finite(series.iloc[-1])
        return (rate, series) if rate and rate > 0 else (None, None)

    def canada_10y_yield(self) -> Optional[float]:
        """Government of Canada 10-year benchmark bond yield as a fraction (Bank of Canada Valet API)."""
        def load() -> Optional[float]:
            url = "https://www.bankofcanada.ca/valet/observations/BD.CDN.10YR.DQ.YLD/json?recent=5"
            request = urllib.request.Request(url, headers={"User-Agent": "nrscanner/0.1"})
            with urllib.request.urlopen(request, timeout=12) as response:
                payload = json.loads(response.read())
            # Valet returns "recent" observations newest first; sort by date so order never matters.
            dated = sorted(
                (str(obs.get("d")), finite((obs.get("BD.CDN.10YR.DQ.YLD") or {}).get("v")))
                for obs in payload.get("observations", []))
            values = [v for _, v in dated if v is not None]
            if not values:
                raise DataError("Bank of Canada returned no observations")
            return values[-1] / 100.0
        try:
            return self._cached("rates", "canada-10y", load)
        except Exception:  # noqa: BLE001
            return None


def listing_market(exchange: Optional[str]) -> str:
    """Yahoo exchange code -> 'US' | 'CA' | 'OTHER' (OTC venues count as US)."""
    from nrscanner.datatypes import US_OTC_EXCHANGES
    if exchange in US_EXCHANGES or exchange in US_OTC_EXCHANGES:
        return "US"
    if exchange in CA_EXCHANGES:
        return "CA"
    return "OTHER"
