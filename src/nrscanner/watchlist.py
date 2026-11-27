"""Watchlists: your own lists of tickers, each shown with its cycle phase, seasonal window and insider activity.

Lists are kept on this computer in ~/.nrscanner/watchlists.json (NRSCANNER_HOME overrides the folder).

    store = WatchStore()
    store.add("Watchlist", "AAPL")
    build_view(store.get("Watchlist"), provider)   -> WatchView
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional

from nrscanner.datatypes import finite
from nrscanner.fundkind import is_leveraged, kind_label, leverage
from nrscanner.models import WatchList, WatchRow, WatchView
from nrscanner.ownership import CLUSTER_BUYERS, MIN_BUY_VALUE, SIGNAL_DAYS, trades
from nrscanner.timing import MARKET_SYMBOL, analyze_timing
from nrscanner.trust.ledger import default_home

log = logging.getLogger("nrscanner.watchlist")

DEFAULT_LIST = "Watchlist"
MAX_LISTS = 20
MAX_SYMBOLS = 100
_SYMBOL_RE = re.compile(r"^[A-Z0-9^][A-Z0-9.\-=^]{0,14}$")
_NAME_RE = re.compile(r"^[\w .&'()-]{1,40}$")


def clean_symbol(symbol: str) -> Optional[str]:
    text = (symbol or "").strip().upper()
    return text if _SYMBOL_RE.match(text) else None


def clean_name(name: str) -> Optional[str]:
    text = " ".join((name or "").split())
    return text if _NAME_RE.match(text) else None


class WatchStore:
    def __init__(self, path: Optional[Path | str] = None):
        self.path = Path(path) if path else default_home() / "watchlists.json"
        self._lock = threading.Lock()

    def _read(self) -> list[WatchList]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            lists = [WatchList.model_validate(item) for item in data.get("lists", [])]
        except FileNotFoundError:
            lists = []
        except Exception:  # noqa: BLE001 - a damaged file must not stop the dashboard
            log.exception("watchlists file unreadable; starting a fresh one")
            lists = []
        return lists or [WatchList(name=DEFAULT_LIST)]

    def _write(self, lists: list[WatchList]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"lists": [item.model_dump() for item in lists]}, indent=2)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(tmp, self.path)

    def lists(self) -> list[WatchList]:
        with self._lock:
            return self._read()

    def get(self, name: str) -> Optional[WatchList]:
        return next((item for item in self.lists() if item.name == name), None)

    def create(self, name: str) -> list[WatchList]:
        name = clean_name(name)
        if not name:
            raise ValueError("A list name can use letters, numbers and spaces, up to 40 characters.")
        with self._lock:
            lists = self._read()
            if any(item.name.lower() == name.lower() for item in lists):
                raise ValueError(f"There is already a list called {name!r}.")
            if len(lists) >= MAX_LISTS:
                raise ValueError(f"At most {MAX_LISTS} lists.")
            lists.append(WatchList(name=name))
            self._write(lists)
            return lists

    def delete(self, name: str) -> list[WatchList]:
        with self._lock:
            lists = [item for item in self._read() if item.name != name] or [WatchList(name=DEFAULT_LIST)]
            self._write(lists)
            return lists

    def add(self, name: str, symbol: str) -> list[WatchList]:
        symbol = clean_symbol(symbol)
        if not symbol:
            raise ValueError("That does not look like a ticker symbol.")
        with self._lock:
            lists = self._read()
            target = next((item for item in lists if item.name == name), None)
            if target is None:
                raise ValueError(f"There is no list called {name!r}.")
            if symbol not in target.symbols:
                if len(target.symbols) >= MAX_SYMBOLS:
                    raise ValueError(f"A list holds at most {MAX_SYMBOLS} tickers.")
                target.symbols.append(symbol)
                self._write(lists)
            return lists

    def remove(self, name: str, symbol: str) -> list[WatchList]:
        symbol = (symbol or "").strip().upper()
        with self._lock:
            lists = self._read()
            for item in lists:
                if item.name == name and symbol in item.symbols:
                    item.symbols.remove(symbol)
                    self._write(lists)
            return lists


def _insiders(provider: Any, symbol: str, today: date) -> tuple[Optional[str], str]:
    frame = provider.ownership_frame(symbol, "insider_transactions")
    if frame is None:
        return None, ""
    recent = [t for t in trades(frame, today)
              if t.kind == "buy" and (t.value or 0) >= MIN_BUY_VALUE
              and (today - date.fromisoformat(t.date)).days <= SIGNAL_DAYS]
    buyers = {t.insider for t in recent}
    if len(buyers) >= CLUSTER_BUYERS:
        return "cluster_buying", f"{len(buyers)} insiders buying"
    if buyers:
        return "buying", "Insider buying"
    return "none", "No insider buying"


def watch_row(symbol: str, provider: Any, market: Any = None, today: Optional[date] = None) -> WatchRow:
    today = today or datetime.now(timezone.utc).date()
    row = WatchRow(symbol=symbol)
    try:
        info = provider.info(symbol)
    except Exception as exc:  # noqa: BLE001
        row.kind, row.error = "unknown", f"No quote ({type(exc).__name__})"
        return row
    row.name = info.get("longName") or info.get("shortName") or symbol
    row.currency = info.get("currency") or "USD"
    row.kind = "etf" if info.get("quoteType") == "ETF" else "stock"
    if row.kind == "etf":
        category = info.get("category")
        leveraged = is_leveraged(info.get("longName") or info.get("shortName"), category, finite(info.get("beta3Year")))
        row.kind_label = kind_label(leverage(info.get("longName") or info.get("shortName"), category)) if leveraged else "ETF"
    row.price = finite(info.get("regularMarketPrice")) or finite(info.get("currentPrice"))
    previous = finite(info.get("regularMarketPreviousClose")) or finite(info.get("previousClose"))
    if row.price and previous:
        row.change_pct = row.price / previous - 1.0
    try:
        timing = analyze_timing(symbol, provider.monthly(symbol), today, currency=row.currency, market=market)
        if timing.cycle.available:
            row.phase, row.phase_label, row.confidence = timing.cycle.phase, timing.cycle.phase_label, timing.cycle.confidence
        rank = {"open": 0, "next": 1, "later": 2, "ending": 3}
        upcoming = sorted(timing.seasonal.windows, key=lambda w: (rank.get(w.status, 4), w.months_to_start))
        if upcoming:
            row.window = upcoming[0].model_copy(update={"history": []})
    except Exception as exc:  # noqa: BLE001
        log.warning("watchlist timing failed for %s (%s)", symbol, exc)
    if row.kind == "stock":
        try:
            row.insider_signal, row.insider_label = _insiders(provider, symbol, today)
        except Exception:  # noqa: BLE001
            pass
    if row.kind_label and row.kind_label != "ETF":
        row.alerts.append(f"{row.kind_label} — built for day-trading, not for holding")
    if row.phase in ("trough", "early_rise") and row.confidence in ("high", "medium"):
        row.alerts.append(f"{row.phase_label} of its swing")
    if row.window and row.window.status in ("open", "next"):
        row.alerts.append(f"{row.window.label} window {'open' if row.window.status == 'open' else 'opens next month'}")
    if row.insider_signal in ("cluster_buying", "buying"):
        row.alerts.append(row.insider_label)
    return row


def build_view(watch: WatchList, provider: Any, today: Optional[date] = None) -> WatchView:
    try:
        market = provider.monthly(MARKET_SYMBOL)
    except Exception:  # noqa: BLE001
        market = None
    rows = provider.map(lambda s: watch_row(s, provider, market, today), watch.symbols) if watch.symbols else []
    rows = [r if isinstance(r, WatchRow) else WatchRow(symbol=s, error=f"{type(r).__name__}")
            for s, r in zip(watch.symbols, rows)]
    alerts = [f"{r.symbol}: {a}" for r in rows for a in r.alerts]
    return WatchView(name=watch.name, rows=rows, alerts=alerts)
