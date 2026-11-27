"""Forensic composites: Piotroski F-score, Altman Z-score, Beneish M-score.

Each is computed from the last two or three fiscal years exactly as published, stored as a fact (so it
can be scored) and as a ``CompositeScore`` with its individual checks (so it can be shown). They apply
to ordinary operating companies only — never to banks, insurers or REITs, whose balance sheets make
these models meaningless.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from nrscanner import fmt
from nrscanner.core import safe_div
from nrscanner.models import CompositeCheck, CompositeScore

if TYPE_CHECKING:   # pragma: no cover
    from nrscanner.fundamentals.builder import Ctx

ALTMAN_SAFE, ALTMAN_DISTRESS = 2.99, 1.81
BENEISH_THRESHOLD = -1.78           # above this the model classifies the company as a likely manipulator
BENEISH_GREY = -2.22
PIOTROSKI_MIN_CHECKS = 7            # fewer computable signals than this = not reported


def add_composites(x: "Ctx") -> None:
    operating = x.f.template in ("general", "cyclical")
    _piotroski(x, applicable=x.f.template in ("general", "cyclical", "utility"))
    _altman(x, applicable=operating)
    _beneish(x, applicable=operating and "pre_revenue" not in x.f.overlays)


def _not_applicable(x: "Ctx", fid: str, name: str, scale: str, why: str) -> None:
    x.f.set(fid, name, None, "ratio", reason=why)
    x.f.composites.append(CompositeScore(id=fid, name=name, applicable=False, scale=scale, reason=why))


# ------------------------------------------------------------------------------------------ Piotroski
def _piotroski(x: "Ctx", applicable: bool) -> None:
    name, scale = "Piotroski F-score", "0-9 (8-9 strong, 0-2 weak)"
    if not applicable:
        return _not_applicable(x, "piotroski_f", name, scale, f"not designed for a {x.f.template_label.lower()}")
    st = x.st
    assets = lambda k: st.bal("total_assets", k)          # noqa: E731
    net0, net1 = st.flow("net_income", 0), st.flow("net_income", 1)
    ocf0 = st.fy("ocf", 0)
    # Returns use beginning-of-year assets, as in Piotroski (2000); fall back to year-end when unavailable.
    roa0 = safe_div(net0, assets(1) or assets(0))
    roa1 = safe_div(net1, assets(2) or assets(1))
    cfo0 = safe_div(ocf0, assets(1) or assets(0))

    def leverage(k: int) -> Optional[float]:
        debt = st.bal("ltd_incl_leases", k)
        if debt is None:
            debt = st.bal("long_term_debt", k)
        return safe_div(debt, assets(k))

    def liquidity(k: int) -> Optional[float]:
        return safe_div(st.bal("current_assets", k), st.bal("current_liabilities", k))

    def gross_margin(k: int) -> Optional[float]:
        return safe_div(st.gross_profit(k), st.fy("revenue", k))

    def turnover(k: int) -> Optional[float]:
        return safe_div(st.fy("revenue", k), assets(k + 1) or assets(k))

    shares0, shares1 = st.fy("shares_diluted", 0), st.fy("shares_diluted", 1)

    def check(label: str, value: Optional[float], passed: Optional[bool], detail: str) -> CompositeCheck:
        return CompositeCheck(name=label, passed=passed, value=value, detail=detail)

    def better(a: Optional[float], b: Optional[float], higher: bool = True) -> Optional[bool]:
        if a is None or b is None:
            return None
        return a > b if higher else a < b

    checks = [
        check("Positive return on assets", roa0, None if roa0 is None else roa0 > 0, f"ROA {fmt.pct(roa0)}"),
        check("Positive operating cash flow", cfo0, None if ocf0 is None else ocf0 > 0, f"OCF {fmt.compact(ocf0)}"),
        check("Return on assets improved", None, better(roa0, roa1), f"{fmt.pct(roa1)} → {fmt.pct(roa0)}"),
        check("Cash flow exceeds net income", None, better(ocf0, net0),
              f"OCF {fmt.compact(ocf0)} vs net income {fmt.compact(net0)}"),
        check("Long-term leverage fell", None, better(leverage(0), leverage(1), higher=False),
              f"{fmt.pct(leverage(1))} → {fmt.pct(leverage(0))} of assets"),
        check("Liquidity improved", None, better(liquidity(0), liquidity(1)),
              f"current ratio {fmt.multiple(liquidity(1))} → {fmt.multiple(liquidity(0))}"),
        check("No share dilution", None, None if not (shares0 and shares1) else shares0 <= shares1 * 1.005,
              f"shares {fmt.compact(shares1)} → {fmt.compact(shares0)}"),
        check("Gross margin improved", None, better(gross_margin(0), gross_margin(1)),
              f"{fmt.pct(gross_margin(1))} → {fmt.pct(gross_margin(0))}"),
        check("Asset turnover improved", None, better(turnover(0), turnover(1)),
              f"{fmt.multiple(turnover(1), 2)} → {fmt.multiple(turnover(0), 2)}"),
    ]
    known = [c for c in checks if c.passed is not None]
    if len(known) < PIOTROSKI_MIN_CHECKS:
        return _not_applicable(x, "piotroski_f", name, scale,
                               f"only {len(known)} of 9 signals could be computed (needs two full fiscal years)")
    passed = sum(1 for c in known if c.passed)
    score = passed * 9.0 / len(known)                     # rescaled when 7 or 8 signals are available
    zone, tone = ("strong", "positive") if score >= 7 else (("weak", "negative") if score <= 3 else ("neutral", "neutral"))
    end = st.fy_date("I", 0)
    period = f"FY{end.year} vs FY{end.year - 1}" if end is not None else "last two fiscal years"
    x.f.set("piotroski_f", name, score, "ratio", period=period,
            formula="Nine pass/fail signals of profitability, leverage/liquidity and operating efficiency",
            passed=passed, computable=len(known))
    x.f.composites.append(CompositeScore(
        id="piotroski_f", name=name, value=score, display=f"{passed}/{len(known)}", scale=scale, zone=zone, tone=tone,
        interpretation=(f"{passed} of {len(known)} fundamental-improvement signals pass "
                        f"({'broad improvement' if score >= 7 else 'deteriorating fundamentals' if score <= 3 else 'mixed picture'})."),
        checks=checks))


# --------------------------------------------------------------------------------------------- Altman
def _altman(x: "Ctx", applicable: bool) -> None:
    name, scale = "Altman Z-score", "> 2.99 safe · 1.81-2.99 grey · < 1.81 distress"
    if not applicable:
        return _not_applicable(x, "altman_z", name, scale, f"not meaningful for a {x.f.template_label.lower()}")
    st, f = x.st, x.f
    assets, liabilities = st.bal("total_assets"), st.bal("total_liabilities")
    working, retained = st.working_capital(), st.bal("retained_earnings")
    ebit, revenue, cap = f.get("ebit_ttm"), f.get("revenue_ttm"), f.get("market_cap_fin")
    parts = {
        "Working capital / assets": (1.2, safe_div(working, assets)),
        "Retained earnings / assets": (1.4, safe_div(retained, assets)),
        "EBIT / assets": (3.3, safe_div(ebit, assets)),
        "Market value of equity / liabilities": (0.6, safe_div(cap, liabilities)),
        "Revenue / assets": (1.0, safe_div(revenue, assets)),
    }
    missing = [label for label, (_, value) in parts.items() if value is None]
    if missing:
        return _not_applicable(x, "altman_z", name, scale, "missing inputs: " + ", ".join(missing).lower())
    z = sum(weight * value for weight, value in parts.values())       # type: ignore[operator]
    zone, tone = ("safe", "positive") if z > ALTMAN_SAFE else (("distress", "negative") if z < ALTMAN_DISTRESS
                                                               else ("grey", "neutral"))
    f.set("altman_z", name, z, "ratio", period=x.label_bs,
          formula="1.2·WC/TA + 1.4·RE/TA + 3.3·EBIT/TA + 0.6·MVE/TL + 1.0·Sales/TA")
    f.composites.append(CompositeScore(
        id="altman_z", name=name, value=z, display=f"{z:.2f}", scale=scale, zone=zone, tone=tone,
        interpretation={"safe": "Low bankruptcy risk on Altman's model.",
                        "grey": "Grey zone: not distressed, but not comfortably safe either.",
                        "distress": "Distress zone: the balance sheet and earnings resemble companies that later failed."}[zone],
        checks=[CompositeCheck(name=f"{weight} × {label}", value=value, detail=f"{value:.3f}")
                for label, (weight, value) in parts.items()]))


# -------------------------------------------------------------------------------------------- Beneish
def _beneish(x: "Ctx", applicable: bool) -> None:
    name, scale = "Beneish M-score", "< -2.22 unlikely · -2.22 to -1.78 grey · > -1.78 possible manipulation"
    if not applicable:
        return _not_applicable(x, "beneish_m", name, scale, "not designed for this kind of company")
    st = x.st

    def b(item: str, k: int) -> Optional[float]:
        return st.bal(item, k)

    sales = [st.fy("revenue", k) for k in (0, 1)]
    receivables = [b("receivables", k) for k in (0, 1)]
    gross = [safe_div(st.gross_profit(k), st.fy("revenue", k)) for k in (0, 1)]
    current_assets = [b("current_assets", k) for k in (0, 1)]
    ppe = [b("net_ppe", k) for k in (0, 1)]
    assets = [b("total_assets", k) for k in (0, 1)]
    depreciation = [st.da(k) for k in (0, 1)]
    sga = [st.fy("sga", k) for k in (0, 1)]
    long_debt = [b("ltd_incl_leases", k) if b("ltd_incl_leases", k) is not None else b("long_term_debt", k) for k in (0, 1)]
    current_liabilities = [b("current_liabilities", k) for k in (0, 1)]
    net_income, ocf = st.fy("net_income_cont", 0) or st.fy("net_income", 0), st.fy("ocf", 0)

    def ratio(numerator: Optional[float], denominator: Optional[float]) -> Optional[float]:
        return safe_div(numerator, denominator)

    def quality(k: int) -> Optional[float]:
        if None in (current_assets[k], ppe[k], assets[k]) or not assets[k]:
            return None
        return 1.0 - (current_assets[k] + ppe[k]) / assets[k]

    def dep_rate(k: int) -> Optional[float]:
        if depreciation[k] is None or ppe[k] is None:
            return None
        return safe_div(depreciation[k], depreciation[k] + ppe[k])

    def lev(k: int) -> Optional[float]:
        if long_debt[k] is None or current_liabilities[k] is None:
            return None
        return safe_div(long_debt[k] + current_liabilities[k], assets[k])

    variables = {
        "DSRI (receivables vs sales)": (0.920, ratio(ratio(receivables[0], sales[0]), ratio(receivables[1], sales[1]))),
        "GMI (gross margin deterioration)": (0.528, ratio(gross[1], gross[0])),
        "AQI (asset quality)": (0.404, ratio(quality(0), quality(1))),
        "SGI (sales growth)": (0.892, ratio(sales[0], sales[1])),
        "DEPI (depreciation rate)": (0.115, ratio(dep_rate(1), dep_rate(0))),
        "SGAI (SG&A vs sales)": (-0.172, ratio(ratio(sga[0], sales[0]), ratio(sga[1], sales[1]))),
        "TATA (accruals / assets)": (4.679, safe_div(net_income - ocf, assets[0])
                                     if net_income is not None and ocf is not None else None),
        "LVGI (leverage)": (-0.327, ratio(lev(0), lev(1))),
    }
    missing = [label.split(" ")[0] for label, (_, value) in variables.items() if value is None]
    if missing:
        return _not_applicable(x, "beneish_m", name, scale, "inputs not available: " + ", ".join(missing))
    m = -4.84 + sum(weight * value for weight, value in variables.values())   # type: ignore[operator]
    zone, tone = ("unlikely", "positive") if m < BENEISH_GREY else (("flagged", "negative") if m > BENEISH_THRESHOLD
                                                                   else ("grey", "neutral"))
    end = st.fy_date("I", 0)
    x.f.set("beneish_m", name, m, "ratio", period=f"FY{end.year} vs FY{end.year - 1}" if end is not None else None,
            formula="-4.84 + 0.92·DSRI + 0.528·GMI + 0.404·AQI + 0.892·SGI + 0.115·DEPI - 0.172·SGAI + 4.679·TATA - 0.327·LVGI")
    x.f.composites.append(CompositeScore(
        id="beneish_m", name=name, value=m, display=f"{m:.2f}", scale=scale, zone=zone, tone=tone,
        interpretation={"unlikely": "No statistical sign of earnings manipulation.",
                        "grey": "Borderline: some accounting ratios moved in the direction manipulators' do.",
                        "flagged": "The accounting pattern resembles past earnings manipulators. Fast legitimate growth "
                                   "also triggers this — read the receivables and accruals before trusting it."}[zone],
        checks=[CompositeCheck(name=label, value=value, detail=f"{value:.3f} × {weight:+.3f}")
                for label, (weight, value) in variables.items()]))
