"""Turn what the user typed into one exact Yahoo symbol of a US- or Canadian-listed common share.

Accepted input
    AMD, amd                      plain ticker (US listing wins when the symbol exists on both sides)
    SHOP.TO, HIVE.V, XYZ.CN       Yahoo suffix for a Canadian venue
    TSX:SHOP, TSXV:XYZ, NYSE:AMD  exchange prefix
    SHOP:CA, AMD US               country suffix
    BRK.B, BRK/B, BRK B, RCI.B    share classes in any spelling (-> BRK-B, RCI-B.TO)
    shopify, royal bank           company name (Yahoo search)

Deterministic rule for a bare symbol: a common share on a major US exchange wins; otherwise TSX, TSX
Venture, CSE, Cboe Canada in that order; otherwise a US over-the-counter line; otherwise a name search.
Other listings found along the way are returned as ``Resolution.alternatives`` so the UI can offer them.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

from nrscanner.fundkind import is_leveraged, kind_label, leverage
from nrscanner.data.provider import (REFUSED_MESSAGE, YahooProvider, company_data_refused, looks_like_cdr,
                                     looks_like_preferred)
from nrscanner.errors import ScanFailure
from nrscanner.models import Resolution, SymbolSuggestion
from nrscanner.peers import config as C
from nrscanner.peers.discover import identity, strip_suffix

log = logging.getLogger("nrscanner.peers")

_ROOT_RE = re.compile(r"^[A-Z0-9]{1,6}(-[A-Z]{1,3})?$")
_EXCHANGE_LABEL = {"NMS": "Nasdaq", "NGM": "Nasdaq", "NCM": "Nasdaq", "NYQ": "NYSE", "ASE": "NYSE American",
                   "PCX": "NYSE Arca", "BTS": "Cboe BZX", "TOR": "TSX", "VAN": "TSX Venture", "CNQ": "CSE",
                   "NEO": "Cboe Canada", "PNK": "OTC", "OQB": "OTC", "OQX": "OTC", "OEM": "OTC"}
_KIND_LABEL = {"ETF": "an ETF", "MUTUALFUND": "a mutual fund", "CRYPTOCURRENCY": "a cryptocurrency",
               "CURRENCY": "a currency pair", "FUTURE": "a futures contract", "INDEX": "an index",
               "OPTION": "an option contract"}


def market_of(exchange: Optional[str]) -> Optional[str]:
    if exchange in C.US_MAJOR or exchange in C.US_OTC:
        return "US"
    if exchange in C.CA_MAJOR:
        return "CA"
    return None


def exchange_label(exchange: Optional[str]) -> str:
    return _EXCHANGE_LABEL.get(exchange or "", exchange or "unknown exchange")


# -------------------------------------------------------------------------------------- normalising
def normalise_root(text: str) -> str:
    """'brk.b' / 'BRK/B' / 'BRK B' -> 'BRK-B'."""
    root = re.sub(r"[.\s/_]+", "-", text.strip().upper())
    return re.sub(r"-{2,}", "-", root).strip("-")


def parse_query(query: str) -> tuple[Optional[str], Optional[str]]:
    """-> (root, suffix). ``suffix`` is a Yahoo suffix ('.TO', '' for an explicit US listing) or None when
    the user did not say where it trades. ``root`` is None when the text does not look like a ticker."""
    text = query.strip().upper()
    suffix: Optional[str] = None
    if ":" in text:
        left, right = (part.strip() for part in text.split(":", 1))
        if left in C.EXCHANGE_PREFIX:
            suffix, text = C.EXCHANGE_PREFIX[left], right
        elif right in C.COUNTRY_SUFFIX:
            suffix, text = C.COUNTRY_SUFFIX[right], left
        else:
            return None, None
    else:
        parts = text.split()
        if len(parts) == 2 and len(parts[1]) == 2 and parts[1] in C.COUNTRY_SUFFIX:
            suffix, text = C.COUNTRY_SUFFIX[parts[1]], parts[0]
    if suffix is None:
        for known in C.CA_SUFFIX:
            if text.endswith(known) and len(text) > len(known):
                suffix, text = known, text[: -len(known)]
                break
    root = normalise_root(text)
    if not _ROOT_RE.match(root):
        return None, None
    return root, suffix


# -------------------------------------------------------------------------------------- classifying
def classify(symbol: str, info: Optional[dict[str, Any]]) -> str:
    """'major' (common share on a major US / Canadian exchange) | 'otc' | 'cdr' | 'preferred' |
    'not_equity' | 'foreign' | 'missing'."""
    if not info:
        return "missing"
    if str(info.get("quoteType") or "").upper() != "EQUITY":
        return "not_equity"
    exchange = info.get("exchange")
    if looks_like_cdr(info.get("shortName"), info.get("longName"), exchange=exchange,
                      financial_currency=info.get("financialCurrency"), country=info.get("country")):
        return "cdr"
    if looks_like_preferred(symbol, info.get("shortName"), info.get("marketCap")):
        return "preferred"
    if exchange in C.US_MAJOR or exchange in C.CA_MAJOR:
        return "major"
    if exchange in C.US_OTC:
        return "otc"
    return "foreign"


def _name(info: dict[str, Any]) -> str:
    return str(info.get("longName") or info.get("shortName") or "")


def _suggestion(symbol: str, info: dict[str, Any], note: Optional[str] = None) -> SymbolSuggestion:
    exchange = info.get("exchange")
    return SymbolSuggestion(symbol=symbol, name=_name(info) or None, exchange=exchange_label(exchange),
                            market=market_of(exchange), note=note)


def _search_equities(text: str, provider: YahooProvider, limit: int = 8) -> list[SymbolSuggestion]:
    """Yahoo search hits that are common shares on a major US / Canadian exchange."""
    out: list[SymbolSuggestion] = []
    try:
        rows = provider.search(text, 10)
    except Exception:  # noqa: BLE001
        log.debug("search failed for %r", text, exc_info=True)
        return out
    for row in rows:
        symbol, exchange = str(row.get("symbol") or ""), row.get("exchange")
        if row.get("quote_type") != "EQUITY" or not (exchange in C.US_MAJOR or exchange in C.CA_MAJOR):
            continue
        if looks_like_cdr(row.get("short_name"), row.get("name"), exchange=exchange) \
                or looks_like_preferred(symbol, row.get("short_name"), 1.0):
            continue
        out.append(SymbolSuggestion(symbol=symbol, name=row.get("name"), exchange=exchange_label(exchange),
                                    market=market_of(exchange)))
        if len(out) >= limit:
            break
    return out


def suggest(query: str, provider: YahooProvider) -> list[SymbolSuggestion]:
    """Autocomplete for the search box. Never raises."""
    text = (query or "").strip()
    if not text:
        return []
    try:
        companies = _search_equities(text, provider, limit=8)
        funds = []
        for row in provider.search(text, 10):        # cached: the same call _search_equities made
            exchange = row.get("exchange")
            if row.get("quote_type") == "ETF" and (exchange in C.US_MAJOR or exchange in C.CA_MAJOR):
                kind = kind_label(leverage(row.get("name"))) if is_leveraged(row.get("name")) else "ETF"
                funds.append(SymbolSuggestion(symbol=str(row.get("symbol")), name=row.get("name"),
                                              exchange=f"{kind} · {exchange_label(exchange)}", market=market_of(exchange),
                                              note=kind))
        # Keep the best-ranked kind first: a ticker that is an ETF (VFV) should not be buried under companies.
        rows = provider.search(text, 10)
        etf_first = bool(rows) and rows[0].get("quote_type") == "ETF"
        merged = (funds + companies) if etf_first else (companies + funds)
        return merged[:8]
    except Exception:  # noqa: BLE001
        log.debug("suggest failed for %r", text, exc_info=True)
        return []


# ---------------------------------------------------------------------------------------- resolving
def _refuse(kind: str, symbol: str, info: dict[str, Any], query: str, provider: YahooProvider) -> ScanFailure:
    name = _name(info) or symbol
    if kind == "not_equity":
        quote_type = str(info.get("quoteType") or "").upper()
        label = _KIND_LABEL.get(quote_type, "not a company share")
        return ScanFailure("not_equity", f"{symbol} ({name}) is {label}. The scanner analyses operating "
                           "companies — search a company's ticker or name instead.", query,
                           fund_symbol=symbol if quote_type == "ETF" else None)
    if kind == "cdr":
        underlying = [s for s in _search_equities(name, provider, 6) if s.market == "US"
                      and identity(s.name) == identity(name)][:1]
        hint = f" Search {underlying[0].symbol} instead." if underlying else ""
        return ScanFailure("not_equity", f"{symbol} is a Canadian Depositary Receipt of {name}, not the "
                           f"company's own listing.{hint}", query, underlying)
    if kind == "preferred":
        common = re.sub(r"-(P[A-Z]{1,3}|PF[A-Z]|WT[A-Z]?|RT|DB[A-Z]?|NT[A-Z]?|IR)(?=\.|$)", "", symbol)
        info_common = provider.try_info(common) if common != symbol else None
        options = [_suggestion(common, info_common)] if classify(common, info_common) == "major" else []
        return ScanFailure("not_equity", f"{symbol} is a preferred share, warrant or note of {name}, not its "
                           "common stock.", query, options)
    # foreign
    options = _search_equities(name, provider, 4)
    return ScanFailure("unsupported_market", f"{symbol} ({name}) trades on "
                       f"{info.get('fullExchangeName') or info.get('exchange') or 'a foreign exchange'}. "
                       "Only US and Canadian listings are supported.", query, options)


def resolve_query(query: str, provider: YahooProvider) -> Resolution:
    """See ``nrscanner.peers.resolve_query``."""
    text = (query or "").strip()
    if not text:
        raise ScanFailure("not_found", "Type a ticker symbol or a company name.", query or "")

    root, suffix = parse_query(text)
    refusal: Optional[ScanFailure] = None

    if root is not None:
        if suffix is not None:
            candidates = [root + suffix]
            other_side = [root + s for s in C.CA_SUFFIX_ORDER] if suffix == "" else [root]
        else:
            candidates = [root] + [root + s for s in C.CA_SUFFIX_ORDER]
            other_side = []
        infos = provider.infos(candidates + other_side)
        kinds = {symbol: classify(symbol, infos.get(symbol)) for symbol in candidates + other_side}

        chosen = next((s for s in candidates if kinds[s] == "major"), None) \
            or next((s for s in candidates if kinds[s] == "otc"), None)
        if chosen:
            info = infos[chosen] or {}
            notes: list[str] = []
            typed = text.upper()
            if typed != chosen:
                notes.append(f"Interpreted “{text}” as {chosen} ({exchange_label(info.get('exchange'))}).")
            if kinds[chosen] == "otc":
                notes.append(f"{chosen} trades over-the-counter in the US; no major-exchange listing was found.")
            alternatives: list[SymbolSuggestion] = []
            # One Canadian line is enough: Cboe Canada / CSE lines of a TSX stock are the same share.
            canadian_shown = chosen.endswith(tuple(C.CA_SUFFIX))
            for other in candidates + other_side:
                if other == chosen or kinds[other] != "major":
                    continue
                if other.endswith(tuple(C.CA_SUFFIX)):
                    if canadian_shown:
                        continue
                    canadian_shown = True
                other_info = infos[other] or {}
                same = identity(_name(other_info)) == identity(_name(info))
                ccy = other_info.get("currency") or ""
                alternatives.append(_suggestion(
                    other, other_info,
                    f"Same company on {exchange_label(other_info.get('exchange'))} (trades in {ccy})" if same
                    else f"A different company: {_name(other_info)}"))
            same_company = [a for a in alternatives if a.note and a.note.startswith("Same company")]
            if same_company:
                notes.append(f"Also listed as {', '.join(a.symbol for a in same_company)}.")
            return Resolution(query=text, symbol=chosen, note=" ".join(notes) or None, alternatives=alternatives[:4])

        # A symbol exists but is not an analysable common share: remember why, then try a name search.
        for symbol in candidates:
            if kinds[symbol] in ("not_equity", "cdr", "preferred", "foreign"):
                refusal = _refuse(kinds[symbol], symbol, infos[symbol] or {}, text, provider)
                break
        if refusal is not None and suffix is not None:
            raise refusal                                   # the user named the exact listing: do not guess

    # ---- company-name search
    hits = _search_equities(text, provider, 6)
    if refusal is not None and (not hits or len(text) <= 5):
        raise refusal                                       # e.g. "SPY": say it is an ETF, do not guess a company
    if hits:
        best = hits[0]
        info = provider.try_info(best.symbol)
        if classify(best.symbol, info) in ("major", "otc"):
            return Resolution(query=text, symbol=best.symbol,
                              note=f"Matched “{text}” to {best.symbol} — {best.name or best.symbol} "
                                   f"({best.exchange}).",
                              alternatives=hits[1:5])
    if refusal is not None:
        raise refusal

    # ---- nothing usable: explain as precisely as possible
    try:
        raw_hits = provider.search(text, 10)
    except Exception as exc:  # noqa: BLE001
        raise ScanFailure("data_unavailable", f"Could not reach Yahoo Finance to look up “{text}” "
                          f"({type(exc).__name__}).", text) from exc
    if company_data_refused(provider):                      # nothing was wrong with what was typed
        raise ScanFailure("data_unavailable", f"“{text}” could not be scanned. {REFUSED_MESSAGE}", text, hits)
    foreign = [r for r in raw_hits if r.get("quote_type") == "EQUITY"]
    if foreign:
        first = foreign[0]
        raise ScanFailure("unsupported_market", f"“{text}” matches {first.get('name') or first.get('symbol')} "
                          f"({first.get('symbol')}), which is not listed on a major US or Canadian exchange.",
                          text, hits)
    if raw_hits:
        first = raw_hits[0]
        label = _KIND_LABEL.get(str(first.get("quote_type") or "").upper(), "not a company share")
        raise ScanFailure("not_equity", f"“{text}” matches {first.get('name') or first.get('symbol')} "
                          f"({first.get('symbol')}), which is {label}.", text, hits,
                          fund_symbol=first.get("symbol") if str(first.get("quote_type") or "").upper() == "ETF" else None)
    raise ScanFailure("not_found", f"No US or Canadian listed company matches “{text}”. Check the spelling, "
                      "or add the exchange (for example SHOP.TO or TSX:SHOP).", text, hits)


def other_listing_root(symbol: str) -> str:
    """Root of a symbol without its Canadian suffix (exported for callers that pair listings)."""
    return strip_suffix(symbol)
