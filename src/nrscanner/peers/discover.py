"""Competitor discovery: the n most relevant real competitors of a company, with a reason each.

Pipeline
  1 target facts      side of the border, market cap in USD, liquidity, twin listing (interlisted Canadians)
  2 candidate pool    same-industry screen + related-industries screen in the home region; Yahoo's industry
                      leader list repairs anything the screener missed
  3 hard filters      not a common share on a major US / Canadian exchange, CDR, preferred, same company,
                      affiliate of the target, far too small, illiquid
  4 pre-score         industry relation, size proximity, leadership, "people also watch", reporting currency
  5 shortlist         fetch business descriptions for the best few
  6 final score       pre-score signals + business-description similarity
  7 selection         same / related industry before sector-only; Canadian targets get Canadian peers first,
                      US names only fill the slots Canada cannot
  8 curated override  for the most-searched names (validated live, mapped to the target's side of the border)

All network access goes through the provider (disk cached). Typical cold cost: 2-4 screens, 1 leader list,
1-2 "also watched", 8-12 profile lookups.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from nrscanner.data.provider import YahooProvider, looks_like_cdr, looks_like_preferred
from nrscanner.datatypes import CompanyData, finite
from nrscanner.models import PeerSelection
from nrscanner.peers import config as C
from nrscanner.peers import textsim

log = logging.getLogger("nrscanner.peers")

_NAME_DROP = {"the", "inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "limited", "plc", "lp",
              "llc", "sa", "nv", "ag", "se", "asa", "ab", "oyj", "spa", "and", "class", "common", "shares", "stock"}


# ------------------------------------------------------------------------------------- pure helpers
def side_of(exchange: Optional[str]) -> Optional[str]:
    """'us' / 'ca' for a major exchange, None for OTC and foreign venues."""
    if exchange in C.CA_MAJOR:
        return "ca"
    if exchange in C.US_MAJOR:
        return "us"
    return None


def strip_suffix(symbol: str) -> str:
    upper = symbol.upper()
    for suffix in C.CA_SUFFIX:
        if upper.endswith(suffix):
            return upper[: -len(suffix)]
    return upper


def name_tokens(name: Optional[str]) -> list[str]:
    tokens = re.split(r"[^a-z0-9]+", (name or "").lower().replace("&", " and "))
    return [t for t in tokens if len(t) > 1 and t not in _NAME_DROP]


def identity(name: Optional[str]) -> str:
    """Company identity key: two listings with the same key are the same company."""
    return " ".join(name_tokens(name))


def affiliated(name_a: Optional[str], name_b: Optional[str]) -> bool:
    """Same distinctive first word ('Brookfield Corporation' / 'Brookfield Asset Management')."""
    a, b = name_tokens(name_a), name_tokens(name_b)
    return bool(a and b and a[0] == b[0] and len(a[0]) >= 3 and a[0] not in C.GENERIC_NAME_TOKENS)


def related_keys(industry_key: str) -> set[str]:
    out: set[str] = set()
    for group in C.RELATED_INDUSTRIES:
        if industry_key in group:
            out |= group
    out.discard(industry_key)
    return out


def size_score(candidate_cap: float, target_cap: float) -> float:
    if candidate_cap <= 0 or target_cap <= 0:
        return 0.0
    return max(0.0, 1.0 - abs(math.log(candidate_cap / target_cap)) / math.log(C.SIZE_SPAN))


def row_from_info(symbol: str, info: dict[str, Any]) -> dict[str, Any]:
    """A Yahoo ``info`` dict in the shape of a screener row."""
    return {
        "symbol": symbol, "name": info.get("longName") or info.get("shortName"), "short_name": info.get("shortName"),
        "exchange": info.get("exchange"), "currency": info.get("currency"),
        "financial_currency": info.get("financialCurrency"), "market_cap": finite(info.get("marketCap")),
        "price": finite(info.get("regularMarketPrice")) or finite(info.get("currentPrice")),
        "avg_volume_3m": finite(info.get("averageVolume")) or finite(info.get("averageDailyVolume3Month")),
        "quote_type": info.get("quoteType"), "country": info.get("country"),
    }


def listing_reject_reason(row: dict[str, Any]) -> Optional[str]:
    """Hard filters that need only the quote row itself."""
    if row.get("quote_type") not in (None, "EQUITY"):
        return "not_equity"
    if side_of(row.get("exchange")) is None:
        return "otc_or_foreign_exchange"
    if looks_like_cdr(row.get("short_name"), row.get("name"), exchange=row.get("exchange"),
                      financial_currency=row.get("financial_currency"), country=row.get("country")):
        return "cdr"
    if looks_like_preferred(str(row.get("symbol") or ""), row.get("short_name"), row.get("market_cap")):
        return "preferred_or_derivative"
    if not finite(row.get("market_cap")) or row["market_cap"] <= 0:
        return "no_market_cap"
    if not row.get("name"):
        return "no_name"
    return None


@dataclass
class Candidate:
    ident: str
    name: str
    listings: dict[str, dict[str, Any]] = field(default_factory=dict)   # side -> row (+ _adv_usd, _mcap_usd)
    rel: float = 0.0                       # industry relation 1.0 / 0.6 / 0.3
    provisional_rel: bool = False          # rel came from a sector screen (true industry unknown yet)
    sources: set[str] = field(default_factory=set)
    mcap_usd: float = 0.0
    adv_usd: float = 0.0
    fin_ccy: Optional[str] = None
    s_size: float = 0.0
    s_leader: float = 0.0
    s_watch: float = 0.0
    s_ccy: float = 0.0
    pre: float = 0.0
    cos: Optional[float] = None
    s_desc: Optional[float] = None
    terms: list[str] = field(default_factory=list)
    score: Optional[float] = None
    profile: Optional[dict[str, Any]] = None

    @property
    def home(self) -> bool:                # has a genuine Canadian listing
        return "ca" in self.listings

    @property
    def tier_a(self) -> bool:
        return self.rel >= C.TIER_A_MIN_REL

    def symbol(self, prefer_side: str) -> str:
        row = self.listings.get(prefer_side) or next(iter(self.listings.values()))
        return str(row["symbol"])


# ---------------------------------------------------------------------------------------- algorithm
def discover_peers(company: CompanyData, provider: YahooProvider, n: int = 3
                   ) -> tuple[list[PeerSelection], Optional[str]]:
    """See ``nrscanner.peers.discover_peers``. Never raises."""
    try:
        return _discover(company, provider, n)
    except Exception as exc:  # noqa: BLE001 - a scan must survive a broken peer search
        log.exception("peer discovery failed for %s", company.symbol)
        return [], f"Competitor discovery failed ({type(exc).__name__}); the company is shown on its own."


def _discover(company: CompanyData, provider: YahooProvider, n: int) -> tuple[list[PeerSelection], Optional[str]]:
    profile = company.profile
    ikey = profile.industry_key
    t_side = "ca" if profile.market == "CA" else "us"
    if not ikey or n <= 0:
        return [], "Yahoo does not classify this company into an industry, so no competitors could be identified."

    rate, _ = provider.fx("CAD", "USD")
    cadusd = rate or C.DEFAULT_CADUSD

    def to_usd(amount: Any, currency: Optional[str]) -> float:
        value = finite(amount) or 0.0
        return value * cadusd if (currency or "").upper() == "CAD" else value

    t_name = profile.name
    t_ident = identity(t_name)
    t_mcap = to_usd(company.market_cap, profile.currency)
    if t_mcap <= 0:
        return [], "The company's market value is unknown, so competitors could not be sized against it."
    t_price = company.price or 0.0
    t_adv = to_usd((company.info_num("averageVolume") or 0.0) * t_price, profile.currency)
    canadian = t_side == "ca" or profile.country == "Canada"
    rel_keys = sorted(related_keys(ikey))
    names = provider.industry_display_names()
    ind_display = names.get(ikey, (None, profile.industry or ikey))[1]
    micro = t_mcap < C.MICRO_TARGET_USD
    floor_usd = t_mcap / 4 if micro else max(C.PEER_ABS_MIN_MCAP_USD, t_mcap / C.SIZE_RATIO_MAX)
    server_floor_usd = 10e6 if micro else C.PEER_ABS_MIN_MCAP_USD
    adv_floor = max(C.ADV_FLOOR_MIN_USD, min(C.ADV_FLOOR_MAX_USD, C.ADV_FLOOR_FRAC * t_adv))

    # ---- twin listing of an interlisted Canadian (the same share on the other side of the border)
    twin: Optional[str] = None
    if canadian and t_price:
        root = strip_suffix(profile.symbol)
        guesses = [root, re.sub(r"-[A-Z]$", "", root)] if t_side == "ca" else [root + ".TO"]
        for guess in dict.fromkeys(guesses):
            info = provider.try_info(guess)
            if not info:
                continue
            row = row_from_info(guess, info)
            if listing_reject_reason(row) or identity(row["name"]) != t_ident or not row["price"]:
                continue
            p_ca, p_us = (t_price, row["price"]) if t_side == "ca" else (row["price"], t_price)
            if p_us and abs(p_ca * cadusd / p_us - 1.0) <= C.PARITY_TOL:
                twin = guess
                break

    pool: dict[str, Candidate] = {}
    rejected: dict[str, str] = {}
    t_fin_ccy = profile.financial_currency

    def add_rows(rows: list[dict[str, Any]], rel: float, source: str, provisional: bool = False) -> None:
        for raw in rows:
            # DataFrame records carry NaN for missing cells (including missing names): make them None.
            row = {k: (None if isinstance(v, float) and math.isnan(v) else v) for k, v in raw.items()}
            symbol = row.get("symbol")
            if not symbol:
                continue
            why = listing_reject_reason(row)
            if why:
                rejected[symbol] = why
                continue
            name = row["name"]
            ident = identity(name)
            if ident == t_ident or strip_suffix(symbol) == strip_suffix(profile.symbol):
                rejected[symbol] = "same_company_as_target"
                continue
            if affiliated(name, t_name):
                rejected[symbol] = "affiliate_of_target"
                continue
            side = side_of(row["exchange"])
            mcap = to_usd(row["market_cap"], row.get("currency"))
            adv = to_usd((finite(row.get("avg_volume_3m")) or 0.0) * (finite(row.get("price")) or 0.0),
                         row.get("currency"))
            candidate = pool.get(ident)
            if candidate is None:
                candidate = pool[ident] = Candidate(ident=ident, name=name, rel=rel, provisional_rel=provisional)
            elif rel > candidate.rel:
                candidate.rel, candidate.provisional_rel = rel, provisional
            candidate.sources.add(source)
            existing = candidate.listings.get(side)
            if existing is None or adv > existing["_adv_usd"]:          # most liquid class / line on that side
                candidate.listings[side] = dict(row, _adv_usd=adv, _mcap_usd=mcap)
            candidate.fin_ccy = candidate.fin_ccy or row.get("financial_currency")

    def local_floor(region: str) -> float:
        return server_floor_usd / cadusd if region == "ca" else server_floor_usd

    def run_screen(region: str, *, industry_keys: tuple[str, ...] = (), sector_key: Optional[str] = None,
                   rel: float, source: str, provisional: bool = False) -> None:
        frame, total, error = provider.screen(region, industry_keys=industry_keys, sector_key=sector_key,
                                              size=C.SCREEN_SIZE, min_market_cap=local_floor(region))
        if error:
            log.info("peer screen %s %s failed: %s", region, industry_keys or sector_key, error)
            return
        rows = frame.to_dict("records")
        # One more page only when the target is smaller than everything on a full first page.
        if rows and len(rows) >= C.SCREEN_SIZE - 5 and (total or 0) > len(rows):
            smallest = rows[-1]
            if finite(smallest.get("market_cap")) and t_mcap < to_usd(smallest["market_cap"], smallest.get("currency")):
                more, _, _ = provider.screen(region, industry_keys=industry_keys, sector_key=sector_key,
                                             size=C.SCREEN_SIZE, min_market_cap=local_floor(region),
                                             max_market_cap=smallest["market_cap"])
                rows += more.to_dict("records")
        add_rows(rows, rel, f"{source}:{region}", provisional)

    loaded: set[str] = set()

    def load_region(region: str) -> None:
        if region in loaded:
            return
        loaded.add(region)
        run_screen(region, industry_keys=(ikey,), rel=C.IND_SAME, source="industry")
        if rel_keys:
            run_screen(region, industry_keys=tuple(rel_keys), rel=C.IND_RELATED, source="related")

    primary = "ca" if canadian else "us"
    load_region(primary)
    if canadian and t_side == "us":
        load_region("us")                                   # needed to show Canadian peers by their US line

    # ---- repair from Yahoo's own leader list (the screener and the leader list sometimes disagree)
    if primary == "us":
        try:
            leaders = list(provider.industry_top_companies(ikey).index[: C.TOP_REPAIR_N])
        except Exception:  # noqa: BLE001
            leaders = []
        known = {str(l["symbol"]) for c in pool.values() for l in c.listings.values()} | set(rejected) \
            | {profile.symbol}
        missing = [s for s in leaders if s not in known]
        if missing:
            infos = provider.infos(missing)
            add_rows([row_from_info(s, i) for s, i in infos.items() if i], C.IND_SAME, "leaders")

    # ---- "people also watch"
    watch: dict[str, float] = {}

    def load_watch(symbol: str) -> None:
        items = provider.also_watched(symbol)
        top = max((score for _, score in items), default=0.0)
        if top > 0:
            for sym, score in items:
                watch[sym] = max(watch.get(sym, 0.0), score / top)

    load_watch(profile.symbol)
    twin_watch_loaded = False

    def maybe_load_twin_watch() -> None:
        nonlocal twin_watch_loaded
        if twin and not twin_watch_loaded:
            twin_side = "ca" if any(twin.upper().endswith(s) for s in C.CA_SUFFIX) else "us"
            if twin_side in loaded:
                load_watch(twin)
                twin_watch_loaded = True

    maybe_load_twin_watch()

    def eligible() -> list[Candidate]:
        out = []
        for candidate in pool.values():
            row = candidate.listings.get(t_side) or next(iter(candidate.listings.values()))
            candidate.mcap_usd = max(l["_mcap_usd"] for l in candidate.listings.values())
            candidate.adv_usd = sum(l["_adv_usd"] for l in candidate.listings.values())
            if candidate.mcap_usd < floor_usd:
                rejected[str(row["symbol"])] = "too_small_vs_target"
            elif candidate.adv_usd < adv_floor:
                rejected[str(row["symbol"])] = "illiquid"
            else:
                out.append(candidate)
        return out

    def presignals(cands: list[Candidate]) -> None:
        by_symbol = {str(l["symbol"]): c for c in cands for l in c.listings.values()}
        groups = [[c for c in cands if c.home], [c for c in cands if not c.home]] if canadian else [cands]
        for group in groups:
            biggest = max((c.mcap_usd for c in group if c.tier_a), default=0.0)
            for c in group:
                c.s_leader = min(1.0, math.sqrt(c.mcap_usd / biggest)) if (biggest > 0 and c.tier_a) else 0.0
        for c in cands:
            c.s_size = size_score(c.mcap_usd, t_mcap)
            c.s_ccy = 0.5 if not (c.fin_ccy and t_fin_ccy) else float(c.fin_ccy == t_fin_ccy)
            c.s_watch = 0.0
        for symbol, weight in watch.items():
            c = by_symbol.get(symbol)
            if c is not None:
                c.s_watch = max(c.s_watch, weight)
        for c in cands:
            c.pre = (C.W_INDUSTRY * c.rel + C.W_SIZE * c.s_size + C.W_LEADER * c.s_leader
                     + C.W_WATCH * c.s_watch + C.W_CCY * c.s_ccy) / (1.0 - C.W_DESC)

    cands = eligible()
    thin = sum(1 for c in cands if c.tier_a) < C.MIN_TIER_A
    if thin and canadian:
        load_region("us")
        maybe_load_twin_watch()
        cands = eligible()
    if sum(1 for c in cands if c.tier_a) < C.MIN_TIER_A and profile.sector_key:   # sector-wide fallback
        before = set(pool)
        run_screen(primary, sector_key=profile.sector_key, rel=C.IND_SECTOR, source="sector", provisional=True)
        for ident in set(pool) - before:
            cap = max(l["_mcap_usd"] for l in pool[ident].listings.values())
            if not (t_mcap / C.SECTOR_FALLBACK_SIZE_BAND <= cap <= t_mcap * C.SECTOR_FALLBACK_SIZE_BAND):
                del pool[ident]
        cands = eligible()
    presignals(cands)

    def pick_short(group: list[Candidate], count: int) -> list[Candidate]:
        """Also-watched pool members first (strongest first), then best pre-score."""
        watched = sorted((c for c in group if c.s_watch > 0), key=lambda c: (-c.s_watch, -c.pre, c.symbol(t_side)))
        rest = sorted((c for c in group if c.s_watch == 0), key=lambda c: (-c.pre, -c.mcap_usd, c.symbol(t_side)))
        return (watched + rest)[:count]

    def fetch_profiles(group: list[Candidate]) -> None:
        need = [c for c in group if c.profile is None]
        infos = provider.infos([c.symbol(t_side) for c in need]) if need else {}
        for c in need:
            c.profile = infos.get(c.symbol(t_side)) or {}
            key = c.profile.get("industryKey")
            if c.provisional_rel and key:
                c.rel = (C.IND_SAME if key == ikey else C.IND_RELATED if key in rel_keys
                         else C.IND_SECTOR if c.profile.get("sectorKey") == profile.sector_key else 0.0)
                c.provisional_rel = False

    def score(group: list[Candidate]) -> None:
        docs = {"__T__": (profile.summary or "", f"{t_name} {strip_suffix(profile.symbol)}")}
        for c in group:
            docs[c.ident] = ((c.profile or {}).get("longBusinessSummary") or "",
                             f"{c.name} {strip_suffix(c.symbol(t_side))}")
        sims = textsim.similarity("__T__", docs)
        for c in group:
            c.cos, c.terms = sims[c.ident]
            if c.cos is None:                                    # no description: renormalise over the rest
                c.s_desc, c.score = None, 100.0 * c.pre
            else:
                c.s_desc = min(1.0, c.cos / C.DESC_FULL)
                c.score = 100.0 * (C.W_INDUSTRY * c.rel + C.W_DESC * c.s_desc + C.W_SIZE * c.s_size
                                   + C.W_LEADER * c.s_leader + C.W_WATCH * c.s_watch + C.W_CCY * c.s_ccy)

    def genuine(c: Candidate) -> bool:
        return (c.tier_a and c.score is not None and c.score >= C.GENUINE_MIN_SCORE
                and (c.cos is None or c.cos >= C.DESC_GENUINE_MIN))

    def order(c: Candidate) -> tuple:
        return (not c.tier_a, -(c.score or 0.0), -(c.s_desc or 0.0), -c.s_size, -c.mcap_usd, c.symbol(t_side))

    fallback_used = False
    if canadian:
        home = pick_short([c for c in cands if c.home], C.SHORTLIST_N)
        fetch_profiles(home)
        home = [c for c in home if c.rel > 0]
        presignals(cands)                                       # rel may have changed for provisional candidates
        score(home)
        genuine_home = sorted((c for c in home if genuine(c)), key=order)
        if len(genuine_home) >= n:
            ranked = genuine_home
        else:
            fallback_used = True
            load_region("us")
            maybe_load_twin_watch()
            cands = eligible()
            presignals(cands)
            away = pick_short([c for c in cands if not c.home], C.SHORTLIST_AWAY_N)
            fetch_profiles(away)
            short = [c for c in home + away if c.rel > 0]
            presignals(cands)
            score(short)
            genuine_home = sorted((c for c in short if c.home and genuine(c)), key=order)
            ranked = genuine_home + sorted((c for c in short if c not in genuine_home), key=order)
    else:
        short = pick_short(cands, C.SHORTLIST_N)
        fetch_profiles(short)
        short = [c for c in short if c.rel > 0]
        presignals(cands)
        score(short)
        ranked = sorted(short, key=order)

    def algo_selection(c: Candidate) -> PeerSelection:
        ratio = c.mcap_usd / t_mcap
        size_text = (f"{ratio:.1f}x" if ratio >= 1 else f"{ratio:.2f}x") + f" {profile.symbol}'s market value"
        own_industry = (c.profile or {}).get("industry")
        relation = {C.IND_SAME: f"Same industry ({ind_display})",
                    C.IND_RELATED: f"Adjacent industry ({own_industry or 'related'})",
                    C.IND_SECTOR: f"Same sector ({own_industry or 'other industry'})"}.get(c.rel, "Related business")
        bits = [relation, size_text]
        if c.terms:
            bits.append("shared business: " + ", ".join(c.terms))
        if c.s_watch > 0:
            bits.append("investors watch the two together")
        is_genuine = genuine(c)
        if not is_genuine:
            bits.append("closest available comparable rather than a confirmed direct competitor")
        return PeerSelection(
            symbol=c.symbol(t_side), name=c.name, reason="; ".join(bits) + ".",
            score=round(c.score, 1) if c.score is not None else None,
            signals={"source": "algorithm", "genuine": is_genuine, "industry_relation": c.rel,
                     "market_cap_usd": c.mcap_usd, "size": round(c.s_size, 2), "leadership": round(c.s_leader, 2),
                     "also_watched": round(c.s_watch, 2),
                     "description_similarity": None if c.cos is None else round(c.cos, 3),
                     "same_reporting_currency": c.s_ccy == 1.0})

    algo = [algo_selection(c) for c in ranked[: max(n, 3)]]

    # ---- curated override: validated live, shown on the target's side of the border where interlisted
    final = algo[:n]
    override = C.PEER_OVERRIDES.get(strip_suffix(profile.symbol))
    if override:
        symbols = [s for s, _ in override]
        lookups = provider.infos(symbols + ([s + ".TO" for s in symbols] if t_side == "ca" else []))
        curated: list[PeerSelection] = []
        for symbol, why in override:
            info = lookups.get(symbol)
            row = row_from_info(symbol, info) if info else None
            if row is None or listing_reject_reason(row):
                continue
            chosen, chosen_row = symbol, row
            if t_side == "ca":
                ca_info = lookups.get(symbol + ".TO")
                ca_row = row_from_info(symbol + ".TO", ca_info) if ca_info else None
                if (ca_row and not listing_reject_reason(ca_row) and identity(ca_row["name"]) == identity(row["name"])
                        and row["price"] and ca_row["price"]
                        and abs(ca_row["price"] * cadusd / row["price"] - 1.0) <= C.PARITY_TOL):
                    chosen, chosen_row = symbol + ".TO", ca_row
            curated.append(PeerSelection(
                symbol=chosen, name=str(row["name"]), reason=why[0].upper() + why[1:] + ".", score=None,
                signals={"source": "curated", "genuine": True,
                         "market_cap_usd": to_usd(chosen_row["market_cap"], chosen_row.get("currency"))}))
        taken = {identity(s.name) for s in curated}
        final = (curated + [s for s in algo if identity(s.name) not in taken])[:n]

    note: Optional[str] = None
    if len(final) < n:
        note = (f"Only {len(final)} comparable compan{'y' if len(final) == 1 else 'ies'} passed the size and "
                "liquidity filters." if final else
                "No comparable listed companies passed the size and liquidity filters.")
    elif any(s.signals.get("genuine") is False for s in final):
        weak = [s.symbol for s in final if s.signals.get("genuine") is False]
        note = (f"{', '.join(weak)} {'is' if len(weak) == 1 else 'are'} the closest available comparable"
                f"{'' if len(weak) == 1 else 's'}, not confirmed direct competitor{'' if len(weak) == 1 else 's'}.")
    elif fallback_used and any(not s.symbol.upper().endswith(tuple(C.CA_SUFFIX)) for s in final):
        note = "Canada has too few direct competitors for this company, so US-listed peers fill the remaining slots."
    return final, note
