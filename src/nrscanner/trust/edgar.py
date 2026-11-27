"""Official company filings from SEC EDGAR: an independent source to check Yahoo's figures against.

Every company that files with the US Securities and Exchange Commission (all US-listed companies, and
Canadian companies whose shares also trade in the US) publishes its financial statements in a
machine-readable form. ``data.sec.gov`` serves them free, as the company filed them. The scanner never
scores from these figures; it uses them to confirm that the numbers it did score from are the real ones.

    client = EdgarClient(cache, lookup_cik=..., fetch_json=...)
    official = client.load(company)            # OfficialFacts, never raises

Nothing identifying the user is sent: requests carry a generic client name only.
"""

from __future__ import annotations

import gzip
import json
import logging
import re
import urllib.request
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Optional

from nrscanner import __version__
from nrscanner.data.cache import DiskCache
from nrscanner.datatypes import CompanyData

log = logging.getLogger("nrscanner.trust.edgar")

USER_AGENT = f"nrscanner/{__version__} (stock research tool)"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
FILINGS_URL = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik:010d}&type=10-K&dateb=&owner=include&count=10"
TTL_FACTS = 12 * 3600.0
TTL_CIK = 30 * 86400.0
HISTORY_YEARS = 6                       # how far back the live cross-check keeps figures
CANADIAN_SUFFIXES = (".TO", ".V", ".NE", ".CN")
ANNUAL_FORMS = ("10-K", "10-K/A", "40-F", "40-F/A", "20-F", "20-F/A")
# Canadian listings whose US ticker is not the same letters (the name check below guards every lookup anyway).
US_TICKER_ALIASES = {"T.TO": "TU"}

# canonical item -> XBRL tags that can carry it (US GAAP first, then IFRS). A Yahoo figure is confirmed
# when it equals ANY of these tags for the same period: companies choose different tags for one idea.
CONCEPTS: dict[str, list[str]] = {
    "revenue": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet",
                "RevenuesNetOfInterestExpense", "Revenue", "RevenueFromContractsWithCustomers"],
    "net_income": ["NetIncomeLoss", "NetIncomeLossAvailableToCommonStockholdersBasic", "ProfitLoss",
                   "ProfitLossAttributableToOwnersOfParent"],
    "operating_income": ["OperatingIncomeLoss", "ProfitLossFromOperatingActivities"],
    "total_assets": ["Assets"],
    "total_liabilities": ["Liabilities"],
    "equity": ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
               "EquityAttributableToOwnersOfParent", "Equity"],
    "ocf": ["NetCashProvidedByUsedInOperatingActivities",
            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
            "CashFlowsFromUsedInOperatingActivities"],
    "eps_diluted": ["EarningsPerShareDiluted", "DilutedEarningsLossPerShare", "EarningsPerShareBasicAndDiluted"],
}
SHARES_TAG = "EntityCommonStockSharesOutstanding"

_GENERIC_NAME_WORDS = frozenset(
    "inc incorporated corp corporation co company companies ltd limited plc the of and group holdings holding "
    "sa nv ag se lp llc trust class a b common stock shares".split())


@dataclass
class OfficialValue:
    tag: str
    unit: str                            # "USD", "CAD", "USD/shares", "shares"
    value: float
    end: date
    start: Optional[date] = None         # None for a point-in-time (balance sheet) figure
    form: str = ""
    filed: Optional[date] = None

    @property
    def days(self) -> Optional[int]:
        return (self.end - self.start).days if self.start else None


@dataclass
class OfficialFacts:
    """What the regulator's database holds for one company (or why it holds nothing)."""

    available: bool = False
    reason: Optional[str] = None         # plain words, when not available
    cik: Optional[int] = None
    entity: Optional[str] = None
    looked_up_as: Optional[str] = None   # the ticker the filer was found under
    items: dict[str, list[OfficialValue]] = field(default_factory=dict)
    shares: list[OfficialValue] = field(default_factory=list)

    @property
    def url(self) -> Optional[str]:
        return FILINGS_URL.format(cik=self.cik) if self.cik else None

    def latest_balance_date(self) -> Optional[date]:
        ends = [v.end for v in self.items.get("total_assets", [])]
        return max(ends) if ends else None

    def annual(self, item: str, period_end: date, tolerance_days: int = 6) -> list[OfficialValue]:
        """Values of ``item`` for the fiscal year ending on ``period_end`` (flows: a ~12-month span)."""
        out = []
        for value in self.items.get(item, []):
            if abs((value.end - period_end).days) > tolerance_days:
                continue
            if value.start is not None and not 340 <= (value.days or 0) <= 385:
                continue
            out.append(value)
        return out

    def quarter(self, item: str, period_end: date, tolerance_days: int = 6) -> list[OfficialValue]:
        """Values of ``item`` for the three months ending on ``period_end`` (or at that date for balances)."""
        out = []
        for value in self.items.get(item, []):
            if abs((value.end - period_end).days) > tolerance_days:
                continue
            if value.start is not None and not 80 <= (value.days or 0) <= 100:
                continue
            out.append(value)
        return out


# ------------------------------------------------------------------------------------------ parsing
def _date(text: Any) -> Optional[date]:
    try:
        return date.fromisoformat(str(text)[:10])
    except (TypeError, ValueError):
        return None


def parse_company_facts(payload: dict[str, Any], *, concepts: Optional[dict[str, list[str]]] = None,
                        since: Optional[date] = None) -> tuple[dict[str, list[OfficialValue]], list[OfficialValue]]:
    """EDGAR ``companyfacts`` JSON -> ({item: values}, cover-page share counts). ``since`` drops older periods."""
    concepts = concepts or CONCEPTS
    facts = payload.get("facts") or {}
    items: dict[str, list[OfficialValue]] = {}
    for item, tags in concepts.items():
        found: list[OfficialValue] = []
        for taxonomy in ("us-gaap", "ifrs-full"):
            section = facts.get(taxonomy) or {}
            for tag in tags:
                node = section.get(tag)
                if not node:
                    continue
                for unit, rows in (node.get("units") or {}).items():
                    for row in rows:
                        end, value = _date(row.get("end")), row.get("val")
                        if end is None or not isinstance(value, (int, float)) or (since and end < since):
                            continue
                        found.append(OfficialValue(tag=tag, unit=str(unit), value=float(value), end=end,
                                                   start=_date(row.get("start")), form=str(row.get("form") or ""),
                                                   filed=_date(row.get("filed"))))
        if found:
            items[item] = found
    shares: list[OfficialValue] = []
    node = (facts.get("dei") or {}).get(SHARES_TAG) or {}
    for unit, rows in (node.get("units") or {}).items():
        for row in rows:
            end, value = _date(row.get("end")), row.get("val")
            if end is not None and isinstance(value, (int, float)) and value > 0 and (not since or end >= since):
                shares.append(OfficialValue(tag=SHARES_TAG, unit=str(unit), value=float(value), end=end,
                                            form=str(row.get("form") or ""), filed=_date(row.get("filed"))))
    return items, shares


def name_tokens(name: Optional[str]) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (name or "").lower().replace("&", " and "))
    return {w for w in words if w not in _GENERIC_NAME_WORDS and len(w) > 1}


def same_company(yahoo_name: Optional[str], filer_name: Optional[str]) -> bool:
    """True when the two names plausibly describe one company (guards against ticker collisions such as
    T.TO, which is Telus in Toronto while T in New York is AT&T)."""
    a, b = name_tokens(yahoo_name), name_tokens(filer_name)
    if not a or not b:
        return False
    shared = a & b
    return len(shared) / min(len(a), len(b)) >= 0.5


def lookup_candidates(symbol: str) -> list[str]:
    """Tickers under which the company may be registered with the SEC, most likely first."""
    symbol = symbol.upper()
    if symbol in US_TICKER_ALIASES:
        return [US_TICKER_ALIASES[symbol]]
    base = symbol
    for suffix in CANADIAN_SUFFIXES:
        if symbol.endswith(suffix):
            base = symbol[: -len(suffix)]
            break
    out = [symbol] if base == symbol else [base]
    match = re.match(r"^([A-Z]+)-([A-Z])$", base)          # share classes: BRK-B, TECK-B
    if match:
        root, letter = match.groups()
        out.extend(f"{root}-{other}" for other in "AB" if other != letter)
        out.append(root)
    return list(dict.fromkeys(out))


# ------------------------------------------------------------------------------------------- client
def fetch_company_facts(cik: int, timeout: float = 20.0) -> dict[str, Any]:
    request = urllib.request.Request(FACTS_URL.format(cik=cik),
                                     headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read()
        if response.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
    return json.loads(raw)


def yahoo_cik_lookup(provider: Any) -> Callable[[str], Optional[int]]:
    """CIK finder that reads the SEC filing links Yahoo lists for a ticker (no SEC request needed)."""
    def lookup(symbol: str) -> Optional[int]:
        try:
            filings = provider.ticker(symbol).get_sec_filings()
        except Exception:  # noqa: BLE001 - Yahoo answers 404 for tickers without SEC filings
            return None
        if not isinstance(filings, list):
            return None
        for filing in filings:
            match = re.search(r"_(\d{1,10})$", str((filing or {}).get("edgarUrl") or ""))
            if match:
                return int(match.group(1))
        return None
    return lookup


class EdgarClient:
    """Cached access to a company's official figures. ``load`` never raises."""

    def __init__(self, cache: Optional[DiskCache], lookup_cik: Callable[[str], Optional[int]],
                 fetch_json: Callable[[int], dict[str, Any]] = fetch_company_facts, *, refresh: bool = False):
        self.cache = cache
        self.lookup_cik = lookup_cik
        self.fetch_json = fetch_json
        self.refresh = refresh

    @classmethod
    def for_provider(cls, provider: Any) -> "EdgarClient":
        return cls(getattr(provider, "cache", None), yahoo_cik_lookup(provider),
                   refresh=bool(getattr(provider, "refresh", False)))

    def _cached(self, key: str, ttl: float, loader: Callable[[], Any]) -> Any:
        if self.cache is None:
            return loader()
        return self.cache.cached(key, ttl, loader, refresh=self.refresh)

    def _facts(self, cik: int, since: Optional[date]) -> tuple[str, dict, list]:
        def load() -> tuple[str, dict, list]:
            payload = self.fetch_json(cik)
            items, shares = parse_company_facts(payload, since=since)
            return str(payload.get("entityName") or ""), items, shares
        return self._cached(f"edgar:facts:{cik}:{since.year if since else 'all'}", TTL_FACTS, load)

    def load(self, company: CompanyData) -> OfficialFacts:
        profile = company.profile
        if profile.market not in ("US", "CA"):
            return OfficialFacts(reason="only US and Canadian listings can be checked")
        today = company.as_of.date()
        since = date(today.year - HISTORY_YEARS, 1, 1)
        mismatched: Optional[str] = None
        try:
            for candidate in lookup_candidates(profile.symbol):
                cik = self._cached(f"edgar:cik:{candidate}", TTL_CIK, lambda c=candidate: self.lookup_cik(c))
                if not cik:
                    continue
                entity, items, shares = self._facts(int(cik), since)
                if not same_company(profile.name, entity):
                    mismatched = entity
                    continue
                if not items:
                    return OfficialFacts(cik=int(cik), entity=entity, looked_up_as=candidate,
                                         reason="the SEC holds filings for this company but no machine-readable figures")
                return OfficialFacts(available=True, cik=int(cik), entity=entity, looked_up_as=candidate,
                                     items=items, shares=shares)
        except Exception as exc:  # noqa: BLE001 - a cross-check that cannot run must not cost the scan
            log.warning("EDGAR lookup failed for %s: %s", profile.symbol, exc)
            return OfficialFacts(reason=f"the SEC's database could not be reached ({type(exc).__name__})")
        if mismatched:
            return OfficialFacts(reason=f"the SEC filer under this ticker is a different company ({mismatched})")
        if profile.market == "CA":
            return OfficialFacts(reason="this company does not file with the US regulator, and Canadian filings "
                                        "are not published in a form a program can check")
        return OfficialFacts(reason="no SEC filings were found for this ticker")
