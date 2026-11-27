"""Who owns the company, and have insiders been buying with their own money?

Insiders (officers and directors) must report their trades within two business days on SEC Form 4. Yahoo
republishes those reports; this module reads them as an investor would:

* An open-market **purchase** is the one trade with a single motive — the insider thinks the shares are cheap.
  Several insiders buying within a few months of each other ("cluster buying") is the strongest version.
* A **sale** has many motives (taxes, a house, diversifying, a pre-planned 10b5-1 schedule), so selling on its own
  says little unless it is unusually large.
* Grants, option exercises and gifts are not market decisions and are shown but not counted.

The ten largest fund holders come from the funds' quarterly 13F reports, so they are always weeks to months old.

    analyze_ownership(company) -> OwnershipReport      (pure; never raises on missing data)
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

import pandas as pd

from nrscanner import fmt
from nrscanner.datatypes import CompanyData, finite
from nrscanner.models import FundHolder, InsiderTrade, OwnershipReport

LOOKBACK_DAYS = 365
SIGNAL_DAYS = 183                      # the buying signal looks at the last six months
CLUSTER_DAYS = 90
CLUSTER_BUYERS = 3
MIN_BUY_VALUE = 10_000                 # token purchases do not count
HOLDER_CHANGE = 0.02                   # a fund "added" or "trimmed" when its holding moved more than 2%
MAX_TRADES = 30

KIND_LABELS = {"buy": "Bought on the market", "sell": "Sold on the market", "award": "Granted by the company",
               "exercise": "Exercised options", "gift": "Gift", "other": "Other"}
_PRICE_RE = re.compile(r"at price\s+([0-9][0-9,]*\.?[0-9]*)")


def classify(text: Any, transaction: Any = None) -> str:
    words = f"{text or ''} {transaction or ''}".lower()
    if "purchase" in words or words.strip().startswith("buy"):
        return "buy"
    if "sale" in words or "sold" in words:
        return "sell"
    if "award" in words or "grant" in words:
        return "award"
    if "exercise" in words or "conversion" in words:
        return "exercise"
    if "gift" in words:
        return "gift"
    return "other"


def _price(text: Any, value: Optional[float], shares: Optional[float]) -> Optional[float]:
    match = _PRICE_RE.search(str(text or ""))
    if match:
        found = finite(match.group(1).replace(",", ""))
        if found:
            return found
    return value / shares if value and shares else None


def _day(value: Any) -> Optional[date]:
    try:
        stamp = pd.Timestamp(value)
    except (TypeError, ValueError):
        return None
    return None if pd.isna(stamp) else stamp.date()


def trades(frame: Optional[pd.DataFrame], today: date) -> list[InsiderTrade]:
    """Insider trades of the last year, newest first."""
    if frame is None or frame.empty:
        return []
    out = []
    since = today - timedelta(days=LOOKBACK_DAYS)
    for row in frame.to_dict("records"):
        day = _day(row.get("Start Date"))
        if day is None or day < since:
            continue
        shares, value = finite(row.get("Shares")), finite(row.get("Value"))
        kind = classify(row.get("Text"), row.get("Transaction"))
        out.append(InsiderTrade(date=day.isoformat(), insider=str(row.get("Insider") or "").title(),
                                position=str(row.get("Position") or ""), kind=kind, kind_label=KIND_LABELS[kind],
                                shares=shares, value=value if value else None,
                                price=_price(row.get("Text"), value, shares)))
    out.sort(key=lambda t: t.date or "", reverse=True)
    return out


def _cluster(buys: list[InsiderTrade]) -> bool:
    """At least CLUSTER_BUYERS different insiders bought within any CLUSTER_DAYS-day span."""
    dated = sorted((date.fromisoformat(t.date), t.insider) for t in buys if t.date)
    for i, (start, _) in enumerate(dated):
        people = {name for day, name in dated[i:] if (day - start).days <= CLUSTER_DAYS}
        if len(people) >= CLUSTER_BUYERS:
            return True
    return False


def holders(frame: Optional[pd.DataFrame]) -> list[FundHolder]:
    if frame is None or frame.empty:
        return []
    out = []
    for row in frame.to_dict("records"):
        name = str(row.get("Holder") or "").strip()
        if not name:
            continue
        day = _day(row.get("Date Reported"))
        out.append(FundHolder(name=name, pct_held=finite(row.get("pctHeld")), shares=finite(row.get("Shares")),
                              value=finite(row.get("Value")), change=finite(row.get("pctChange")),
                              date=day.isoformat() if day else None))
    return out


def _urls(symbol: str, market: str) -> tuple[str, str, Optional[str]]:
    yahoo = f"https://finance.yahoo.com/quote/{symbol}"
    sec = (f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={symbol}&type=4&dateb=&owner=include&count=40"
           if market == "US" else None)
    return f"{yahoo}/insider-transactions/", f"{yahoo}/holders/", sec


def analyze_ownership(company: CompanyData, today: Optional[date] = None) -> OwnershipReport:
    today = today or datetime.now(timezone.utc).date()
    symbol, profile = company.symbol, company.profile
    insiders_url, holders_url, filings_url = _urls(symbol, profile.market)
    major = company.major_holders or {}
    count = finite(major.get("institutionsCount"))
    report = OwnershipReport(symbol=symbol, currency=profile.currency or "USD",
                             insiders_pct=finite(major.get("insidersPercentHeld")),
                             institutions_pct=finite(major.get("institutionsPercentHeld")),
                             institutions_count=int(count) if count else None,
                             insiders_url=insiders_url, holders_url=holders_url, filings_url=filings_url)

    # ---- insiders
    recent = trades(company.insider_transactions, today)
    report.trades = recent[:MAX_TRADES]
    since = (today - timedelta(days=SIGNAL_DAYS)).isoformat()
    buys = [t for t in recent if t.kind == "buy" and (t.value or 0) >= MIN_BUY_VALUE]
    sells = [t for t in recent if t.kind == "sell"]
    report.buyers = len({t.insider for t in buys})
    report.sellers = len({t.insider for t in sells})
    report.bought_value = sum(t.value or 0 for t in buys) or None
    report.sold_value = sum(t.value or 0 for t in sells) or None
    report.last_buy = buys[0].date if buys else None
    recent_buys = [t for t in buys if (t.date or "") >= since]
    recent_sells = [t for t in sells if (t.date or "") >= since]
    ccy = report.currency
    if company.insider_transactions is None:
        report.signal, report.signal_label = "unknown", "No insider data"
        report.headline = "Yahoo has no insider trades for this company."
        report.text = ("Insider reports are filed for US-listed companies; Canadian-only listings report to SEDI, "
                       "which Yahoo does not cover well.")
    elif recent_buys and _cluster(recent_buys):
        people = len({t.insider for t in recent_buys})
        report.signal, report.signal_label, report.tone = "cluster_buying", "Several insiders buying", "positive"
        report.headline = f"{people} insiders bought shares with their own money in the last six months."
        report.text = (f"Together they spent {fmt.money(sum(t.value or 0 for t in recent_buys), ccy)}. Several insiders "
                       "buying within weeks of each other is the strongest insider signal there is: each one is "
                       "betting personal money that the shares are cheap.")
    elif recent_buys:
        people = sorted({t.insider for t in recent_buys})
        who = people[0] if len(people) == 1 else f"{len(people)} insiders"
        report.signal, report.signal_label, report.tone = "buying", "Insider buying", "positive"
        report.headline = f"{who} bought shares with their own money in the last six months."
        report.text = (f"{fmt.money(sum(t.value or 0 for t in recent_buys), ccy)} bought on the open market"
                       f"{' while others sold' if recent_sells else ''}. Insiders buy for one reason — they think the "
                       "price will rise — so this is a mildly good sign, not a guarantee.")
        if recent_sells:
            report.signal = "mixed"
            report.signal_label = "Buying and selling"
    elif recent_sells:
        sold = sum(t.value or 0 for t in recent_sells)
        people = len({t.insider for t in recent_sells})
        report.signal, report.signal_label = "selling", "Selling, no buying"
        report.headline = (f"{people} insider{'s' if people != 1 else ''} sold {fmt.money(sold, ccy)} of shares in the "
                           "last six months; none bought.")
        report.text = ("Insiders sell for many reasons — taxes, a house, spreading their wealth, or sales planned months "
                       "ahead — so selling on its own says little. Steady selling by executives paid in shares is normal.")
    else:
        report.signal, report.signal_label = "quiet", "No market trades"
        report.headline = "No insider bought or sold shares on the open market in the last six months."
        report.text = "Grants, option exercises and gifts may still appear below; they are not market decisions."

    # ---- funds
    report.holders = holders(company.institutional_holders)
    if report.holders:
        added = [h for h in report.holders if h.change is not None and h.change > HOLDER_CHANGE]
        trimmed = [h for h in report.holders if h.change is not None and h.change < -HOLDER_CHANGE]
        report.holders_added, report.holders_trimmed = len(added), len(trimmed)
        dates = sorted({h.date for h in report.holders if h.date})
        as_of = f" (reports up to {fmt_date(dates[-1])})" if dates else ""
        text = (f"Of the {len(report.holders)} largest fund holders, {len(added)} added shares and {len(trimmed)} "
                f"trimmed in their latest quarter{as_of}.")
        if added:
            top = max(added, key=lambda h: h.change or 0)
            text += f" Biggest increase: {top.name} ({fmt.pct(top.change, 0, signed=True)})."
        if trimmed:
            low = min(trimmed, key=lambda h: h.change or 0)
            text += f" Biggest cut: {low.name} ({fmt.pct(low.change, 0, signed=True)})."
        text += (" Index funds such as Vanguard and BlackRock buy or sell to follow an index, so their changes say "
                 "little about the company.")
        report.holders_text = text
    if report.institutions_pct is not None:
        report.notes.append(f"Funds and institutions own {fmt.pct(report.institutions_pct, 0)} of the shares"
                            + (f" across {report.institutions_count:,} holders" if report.institutions_count else "")
                            + (f"; insiders own {fmt.pct(report.insiders_pct, 1)}." if report.insiders_pct is not None else "."))
    report.notes.append("Insider trades come from SEC Form 4 reports via Yahoo Finance; fund holdings from quarterly "
                        "13F reports, which are up to 45 days late when filed.")
    return report


def fmt_date(iso: str) -> str:
    day = date.fromisoformat(iso)
    return f"{day:%b} {day.day}, {day.year}"
