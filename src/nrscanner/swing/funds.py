"""Which stock each 2x fund follows, read from the funds' names.

Yahoo's fund screener lists every leveraged equity ETF with its full name:

    GraniteShares 2x Long NVDA Daily ETF        Direxion Daily TSLA Bull 2X Shares
    T-Rex 2X Long Tesla Daily Target ETF        Corgi AMD 2x Daily ETF

``by_stock`` turns that list into {stock ticker: its 2x funds, most traded first}. A name that says a ticker in
capitals is taken at its word; a lower-case ticker or a company name ("Nvda", "Tesla") counts only when it is
a company on the tested list or a ticker another fund spells out. Index, sector and commodity funds name no
single stock and drop out. ``follows`` then checks a pairing against prices: a fund that does not move about
twice its stock each day is not that stock's fund, whatever its name says.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Optional

import numpy as np
import pandas as pd

from nrscanner.fundkind import leverage

_SHAPES = (
    re.compile(r"\b2x\s+long\s+(.+?)\s+(?:daily|etf)\b", re.IGNORECASE),      # "... 2x Long NVDA Daily ETF"
    re.compile(r"\bdaily\s+(.+?)\s+bull\s+2x\b", re.IGNORECASE),              # "Direxion Daily TSLA Bull 2X Shares"
    re.compile(r"^\S+\s+(.+?)\s+2x\s+daily\b", re.IGNORECASE),                # "Corgi AMD 2x Daily ETF"
)
_TICKER = re.compile(r"[A-Z]{1,5}")
MIN_DAYS = 20                       # of shared history before a pairing is checked against prices
MIN_CORRELATION, MULTIPLE_RANGE = 0.85, (1.4, 2.6)


def target(name: Optional[str]) -> Optional[str]:
    """What a 2x long fund says it follows ("NVDA", "Tesla", "Gold Miners Index"), or None."""
    text = " ".join(str(name or "").split())
    if leverage(text) != 2.0:
        return None
    for shape in _SHAPES:
        match = shape.search(text)
        if match:
            return match.group(1).strip()
    return None


def _first_words(companies: dict[str, dict[str, Any]]) -> dict[str, str]:
    """{"NVIDIA": "NVDA", "TESLA": "TSLA"}: a company name's first word, when only one company has it."""
    seen: dict[str, set[str]] = {}
    for symbol, company in companies.items():
        word = re.split(r"[^A-Za-z0-9&]", str(company.get("name") or "").strip(), maxsplit=1)[0].upper()
        if len(word) >= 4:
            seen.setdefault(word, set()).add(symbol)
    return {word: next(iter(symbols)) for word, symbols in seen.items() if len(symbols) == 1}


def by_stock(etfs: Iterable[dict[str, Any]], companies: dict[str, dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """{stock: [fund, ...]} from the screener's rows ({symbol, name, price, dollar_volume}), most traded first."""
    named = _first_words(companies)
    parsed = [(etf, token) for etf in etfs if (token := target(etf.get("name")))]
    spelled = {token for _, token in parsed if _TICKER.fullmatch(token)}
    out: dict[str, list[dict[str, Any]]] = {}
    for etf, token in parsed:
        upper = token.upper()
        if _TICKER.fullmatch(token):
            stock = token
        elif upper in companies or upper in spelled:
            stock = upper
        elif upper in named:
            stock = named[upper]
        else:
            continue
        if stock not in companies and f"{stock[:-1]}-{stock[-1]}" in companies:        # BRKB is BRK-B on Yahoo
            stock = f"{stock[:-1]}-{stock[-1]}"
        if stock != etf.get("symbol"):
            out.setdefault(stock, []).append(etf)
    for funds in out.values():
        funds.sort(key=lambda f: -(f.get("dollar_volume") or 0.0))
    return out


def follows(fund_close: Optional[pd.Series], stock_close: Optional[pd.Series], days: int = 60) -> Optional[bool]:
    """Does the fund move about twice the stock each day? None when there is too little shared history."""
    if fund_close is None or stock_close is None:
        return None
    both = pd.concat([fund_close.astype(float).pct_change(), stock_close.astype(float).pct_change()], axis=1,
                     join="inner").dropna().tail(days)
    if len(both) < MIN_DAYS:
        return None
    fund, stock = both.iloc[:, 0].to_numpy(), both.iloc[:, 1].to_numpy()
    spread = float(np.var(stock))
    if spread <= 0 or float(np.var(fund)) <= 0:
        return None
    multiple = float(np.cov(fund, stock, bias=True)[0, 1] / spread)
    correlation = float(np.corrcoef(fund, stock)[0, 1])
    return correlation >= MIN_CORRELATION and MULTIPLE_RANGE[0] <= multiple <= MULTIPLE_RANGE[1]
