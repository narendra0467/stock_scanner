"""Human formatting for every number the scanner shows. One implementation so "23.4%", "2.1x" and
"C$269.8B" look the same in the dashboard, the CLI and every narrative sentence.

All functions accept None / NaN and return the placeholder "—".
"""

from __future__ import annotations

from typing import Any, Optional

from nrscanner.datatypes import finite

DASH = "—"

_SYMBOLS = {"USD": "$", "CAD": "C$", "EUR": "€", "GBP": "£", "JPY": "¥", "CNY": "CN¥", "TWD": "NT$",
            "KRW": "₩", "INR": "₹", "CHF": "CHF ", "AUD": "A$", "HKD": "HK$", "MXN": "MX$", "BRL": "R$"}


def currency_symbol(currency: Optional[str]) -> str:
    """'$' for USD, 'C$' for CAD, otherwise a known symbol or the ISO code followed by a space."""
    if not currency:
        return "$"
    code = currency.upper()
    return _SYMBOLS.get(code, f"{code} ")


def number(value: Any, decimals: int = 2) -> str:
    v = finite(value)
    return DASH if v is None else f"{v:,.{decimals}f}"


def pct(value: Any, decimals: int = 1, signed: bool = False) -> str:
    """Fraction -> percent string: 0.234 -> '23.4%'. ``signed`` adds '+' to positive values."""
    v = finite(value)
    if v is None:
        return DASH
    scaled = v * 100.0
    if abs(scaled) >= 1000:
        decimals = 0
    text = f"{scaled:+,.{decimals}f}%" if signed else f"{scaled:,.{decimals}f}%"
    return "0.0%" if text in ("-0.0%", "+0.0%") and not signed else text


def multiple(value: Any, decimals: int = 1) -> str:
    """Valuation / leverage multiple: 23.456 -> '23.5x'."""
    v = finite(value)
    if v is None:
        return DASH
    if abs(v) >= 1000:
        return f"{v:,.0f}x"
    body = f"{v:,.{decimals}f}"
    if float(body.replace(",", "")) == 0:
        body = body.lstrip("-")                       # never "-0.0x"
    return f"{body}x"


def lower_first(label: str) -> str:
    """'Return on equity' -> 'return on equity', but 'FCF / dividends' and 'EPS growth' stay as they are."""
    if not label:
        return label
    first = label.split(" ", 1)[0]
    return label if (len(first) > 1 and first.upper() == first) else label[0].lower() + label[1:]


def compact(value: Any, decimals: int = 1) -> str:
    """1234567890 -> '1.2B'. Handles negatives; no currency symbol."""
    v = finite(value)
    if v is None:
        return DASH
    sign = "-" if v < 0 else ""
    magnitude = abs(v)
    for threshold, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if magnitude >= threshold:
            return f"{sign}{magnitude / threshold:,.{decimals}f}{suffix}"
    return f"{sign}{magnitude:,.0f}" if magnitude >= 100 or magnitude == int(magnitude) else f"{sign}{magnitude:,.2f}"


def money(value: Any, currency: Optional[str] = "USD", decimals: int = 1) -> str:
    """Aggregate money, compact: 875.9e9 USD -> '$875.9B', -1.2e9 CAD -> '-C$1.2B'."""
    v = finite(value)
    if v is None:
        return DASH
    body = compact(abs(v), decimals)
    return f"{'-' if v < 0 else ''}{currency_symbol(currency)}{body}"


def price(value: Any, currency: Optional[str] = "USD") -> str:
    """A share price / price level: '$534.06', 'C$0.335' (sub-dollar prices keep extra precision)."""
    v = finite(value)
    if v is None:
        return DASH
    magnitude = abs(v)
    decimals = 2 if magnitude >= 1 else (3 if magnitude >= 0.1 else 4)
    return f"{'-' if v < 0 else ''}{currency_symbol(currency)}{magnitude:,.{decimals}f}"


def per_share(value: Any, currency: Optional[str] = "USD") -> str:
    return price(value, currency)


def count(value: Any) -> str:
    v = finite(value)
    return DASH if v is None else f"{v:,.0f}"


def days(value: Any) -> str:
    v = finite(value)
    if v is None:
        return DASH
    rounded = int(round(v))
    return f"{rounded} day" if rounded == 1 else f"{rounded:,} days"


def score(value: Any) -> str:
    v = finite(value)
    return DASH if v is None else f"{v:.0f}"


def ratio(value: Any, decimals: int = 2) -> str:
    return number(value, decimals)


def by_unit(value: Any, unit: str, currency: Optional[str] = None) -> str:
    """Format ``value`` according to a ``Metric.unit``:
    pct | x | ratio | money | per_share | count | days | score | text."""
    if unit == "text":
        return DASH if value is None else str(value)
    if unit == "pct":
        return pct(value)
    if unit == "x":
        return multiple(value)
    if unit == "money":
        return money(value, currency)
    if unit == "per_share":
        return per_share(value, currency)
    if unit == "count":
        return count(value)
    if unit == "days":
        return days(value)
    if unit == "score":
        return score(value)
    return ratio(value)
