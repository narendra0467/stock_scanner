"""Recognising funds from their names: ETFs that Yahoo mislabels as company shares, and leveraged or
inverse trading funds (SOXL, TQQQ, SQQQ, BetaPro HSU/HSD, SOXL.NE ...).

Yahoo files some Canadian funds — Cboe Canada's BetaPro "Alternative ETFs" among them — as ordinary
shares (quoteType EQUITY). Run through the company check they fail for the wrong reason ("the numbers do
not check out") and the leveraged-fund warning never shows. ``is_fund_name`` catches them by name.

    is_fund_name("BetaPro 3x Semiconductor Daily Leveraged Bull Alternative ETF")    -> True
    is_leveraged("Direxion Daily Semiconductor Bull 3X Shares")                     -> True
    leverage("ProShares UltraPro Short QQQ")                                          -> -3.0
    is_leveraged("JPMorgan Ultra-Short Income ETF")                                  -> False (a cash-like bond fund)
"""

from __future__ import annotations

import re
from typing import Optional

_FUND_NAME = re.compile(r"\b(ETFs?|ETNs?|exchange[- ]traded (funds?|notes?)|betapro)\b", re.I)

# "3x", "3X", "-2x", "1.5x" as a multiple (not inside a word or a number)
_MULTIPLE = re.compile(r"(?<![\w.])(-|−)?\s?(\d(?:\.\d{1,2})?)\s?x\b", re.I)
_ULTRAPRO = re.compile(r"\bultrapro\b", re.I)
_ULTRASHORT = re.compile(r"\bultrashort\b", re.I)
# ProShares' plain "Ultra" (2x) — but not "Ultra-Short Income" / "Ultra Short-Term Bond", which are cash-like
_ULTRA = re.compile(r"\bultra\b(?![- ]?short)", re.I)
_WORDS = re.compile(r"\b(leveraged|inverse|bull|bear|daily|betapro)\b", re.I)
_SHORT = re.compile(r"\b(bear|inverse|short)\b(?![- ]?(term|duration|maturity|income|bond|treasur))", re.I)
_TRADING_CATEGORY = re.compile(r"leveraged|inverse|trading", re.I)


def _text(value: Optional[str]) -> str:
    return value if isinstance(value, str) else ""


def is_fund_name(name: Optional[str]) -> bool:
    """True when the name says it is an exchange-traded fund or note."""
    return bool(_FUND_NAME.search(_text(name)))


def is_leveraged(name: Optional[str], category: Optional[str] = None, beta: Optional[float] = None) -> bool:
    """True for a fund that multiplies or reverses each day's move."""
    text = _text(name)
    if _TRADING_CATEGORY.search(_text(category)):
        return True
    if _MULTIPLE.search(text) or _ULTRAPRO.search(text) or _ULTRASHORT.search(text) or _ULTRA.search(text):
        return True
    if _WORDS.search(text):
        return True
    return beta is not None and beta >= 1.8


def leverage(name: Optional[str], category: Optional[str] = None) -> Optional[float]:
    """The daily multiple: 3.0 for a 3x bull fund, -2.0 for a 2x bear fund, -1.0 for a plain inverse fund.
    None when the name does not say."""
    text = _text(name)
    match = _MULTIPLE.search(text)
    factor = float(match.group(2)) if match else None
    if factor is not None and not 0.5 <= factor <= 5.0:
        factor = None
    if factor is None:
        factor = 3.0 if _ULTRAPRO.search(text) else 2.0 if (_ULTRASHORT.search(text) or _ULTRA.search(text)) else None
    short = bool(match and match.group(1)) or bool(_SHORT.search(text)) or bool(_ULTRASHORT.search(text)) \
        or "inverse" in _text(category).lower()
    if factor is None:
        return -1.0 if short else None
    return -factor if short else factor


def leverage_label(factor: Optional[float]) -> str:
    """'3x daily' / '−2x daily (rises when the market falls)' / 'Leveraged'."""
    if factor is None:
        return "Leveraged or inverse"
    size = f"{abs(factor):g}x"
    return f"{size} daily" if factor > 0 else f"−{size} daily, bets on a fall"


def kind_label(factor: Optional[float]) -> str:
    """Short label for lists: '3x leveraged ETF' / '−2x inverse ETF' / 'Inverse ETF' / 'Leveraged ETF'."""
    if factor is None:
        return "Leveraged ETF"
    if factor < 0:
        return "Inverse ETF" if abs(factor) == 1 else f"−{abs(factor):g}x inverse ETF"
    return f"{factor:g}x leveraged ETF"
