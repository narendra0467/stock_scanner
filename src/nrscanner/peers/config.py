"""Every tunable constant of ticker resolution and competitor discovery."""

from __future__ import annotations

US_MAJOR = ("NMS", "NYQ", "NGM", "NCM", "ASE", "BTS", "PCX")   # Nasdaq GS/GM/CM, NYSE, NYSE American, Cboe BZX, Arca
US_OTC = ("PNK", "OQB", "OQX", "OEM", "OTC")
CA_MAJOR = ("TOR", "VAN", "CNQ", "NEO")                        # TSX, TSX Venture, CSE, Cboe Canada
CA_SUFFIX = {".TO": "TOR", ".V": "VAN", ".CN": "CNQ", ".NE": "NEO"}
CA_SUFFIX_ORDER = (".TO", ".V", ".CN", ".NE")                  # order in which a bare symbol is tried in Canada

# What users type in front of a ticker ("TSX:SHOP") -> Yahoo suffix ("" = US listing).
EXCHANGE_PREFIX = {
    "TSX": ".TO", "TSE": ".TO", "TOR": ".TO", "XTSE": ".TO",
    "TSXV": ".V", "CVE": ".V", "TSX-V": ".V", "VAN": ".V", "XTSX": ".V",
    "CSE": ".CN", "CNSX": ".CN", "CNQ": ".CN",
    "NEO": ".NE", "CBOE-CA": ".NE", "NEOE": ".NE",
    "NYSE": "", "NASDAQ": "", "NAS": "", "NMS": "", "AMEX": "", "NYSEAMERICAN": "", "NYSEARCA": "", "ARCA": "",
    "BATS": "", "US": "", "XNYS": "", "XNAS": "",
}
# Bloomberg / Google style country suffix after the ticker ("SHOP:CA", "AMD US").
COUNTRY_SUFFIX = {"CA": ".TO", "CN": ".TO", "CT": ".TO", "US": "", "UN": "", "UW": "", "UQ": ""}

# ---- peer scoring weights (sum = 1.0)
W_INDUSTRY = 0.20     # classification match: same industry 1.0 / related 0.6 / same sector 0.3
W_DESC = 0.30         # business-description similarity
W_SIZE = 0.17         # log market-cap proximity
W_LEADER = 0.15       # share of the pool's market cap (sqrt-scaled)
W_WATCH = 0.13        # Yahoo "people also watch"
W_CCY = 0.05          # same reporting currency as the target (comparability of accounts)

IND_SAME, IND_RELATED, IND_SECTOR = 1.0, 0.6, 0.3
TIER_A_MIN_REL = 0.6          # same or related industry; sector-only candidates (tier B) only fill empty slots
SIZE_SPAN = 30.0              # market-cap ratio at which the size score reaches 0
DESC_FULL = 0.55              # raw cosine that maps to a description score of 1.0
DESC_GENUINE_MIN = 0.28       # raw cosine below which a candidate is a comparable, not a "genuine" competitor
GENUINE_MIN_SCORE = 55.0      # final score below which a candidate is not "genuine"

# ---- hard filters
PEER_ABS_MIN_MCAP_USD = 50e6  # floor for a peer's market cap
SIZE_RATIO_MAX = 40.0         # a peer smaller than target/40 is not an investable alternative to the target
MICRO_TARGET_USD = 200e6      # below this the floor becomes target/4 and the server floor drops to 10e6
ADV_FLOOR_MIN_USD = 250e3     # liquidity floor = max(ADV_FLOOR_MIN, min(ADV_FLOOR_MAX, ADV_FLOOR_FRAC * target ADV))
ADV_FLOOR_MAX_USD = 5e6
ADV_FLOOR_FRAC = 0.01

# ---- shortlist / request budget
SHORTLIST_N = 8               # candidates whose profile (business description) is fetched, home pool
SHORTLIST_AWAY_N = 4          # extra US candidates fetched for a Canadian target when Canada is thin
SCREEN_SIZE = 250             # Yahoo maximum per page
TOP_REPAIR_N = 10             # names of Yahoo's industry leader list checked against the screener pool
MIN_TIER_A = 3                # fewer eligible same/related-industry candidates than this -> sector-wide fallback
SECTOR_FALLBACK_SIZE_BAND = 10.0   # sector-fallback candidates must be within target/10 .. target*10
PARITY_TOL = 0.03             # |P_ca * CADUSD / P_us - 1| above this -> not the same share on both sides
DEFAULT_CADUSD = 0.72         # only used when the FX rate cannot be fetched

# ---- first-name-token affiliate rule: tokens too generic to imply common ownership
GENERIC_NAME_TOKENS = frozenset("""
american america us usa united national international global world canadian canada north northern south southern
east eastern west western pacific atlantic central mid new old first royal bank banco bancorp banc general great
premier advanced applied standard universal capital energy gold silver copper lithium uranium oil gas resources
digital data micro silicon power texas california china japan india korea taiwan british european euro asia
grupo companhia compania empresa petroleo nippon home citizens community peoples farmers merchants heritage
independent security pinnacle summit pioneer park enterprise commerce republic provident columbia dollar air
airlines healthcare health medical realty real federal sun star blue green red black white big little
""".split())

# ---- industries Yahoo separates although the companies compete
RELATED_INDUSTRIES = [
    {"oil-gas-e-p", "oil-gas-integrated"},
    {"software-application", "software-infrastructure"},
    {"banks-diversified", "banks-regional"},
    {"insurance-diversified", "insurance-property-casualty", "insurance-life", "insurance-reinsurance",
     "insurance-specialty"},
    {"drug-manufacturers-general", "drug-manufacturers-specialty-generic", "biotechnology"},
    {"reit-retail", "reit-diversified"},
    {"discount-stores", "grocery-stores", "department-stores"},
    {"utilities-regulated-electric", "utilities-diversified", "utilities-regulated-gas"},
    {"gold", "other-precious-metals-mining", "silver"},
    {"copper", "other-industrial-metals-mining"},
    {"asset-management", "capital-markets"},
    {"consumer-electronics", "computer-hardware"},
    {"medical-devices", "medical-instruments-supplies", "diagnostics-research"},
    {"internet-retail", "specialty-retail"},
    {"internet-content-information", "entertainment", "electronic-gaming-multimedia"},
    {"packaged-foods", "confectioners"},
    {"semiconductors", "semiconductor-equipment-materials"},
    {"credit-services", "financial-data-stock-exchanges"},
    {"telecom-services", "communication-equipment"},
]

# ---- curated competitors for the most-searched names where Yahoo's taxonomy or text cannot find them.
# Key = US-side symbol of the target with any Canadian suffix stripped (SHOP also matches SHOP.TO).
# Values = US-side symbols + one-line reason. Each is validated against live data at scan time; an entry
# that no longer resolves is skipped and its slot is filled by the algorithm.
PEER_OVERRIDES: dict[str, list[tuple[str, str]]] = {
    "AMD":   [("NVDA", "GPU and AI-accelerator rival in data centre and gaming"),
              ("AVGO", "custom AI silicon and data-centre networking rival for hyperscaler capex"),
              ("INTC", "the x86 CPU rival in client and server")],
    "MSFT":  [("GOOGL", "cloud (GCP vs Azure), productivity suite and AI-model rival"),
              ("AMZN", "AWS is Azure's largest cloud competitor"),
              ("ORCL", "enterprise database, applications and cloud-infrastructure rival")],
    "AAPL":  [("GOOGL", "Android / Pixel, app store, search and AI-assistant rival"),
              ("MSFT", "PC operating system, productivity and consumer-AI rival"),
              ("AMZN", "devices, streaming and digital-services ecosystem rival")],
    "GOOGL": [("META", "the other half of the digital-advertising duopoly"),
              ("MSFT", "search (Bing/Copilot), cloud and AI rival"),
              ("AMZN", "cloud and retail-media advertising rival")],
    "GOOG":  [("META", "the other half of the digital-advertising duopoly"),
              ("MSFT", "search (Bing/Copilot), cloud and AI rival"),
              ("AMZN", "cloud and retail-media advertising rival")],
    "AMZN":  [("WMT", "largest retail and e-commerce rival, marketplace and advertising"),
              ("MSFT", "Azure is AWS's largest cloud competitor"),
              ("GOOGL", "cloud and advertising rival")],
    "SHOP":  [("XYZ", "Square online stores, point-of-sale and merchant payments rival"),
              ("AMZN", "marketplace and Buy-with-Prime checkout compete for the same merchants' sales"),
              ("GDDY", "small-business online store, web presence and payments rival")],
    "O":     [("NNN", "single-tenant net-lease retail REIT - the same business model"),
              ("ADC", "net-lease retail REIT with the same investment-grade tenant focus"),
              ("WPC", "diversified net-lease REIT competing for the same sale-leaseback deals")],
    "BRK-B": [("PGR", "auto-insurance arch-rival of GEICO"),
              ("CB", "largest listed commercial P&C insurer and reinsurer"),
              ("MKL", "insurance float invested in equities and owned businesses - the same model, far smaller")],
    "BRK-A": [("PGR", "auto-insurance arch-rival of GEICO"),
              ("CB", "largest listed commercial P&C insurer and reinsurer"),
              ("MKL", "insurance float invested in equities and owned businesses - the same model, far smaller")],
}
