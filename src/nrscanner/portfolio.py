"""Your portfolio: what you own, what it is worth, and what a fund manager would flag about it.

Trades are kept on this computer in ~/.nrscanner/portfolio.json (NRSCANNER_HOME overrides the folder).

    store = PortfolioStore()
    store.add("AAPL", "buy", 10, 180.0, date(2026, 3, 2), note="Services keep growing")
    build_portfolio(store.load(), provider)          -> PortfolioView

Gains use the average-cost method. Totals are shown in one base currency (CAD or USD): what you paid is
converted at the exchange rate of the day you bought, today's value at today's rate.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import tempfile
import threading
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import pandas as pd

from nrscanner import fmt
from nrscanner.datatypes import finite
from nrscanner.etf import SECTOR_NAMES, _is_fund, reset_cost
from nrscanner.fundkind import is_leveraged, kind_label, leverage
from nrscanner.swing.calls import swing_status
from nrscanner.models import (
    CurrencyShare,
    Exposure,
    IndexComparison,
    PortfolioAlert,
    PortfolioFile,
    PortfolioView,
    Position,
    Quote,
    Scenario,
    Trade,
)
from nrscanner.peers.discover import name_tokens, strip_suffix
from nrscanner.trust.ledger import default_home
from nrscanner.watchlist import clean_symbol

log = logging.getLogger("nrscanner.portfolio")

MAX_TRADES = 2000
STOCK_LIMIT = 0.10                 # one company above this share of the money is flagged
SECTOR_GAP = 0.15                  # a sector this far above its S&P 500 weight ...
SECTOR_MIN = 0.25                  # ... and at least this big is flagged
EARNINGS_DAYS = 14
REVIEW_DROP = -0.25                # down this much from cost: re-check the reason for owning it
LOOK_THROUGH_MIN = 0.02            # funds inside a fund smaller than this are not opened
INDEX_FUND = {"CAD": ("VFV.TO", "the S&P 500 through VFV"), "USD": ("VOO", "the S&P 500 through VOO")}
SECTOR_SOURCE = "VOO"              # whose sector weights stand for the S&P 500
SP500, TSX = "^GSPC", "^GSPTSE"

# (id, name, period text, start, end, price data used)
SCENARIOS = (
    ("2008", "2008 financial crisis", "October 2007 to February 2009, month-end prices", date(2007, 10, 1), date(2009, 2, 1), "monthly"),
    ("2020", "2020 COVID crash", "February 19 to March 23, 2020", date(2020, 2, 19), date(2020, 3, 23), "daily"),
    ("2022", "2022 rate-rise bear market", "January 3 to October 12, 2022", date(2022, 1, 3), date(2022, 10, 12), "daily"),
)

STOCK_SECTORS = {
    "technology": "technology", "financial services": "financial_services", "healthcare": "healthcare",
    "consumer cyclical": "consumer_cyclical", "consumer defensive": "consumer_defensive", "energy": "energy",
    "industrials": "industrials", "basic materials": "basic_materials", "utilities": "utilities",
    "real estate": "realestate", "communication services": "communication_services",
}
SECTOR_LABELS = dict(SECTOR_NAMES, bonds_cash="Bonds, cash and other", unknown="Not published")
# a fund with no published sector split, read from its name (SOXL -> semiconductors -> technology)
_NAME_SECTORS = (
    (re.compile(r"semiconductor|technology|\btech\b|software|cloud|cyber|internet|artificial intelligence|\bai\b|nasdaq|fang", re.I), "technology"),
    (re.compile(r"\bbank|financial|insurance", re.I), "financial_services"),
    (re.compile(r"energy|\boil\b|natural gas|crude", re.I), "energy"),
    (re.compile(r"health|biotech|pharma", re.I), "healthcare"),
    (re.compile(r"utilit", re.I), "utilities"),
    (re.compile(r"real estate|\breit", re.I), "realestate"),
    (re.compile(r"gold|silver|miner|mining|lithium|uranium|materials", re.I), "basic_materials"),
    (re.compile(r"homebuild|retail|consumer discretionary", re.I), "consumer_cyclical"),
    (re.compile(r"aerospace|defen[cs]e|industrial", re.I), "industrials"),
)


def cash(value: Any, currency: str) -> str:
    """Whole money: C$24,310 / -$1,205."""
    v = finite(value)
    if v is None:
        return fmt.DASH
    return f"{'-' if v < 0 else ''}{fmt.currency_symbol(currency)}{abs(v):,.0f}"


# ------------------------------------------------------------------------------------------ the trades
def check_trades(trades: list[Trade]) -> None:
    """Raise ValueError if any sale sells more shares than were held on its date."""
    held: dict[str, float] = {}
    for trade in sorted(trades, key=lambda t: t.date):          # stable: same-day trades keep their order
        now = held.get(trade.symbol, 0.0)
        if trade.side == "buy":
            held[trade.symbol] = now + trade.shares
        else:
            if trade.shares > now + 1e-6:
                raise ValueError(f"On {trade.date:%B %-d, %Y} you held {now:g} shares of {trade.symbol}, "
                                 f"so a sale of {trade.shares:g} is not possible. Add the purchase first.")
            held[trade.symbol] = now - trade.shares


def make_trade(symbol: str, side: str, shares: Any, price: Any, when: Any, note: str = "",
               today: Optional[date] = None) -> Trade:
    today = today or datetime.now(timezone.utc).date()
    clean = clean_symbol(symbol)
    if not clean:
        raise ValueError("That does not look like a ticker symbol.")
    if side not in ("buy", "sell"):
        raise ValueError("A trade is a buy or a sell.")
    try:
        shares_value, price_value = float(shares), float(price)
    except (TypeError, ValueError):
        raise ValueError("Shares and price must be numbers.") from None
    if not math.isfinite(shares_value) or not 0 < shares_value <= 1e9:
        raise ValueError("Shares must be more than zero.")
    if not math.isfinite(price_value) or not 0 < price_value <= 1e7:
        raise ValueError("The price per share must be more than zero.")
    try:
        day = when if isinstance(when, date) else date.fromisoformat(str(when))
    except ValueError:
        raise ValueError("The date must look like 2026-03-15.") from None
    if day > today:
        raise ValueError("The date cannot be in the future.")
    if day.year < 1970:
        raise ValueError("That date is too far back.")
    text = " ".join(str(note or "").split())[:240]
    return Trade(id=uuid.uuid4().hex[:12], symbol=clean, side=side, shares=shares_value, price=price_value,
                 date=day, note=text)


class PortfolioStore:
    def __init__(self, path: Optional[Path | str] = None):
        self.path = Path(path) if path else default_home() / "portfolio.json"
        self._lock = threading.Lock()

    def _read(self) -> PortfolioFile:
        try:
            return PortfolioFile.model_validate(json.loads(self.path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return PortfolioFile()
        except Exception:  # noqa: BLE001 - keep the damaged file for the user, start empty
            log.exception("portfolio file unreadable")
            try:
                self.path.replace(self.path.with_suffix(".damaged.json"))
            except OSError:
                pass
            return PortfolioFile()

    def _write(self, data: PortfolioFile) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(data.model_dump_json(indent=2))
        os.replace(tmp, self.path)

    def load(self) -> PortfolioFile:
        with self._lock:
            return self._read()

    def add(self, symbol: str, side: str, shares: Any, price: Any, when: Any, note: str = "") -> PortfolioFile:
        trade = make_trade(symbol, side, shares, price, when, note)
        with self._lock:
            data = self._read()
            if len(data.trades) >= MAX_TRADES:
                raise ValueError(f"At most {MAX_TRADES} trades.")
            trades = data.trades + [trade]
            check_trades(trades)
            data.trades = trades
            self._write(data)
            return data

    def delete(self, trade_id: str) -> PortfolioFile:
        with self._lock:
            data = self._read()
            trades = [t for t in data.trades if t.id != trade_id]
            if len(trades) == len(data.trades):
                raise ValueError("That trade is not in your portfolio.")
            try:
                check_trades(trades)
            except ValueError:
                raise ValueError("A later sale depends on this purchase. Delete the sale first.") from None
            data.trades = trades
            self._write(data)
            return data

    def set_base(self, base: str) -> PortfolioFile:
        base = (base or "").upper()
        if base not in ("CAD", "USD"):
            raise ValueError("Totals can be shown in CAD or USD.")
        with self._lock:
            data = self._read()
            data.base = base
            self._write(data)
            return data


# ------------------------------------------------------------------------------------------ helpers
@dataclass
class Book:
    """One symbol's running position, average-cost method."""

    shares: float = 0.0
    cost: float = 0.0              # own currency
    cost_base: float = 0.0
    realized_base: float = 0.0
    first_bought: Optional[date] = None
    notes: list[str] = field(default_factory=list)


def replay(trades: list[Trade], rate_on: Callable[[str, date], Optional[float]], currency_of: Callable[[str], str]) -> dict[str, Book]:
    books: dict[str, Book] = {}
    for trade in sorted(trades, key=lambda t: t.date):
        book = books.setdefault(trade.symbol, Book())
        rate = rate_on(currency_of(trade.symbol), trade.date)
        rate = 1.0 if rate is None else rate
        amount = trade.shares * trade.price
        if trade.note:
            book.notes.append(f"{'Bought' if trade.side == 'buy' else 'Sold'} {trade.date:%b %-d, %Y}: {trade.note}")
        if trade.side == "buy":
            if book.shares <= 1e-9:
                book.first_bought = trade.date
            book.shares += trade.shares
            book.cost += amount
            book.cost_base += amount * rate
            continue
        if book.shares <= 1e-9:
            continue
        sold = min(trade.shares, book.shares)
        part = sold / book.shares
        book.realized_base += sold * trade.price * rate - book.cost_base * part
        book.cost -= book.cost * part
        book.cost_base -= book.cost_base * part
        book.shares -= sold
        if book.shares <= 1e-9:
            book.shares, book.cost, book.cost_base = 0.0, 0.0, 0.0
    return books


def _sector_key(text: Optional[str]) -> Optional[str]:
    return STOCK_SECTORS.get(str(text or "").strip().lower())


def _sector_from_name(name: str) -> Optional[str]:
    return next((key for pattern, key in _NAME_SECTORS if pattern.search(name or "")), None)


def _company_key(symbol: Optional[str], name: Optional[str]) -> tuple[str, set[str]]:
    root = strip_suffix(symbol or "").replace(".", "-") if symbol else ""
    tokens = {t for t in name_tokens(name) if len(t) >= 3}
    return root or " ".join(sorted(tokens)), tokens


def _asof(series: pd.Series, when: date) -> Optional[float]:
    if series is None or not len(series):
        return None
    value = series.asof(pd.Timestamp(when))
    return finite(value)


def _period_return(series: pd.Series, start: date, end: date) -> Optional[float]:
    """Return from ``start`` to ``end``, or None if the prices do not reach back to the start."""
    if series is None or len(series) < 2 or series.index[0] > pd.Timestamp(start) + pd.Timedelta(days=5):
        return None
    first, last = _asof(series, start), _asof(series, end)
    return last / first - 1.0 if first and last else None


def _earnings(info: dict[str, Any]) -> Optional[date]:
    for key in ("earningsTimestampStart", "earningsTimestamp"):
        stamp = finite(info.get(key))
        if stamp:
            try:
                return datetime.fromtimestamp(stamp, tz=timezone.utc).date()
            except (OverflowError, OSError, ValueError):
                continue
    return None


def quote(symbol: str, provider: Any) -> Quote:
    """Name, price and kind for the add-a-trade form. Raises if Yahoo has no quote."""
    info = provider.info(symbol)
    name = str(info.get("longName") or info.get("shortName") or symbol)
    out = Quote(symbol=symbol, name=name, currency=str(info.get("currency") or "USD").upper(),
                price=finite(info.get("regularMarketPrice")) or finite(info.get("currentPrice"))
                or finite(info.get("previousClose")))
    if info.get("quoteType") == "ETF":
        out.kind = "etf"
        if is_leveraged(name, info.get("category"), finite(info.get("beta3Year"))):
            out.kind, out.kind_label = "leveraged", kind_label(leverage(name, info.get("category")))
        else:
            out.kind_label = "ETF"
    return out


# ------------------------------------------------------------------------------------------ the view
def build_portfolio(data: PortfolioFile, provider: Any, today: Optional[date] = None) -> PortfolioView:
    today = today or datetime.now(timezone.utc).date()
    base = data.base
    view = PortfolioView(as_of=datetime.now(timezone.utc).isoformat(timespec="seconds"), base=base, trades=sorted(
        data.trades, key=lambda t: t.date, reverse=True))
    if not data.trades:
        view.notes = ["Add what you own with the form above: the ticker, how many shares, the price you paid and "
                      "the date. Add a sale the same way."]
        return view

    symbols = list(dict.fromkeys(t.symbol for t in data.trades))
    infos: dict[str, Any] = dict(zip(symbols, provider.map(provider.info, symbols)))
    currency_of = lambda s: str((infos.get(s) or {}).get("currency") or "USD").upper() if isinstance(infos.get(s), dict) else "USD"  # noqa: E731

    fx_cache: dict[str, tuple[Optional[float], Optional[pd.Series]]] = {}

    def fx(ccy: str) -> tuple[Optional[float], Optional[pd.Series]]:
        if ccy not in fx_cache:
            try:
                fx_cache[ccy] = provider.fx(ccy, base)
            except Exception:  # noqa: BLE001
                fx_cache[ccy] = (None, None)
        return fx_cache[ccy]

    def rate_on(ccy: str, when: Optional[date] = None) -> Optional[float]:
        if ccy == base:
            return 1.0
        rate, series = fx(ccy)
        if when is not None and series is not None and len(series):
            past = _asof(series, when)
            return past if past else finite(series.iloc[0])
        return rate

    view.usd_cad = rate_on("USD") if base == "CAD" else (1.0 / rate_on("CAD") if rate_on("CAD") else None)
    books = replay(data.trades, rate_on, currency_of)

    # ---- positions
    positions: list[Position] = []
    for symbol in symbols:
        book, info = books.get(symbol, Book()), infos.get(symbol)
        position = Position(symbol=symbol, shares=round(book.shares, 6), realized_base=book.realized_base or None,
                            first_bought=book.first_bought, notes=book.notes[-3:])
        if not isinstance(info, dict):
            position.error = f"No price from Yahoo ({type(info).__name__ if info is not None else 'no data'})."
            position.name = symbol
            positions.append(position)
            continue
        position.name = str(info.get("longName") or info.get("shortName") or symbol)
        position.currency = currency_of(symbol)
        category, beta = info.get("category"), finite(info.get("beta3Year"))
        if info.get("quoteType") == "ETF":
            if is_leveraged(position.name, category, beta):
                position.kind, position.leverage = "leveraged", leverage(position.name, category)
                position.kind_label = kind_label(position.leverage)
            else:
                position.kind, position.kind_label = "etf", "ETF"
        elif info.get("quoteType") != "EQUITY":
            position.kind, position.kind_label = "other", str(info.get("quoteType") or "").title()
        price = finite(info.get("regularMarketPrice")) or finite(info.get("currentPrice")) or finite(info.get("previousClose"))
        previous = finite(info.get("regularMarketPreviousClose")) or finite(info.get("previousClose"))
        position.price = price
        if price and previous:
            position.change_pct = price / previous - 1.0
        if position.kind == "stock":
            position.sector = SECTOR_LABELS.get(_sector_key(info.get("sector")) or "", info.get("sector") or "")
            when = _earnings(info)
            if when and 0 <= (when - today).days <= 60:
                position.earnings_date = when
        if book.shares > 1e-9:
            rate = rate_on(position.currency)
            position.avg_cost = book.cost / book.shares
            position.cost_base = book.cost_base
            position.days_held = (today - book.first_bought).days if book.first_bought else None
            if price:
                position.value = book.shares * price
                position.gain = position.value - book.cost
                position.gain_pct = position.gain / book.cost if book.cost else None
                if rate:
                    position.value_base = position.value * rate
                    position.gain_base = position.value_base - book.cost_base
                    if position.change_pct is not None:
                        position.day_change_base = position.value_base - position.value_base / (1.0 + position.change_pct)
                else:
                    position.error = f"No {position.currency}→{base} exchange rate from Yahoo."
        positions.append(position)

    held = [p for p in positions if p.shares > 1e-9]
    view.closed = [p for p in positions if p.shares <= 1e-9 and p.realized_base is not None]
    total = sum(p.value_base or 0.0 for p in held)
    for p in held:
        p.weight = (p.value_base / total) if total and p.value_base is not None else None
    held.sort(key=lambda p: -(p.value_base or 0.0))
    view.positions = held
    view.value = total or None
    cost = sum(p.cost_base or 0.0 for p in held if p.value_base is not None)
    view.cost = cost or None
    view.gain = (total - cost) if total and cost else None
    view.gain_pct = view.gain / cost if view.gain is not None and cost else None
    day = sum(p.day_change_base or 0.0 for p in held)
    view.day_change = day if any(p.day_change_base is not None for p in held) else None
    view.day_change_pct = day / (total - day) if view.day_change is not None and total - day else None
    view.realized = sum(p.realized_base or 0.0 for p in positions) or None
    by_ccy: dict[str, float] = {}
    for p in held:
        if p.value_base:
            by_ccy[p.currency] = by_ccy.get(p.currency, 0.0) + p.value_base
    view.currencies = [CurrencyShare(currency=c, weight=v / total) for c, v in sorted(by_ccy.items(), key=lambda x: -x[1])] if total else []
    if not total:
        view.errors.append("No prices could be loaded for your holdings. Try again in a minute.")
        return view

    # ---- what is inside the funds
    funds = [p.symbol for p in held if p.kind == "etf"]
    profiles: dict[str, dict[str, Any]] = {}
    for symbol, profile in zip(funds, provider.map(provider.fund_profile, funds)):
        profiles[symbol] = profile if isinstance(profile, dict) else {}
    inner_profiles: dict[str, Any] = {}
    for _ in range(2):                                   # XEQT -> XTOT -> ITOT: two levels of funds inside funds
        opened = list(profiles.values()) + [v for v in inner_profiles.values() if isinstance(v, dict)]
        wanted = sorted({h["symbol"] for prof in opened for h in prof.get("top_holdings") or []
                         if h.get("symbol") and (finite(h.get("weight")) or 0) >= LOOK_THROUGH_MIN
                         and _is_fund(str(h.get("name") or ""), h.get("symbol"))} - set(profiles) - set(inner_profiles))[:12]
        if not wanted:
            break
        inner_profiles.update(zip(wanted, provider.map(provider.fund_profile, wanted)))
    try:
        market_profile = provider.fund_profile(SECTOR_SOURCE)
    except Exception:  # noqa: BLE001
        market_profile = {}
    market_sectors = market_profile.get("sectors") if isinstance(market_profile, dict) else {}

    def companies_in(profile: dict[str, Any], depth: int = 0) -> list[tuple[Optional[str], str, float]]:
        out = []
        for h in profile.get("top_holdings") or []:
            weight = finite(h.get("weight")) or 0.0
            symbol, name = h.get("symbol"), str(h.get("name") or h.get("symbol") or "")
            sub = (inner_profiles.get(symbol) or profiles.get(symbol)) if symbol else None
            if depth < 2 and isinstance(sub, dict) and sub.get("top_holdings") and _is_fund(name, symbol):
                out.extend((s, n, w * weight) for s, n, w in companies_in(sub, depth + 1))
            elif not _is_fund(name, symbol):
                out.append((symbol, name, weight))
        return out

    sectors: dict[str, Exposure] = {}
    companies: list[Exposure] = []
    company_tokens: list[set[str]] = []

    def add_sector(key: str, weight: float, symbol: str, direct: bool) -> None:
        row = sectors.setdefault(key, Exposure(id=key, name=SECTOR_LABELS.get(key, key.replace("_", " ").title())))
        row.weight += weight
        if direct:
            row.direct += weight
        else:
            row.via_funds += weight
        if symbol not in row.sources:
            row.sources.append(symbol)

    def add_company(symbol: Optional[str], name: str, weight: float, source: str, direct: bool) -> None:
        key, tokens = _company_key(symbol, name)
        for row, known in zip(companies, company_tokens):
            if row.id == key and (not tokens or not known or tokens & known):
                break
        else:
            row = Exposure(id=key, name=name or key)
            companies.append(row)
            company_tokens.append(tokens)
        row.weight += weight
        if direct:
            row.direct += weight
            row.name = name or row.name
        else:
            row.via_funds += weight
        if source not in row.sources:
            row.sources.append(source)

    known_share = 0.0
    for p in held:
        w = p.weight or 0.0
        if p.kind == "stock":
            add_sector(_sector_key((infos.get(p.symbol) or {}).get("sector")) or "unknown", w, p.symbol, True)
            add_company(p.symbol, p.name, w, p.symbol, True)
            known_share += w
            continue
        if p.kind == "leveraged" or p.kind == "other":
            add_sector(_sector_from_name(p.name) or "unknown", w, p.symbol, False)
            continue
        profile = profiles.get(p.symbol) or {}
        parent = next((inner_profiles.get(h.get("symbol")) for h in (profile.get("top_holdings") or [])[:1]
                       if (finite(h.get("weight")) or 0) >= 0.5), None)
        raw_sectors = profile.get("sectors") or (parent or {}).get("sectors") or {}
        stock_raw = finite((profile.get("asset_classes") or (parent or {}).get("asset_classes") or {}).get("stockPosition"))
        stock_share = 1.0 if stock_raw is None else min(1.0, max(0.0, stock_raw))   # unknown: assume stocks
        total_sector = sum(raw_sectors.values())
        if stock_share > 0:
            if raw_sectors and total_sector > 0:
                for key, share in raw_sectors.items():
                    add_sector(key, w * stock_share * share / total_sector, p.symbol, False)
            else:
                add_sector(_sector_from_name(p.name) or "unknown", w * stock_share, p.symbol, False)
        if stock_share < 0.98:
            add_sector("bonds_cash", w * (1.0 - stock_share), p.symbol, False)
        for symbol, name, share in companies_in(profile):
            add_company(symbol, name, w * share, p.symbol, False)
            known_share += w * share

    market_total = sum((market_sectors or {}).values())
    for row in sectors.values():
        if market_total and row.id in market_sectors:
            row.benchmark = market_sectors[row.id] / market_total
        elif market_total and row.id not in ("unknown", "bonds_cash"):
            row.benchmark = 0.0
    view.sectors = sorted(sectors.values(), key=lambda r: -r.weight)
    view.companies = sorted(companies, key=lambda r: -r.weight)[:15]
    view.look_through_share = known_share

    # ---- price histories (scenarios, the index comparison, leveraged funds)
    index_symbol, index_name = INDEX_FUND[base]
    daily_symbols = list(dict.fromkeys([p.symbol for p in held] + [SP500, TSX, index_symbol]))
    bars = dict(zip(daily_symbols, provider.map(provider.bars, daily_symbols)))
    monthly_symbols = list(dict.fromkeys([p.symbol for p in held] + [SP500, TSX]))
    monthly = dict(zip(monthly_symbols, provider.map(provider.monthly, monthly_symbols))) if hasattr(provider, "monthly") else {}

    def daily_total(symbol: str, column: str = "AdjClose") -> pd.Series:
        frame = bars.get(symbol)
        if isinstance(frame, pd.DataFrame) and len(frame) and column in frame.columns:
            return frame[column].astype(float)
        return pd.Series(dtype=float)

    def series_for(symbol: str, kind: str) -> pd.Series:
        if kind == "monthly":
            value = monthly.get(symbol)
            return value if isinstance(value, pd.Series) else pd.Series(dtype=float)
        return daily_total(symbol, "AdjClose" if not symbol.startswith("^") else "Close")

    view.scenarios = _scenarios(held, series_for, total, base)
    view.index = _index_comparison(data.trades, held, daily_total(index_symbol, "Close"), index_symbol, index_name,
                                   rate_on, currency_of, base, today)

    # ---- what a fund manager would flag
    view.alerts = _alerts(held, view, daily_total, base, today)
    view.notes = [
        f"Prices from Yahoo Finance, up to 15 minutes old. Totals are in {base}: what you paid is converted at the "
        "exchange rate of the day you bought, today's value at today's rate.",
        "Gains use the average cost of your shares. Dividends you received are not counted.",
        "Funds are looked through using the largest holdings Yahoo publishes (usually the top 10), so smaller "
        "holdings are not in the company list. Sector splits cover the whole fund.",
    ]
    return view


def _scenarios(held: list[Position], series_for: Callable[[str, str], pd.Series], total: float, base: str) -> list[Scenario]:
    out = []
    for sid, name, period, start, end, kind in SCENARIOS:
        sp = _period_return(series_for(SP500, kind), start, end)
        tsx = _period_return(series_for(TSX, kind), start, end)
        result, stand_ins, missing = 0.0, [], False
        for p in held:
            r = _period_return(series_for(p.symbol, kind), start, end)
            if r is None:
                if sp is None:
                    missing = True
                    break
                factor = p.leverage if p.kind == "leveraged" and p.leverage else 1.0
                r = max(-0.99, factor * sp)
                stand_ins.append(p.symbol)
            result += (p.weight or 0.0) * r
        if missing or not held:
            continue
        loss = result * total
        text = (f"Your holdings as they are today would have {'fallen' if result < 0 else 'risen'} about "
                f"{fmt.pct(abs(result), 0)}: {cash(abs(loss), base)} {'lost' if loss < 0 else 'gained'} on today's "
                f"{cash(total, base)}.")
        if sp is not None:
            text += f" The S&P 500 {'fell' if sp < 0 else 'rose'} {fmt.pct(abs(sp), 0)}"
            text += f" and the TSX {'fell' if (tsx or 0) < 0 else 'rose'} {fmt.pct(abs(tsx), 0)}." if tsx is not None else "."
        if stand_ins:
            text += (f" {', '.join(stand_ins)} did not trade then, so the S&P 500's move stands in for "
                     f"{'it' if len(stand_ins) == 1 else 'them'} (times the multiple for a leveraged fund).")
        out.append(Scenario(id=sid, name=name, period=period, portfolio=result, loss_base=loss, sp500=sp, tsx=tsx,
                            stand_ins=stand_ins, text=text))
    return out


def _index_comparison(trades: list[Trade], held: list[Position], closes: pd.Series, symbol: str, name: str,
                      rate_on: Callable[..., Optional[float]], currency_of: Callable[[str], str], base: str,
                      today: date) -> Optional[IndexComparison]:
    if closes is None or len(closes) < 2:
        return None
    no_price = {p.symbol for p in held if p.value_base is None}
    skipped = sorted({t.symbol for t in trades if pd.Timestamp(t.date) < closes.index[0]} | no_price)
    units = 0.0
    for trade in sorted(trades, key=lambda t: t.date):
        if trade.symbol in skipped:
            continue
        price = _asof(closes, trade.date)
        rate = rate_on(currency_of(trade.symbol), trade.date)
        if not price or not rate:
            continue
        amount = trade.shares * trade.price * rate
        units += amount / price if trade.side == "buy" else -amount / price
    index_value = units * float(closes.iloc[-1])
    yours = sum(p.value_base or 0.0 for p in held if p.symbol not in skipped)
    difference = yours - index_value
    first = min((t.date for t in trades), default=today)
    text = (f"If every {base} dollar you put in had gone into {name} on the same days, and come out when you "
            f"sold, it would be worth {cash(index_value, base)} today. Your holdings are worth {cash(yours, base)}: "
            f"{cash(abs(difference), base)} {'more' if difference >= 0 else 'less'}. Neither figure counts dividends.")
    if (today - first).days < 365:
        text += " Less than a year in, this says little yet; it means more after two or three years."
    if skipped:
        text += f" Left out: {', '.join(skipped)} (no price today, or bought before the index fund's price history starts)."
    return IndexComparison(symbol=symbol, name=name, yours=yours, index_value=index_value, difference=difference,
                           skipped=skipped, text=text)


def _alerts(held: list[Position], view: PortfolioView, daily_total: Callable[..., pd.Series], base: str,
            today: date) -> list[PortfolioAlert]:
    alerts: list[PortfolioAlert] = []
    fund_set = {p.symbol for p in held if p.kind == "etf"}
    via_text = lambda row: ", ".join(s for s in row.sources if s in fund_set)          # noqa: E731
    own_symbol = lambda row: next((s for s in row.sources if s not in fund_set), None)  # noqa: E731
    for p in held:
        if p.kind != "leveraged":
            continue
        w = p.weight or 0.0
        factor = abs(p.leverage) if p.leverage else None
        detail = (f"It resets every day, so held for weeks or months it can lose money even when what it follows "
                  f"goes up. It is {fmt.pct(w, 1)} of your money")
        detail += f" but moves like {fmt.pct(w * factor, 1)}." if factor and factor != 1 else "."
        if p.days_held is not None:
            detail += f" You have held it for {p.days_held} day{'s' if p.days_held != 1 else ''}."
        cost = reset_cost(daily_total(p.symbol), p.leverage, 1) if p.leverage else None
        if cost:
            followed, _, fund = cost
            detail += (f" Over the last 12 months what it follows {'rose' if followed >= 0 else 'fell'} "
                       f"{fmt.pct(abs(followed), 0)}, and the fund {'rose' if fund >= 0 else 'fell'} {fmt.pct(abs(fund), 0)}.")
        alerts.append(PortfolioAlert(level="fail", symbol=p.symbol,
                                     title=f"{p.symbol} is a {p.kind_label or 'leveraged fund'}: built for day-trading, not for holding",
                                     detail=detail))
        if p.leverage and p.leverage > 1:                   # a 2x or 3x bull fund: hold it against the tested swing plan
            p.swing = swing_status(daily_total(p.symbol), p.leverage, p.first_bought, gain_pct=p.gain_pct,
                                   weight=p.weight, symbol=p.symbol)
            if p.swing and p.swing.action == "sell":
                alerts.append(PortfolioAlert(level="warn", symbol=p.symbol,
                                             title=f"{p.symbol}: the quick-swing plan would sell at the next open",
                                             detail="Why: " + p.swing.text.split(" — ", 1)[-1]))

    for row in view.companies:
        if row.weight <= STOCK_LIMIT:
            continue
        via = f", including {fmt.pct(row.via_funds, 1)} through {via_text(row)}" \
            if row.via_funds >= 0.005 and row.direct > 0 else ""
        alerts.append(PortfolioAlert(level="warn", symbol=own_symbol(row) if row.direct else None,
                                     title=f"{row.name} is {fmt.pct(row.weight, 0)} of your money{via}",
                                     detail=f"Many professionals keep any one company to 5–10%. If it halved, your whole "
                                            f"portfolio would fall about {fmt.pct(row.weight / 2, 0)}."))

    for row in view.sectors:
        if row.id in ("unknown", "bonds_cash") or row.benchmark is None:
            continue
        if row.weight >= SECTOR_MIN and row.weight - row.benchmark >= SECTOR_GAP:
            alerts.append(PortfolioAlert(level="warn", title=f"{row.name} is {fmt.pct(row.weight, 0)} of your money, "
                                                             f"against {fmt.pct(row.benchmark, 0)} of the S&P 500",
                                         detail=f"Companies in one industry tend to rise and fall together, so this works "
                                                f"like one big bet on {row.name.lower()}. It comes from: "
                                                f"{', '.join(row.sources[:8])}{'…' if len(row.sources) > 8 else ''}."))

    overlap = [r for r in view.companies if r.direct >= 0.001 and r.via_funds >= 0.001]
    if overlap:
        parts = [f"{r.name} {fmt.pct(r.weight, 1)} ({fmt.pct(r.direct, 1)} as {own_symbol(r)} + "
                 f"{fmt.pct(r.via_funds, 1)} through {via_text(r)})" for r in overlap[:5]]
        alerts.append(PortfolioAlert(level="info", title=f"You own {len(overlap)} compan{'y' if len(overlap) == 1 else 'ies'} "
                                                         "twice — directly and inside your funds",
                                     detail="That is fine if you mean it, but the real share is the total: " + "; ".join(parts) + "."))

    for p in held:
        if p.earnings_date and 0 <= (p.earnings_date - today).days <= EARNINGS_DAYS:
            days = (p.earnings_date - today).days
            when = "today" if days == 0 else "tomorrow" if days == 1 else f"in {days} days"
            alerts.append(PortfolioAlert(level="info", symbol=p.symbol,
                                         title=f"{p.symbol} reports results {when} ({p.earnings_date:%b %-d})",
                                         detail="Shares often jump or drop sharply the day after. If you planned to add "
                                                "or trim, decide before, not in the excitement after."))
    for p in held:
        if p.gain_pct is not None and p.gain_pct <= REVIEW_DROP and p.kind != "leveraged":
            note = f" Your note: “{p.notes[-1].split(': ', 1)[-1]}”" if p.notes else ""
            alerts.append(PortfolioAlert(level="info", symbol=p.symbol,
                                         title=f"{p.symbol} is {fmt.pct(abs(p.gain_pct), 0)} below what you paid",
                                         detail="Ask whether the reason you bought it still holds — not whether the price "
                                                "will come back. " + ("Open its full check to see the business today."
                                                                      if p.kind == "stock" else "Open its fund check.") + note))
    if not alerts:
        alerts.append(PortfolioAlert(level="info", title="Nothing stands out",
                                     detail="No single company or industry dominates, and there are no leveraged funds."))
    order = {"fail": 0, "warn": 1, "info": 2}
    return sorted(alerts, key=lambda a: order[a.level])
