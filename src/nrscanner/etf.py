"""ETF check: what a fund holds and the questions an investor asks before buying one.

A fund has no profits of its own to score, so there is no 0-100 grade here. Instead each check answers
one plain question — cost, size, ease of trading, how spread out the money is, how the fund is built,
how long it has existed, how rough the ride has been — and the answer follows from the checks.

``build_report`` is pure (data in, report out) so it can be tested offline; ``analyze_etf`` fetches.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Optional
from urllib.parse import quote

import pandas as pd

from nrscanner import fmt
from nrscanner.datatypes import finite
from nrscanner.errors import ScanFailure
from nrscanner.fundkind import is_leveraged, leverage, leverage_label
from nrscanner.models import (
    Candle,
    ChartData,
    EtfCheck,
    EtfHolding,
    EtfReport,
    EtfReturn,
    EtfWeight,
    LinePoint,
    MarketMood,
    PlainTerm,
)
from nrscanner.peers import config as C
from nrscanner.peers.resolve import exchange_label

ProgressFn = Callable[[str, str, float], None]
YAHOO = "https://finance.yahoo.com/quote/{}/"

TYPE_LABELS = {
    "broad_index": "a broad stock-market index fund",
    "bond": "a bond fund",
    "portfolio": "an all-in-one portfolio fund (it owns other funds)",
    "sector": "a sector or theme fund",
    "leveraged": "a leveraged or inverse trading fund",
    "option_income": "an option-income (covered-call) fund",
    "commodity": "a commodity or crypto fund",
    "money_market": "a cash / money-market fund",
    "equity": "a stock fund",
}
TYPE_SHORT = {
    "broad_index": "Broad stock-market index fund", "bond": "Bond fund", "portfolio": "All-in-one portfolio fund",
    "sector": "Sector or theme fund", "leveraged": "Leveraged or inverse trading fund",
    "option_income": "Option-income (covered-call) fund", "commodity": "Commodity or crypto fund",
    "money_market": "Cash / money-market fund", "equity": "Stock fund",
}
SECTOR_NAMES = {
    "technology": "Technology", "financial_services": "Financials", "healthcare": "Health care",
    "consumer_cyclical": "Consumer discretionary", "consumer_defensive": "Consumer staples", "energy": "Energy",
    "industrials": "Industrials", "basic_materials": "Materials", "utilities": "Utilities", "realestate": "Real estate",
    "communication_services": "Communication services",
}
ASSET_NAMES = {"stockPosition": "Stocks", "bondPosition": "Bonds", "cashPosition": "Cash",
               "preferredPosition": "Preferred shares", "convertiblePosition": "Convertibles", "otherPosition": "Other"}
RATING_NAMES = {"aaa": "AAA", "aa": "AA", "a": "A", "bbb": "BBB", "bb": "BB", "b": "B", "below_b": "Below B",
                "other": "Not rated / other"}

_MONEY = re.compile(r"money market|high interest savings|cash management|\bcash\b|treasury bill|t-bill|savings", re.I)
_COMMODITY = re.compile(r"\b(gold|silver|bullion|platinum|bitcoin|ether(eum)?|crypto|solana|xrp|oil|natural gas|"
                        r"commodit(y|ies)|uranium)\b", re.I)
_OPTION = re.compile(r"covered call|premium income|option income|enhanced (yield|income)|buywrite|yield shares|"
                     r"income (strategy|shares)|derivative income", re.I)
_PORTFOLIO = re.compile(r"portfolio|asset allocation|all[- ]equity|balanced|growth etf|conservative etf|"
                        r"income etf portfolio", re.I)
_BROAD = re.compile(r"s&p 500|s&p/tsx|tsx 60|tsx composite|total (u\.?s\.?|stock|market|world|international)|all[- ]cap|"
                    r"composite|msci (world|eafe|acwi|emerging|canada|usa|europe|japan)|ftse (all|developed|emerging|"
                    r"global|canada)|nasdaq[- ]100|russell (1000|2000|3000)|dow jones|broad market|large[- ]cap index|"
                    r"core s&p|core msci|total market", re.I)
_SECTOR = re.compile(r"technology|tech\b|financial|bank|energy|health|biotech|utilit|real estate|reit|semiconductor|"
                     r"miner|clean|cyber|artificial intelligence|\bai\b|robot|innovation|infrastructure|cannabis|"
                     r"pharma|insurance|homebuild|aerospace|defen[cs]e|internet|cloud|software|lithium|battery", re.I)
_FUND_NAME = re.compile(r"\b(etf|fund|trust|index|portfolio|money market|ishares|spdr|vanguard|proshares|invesco qqq)\b", re.I)
_HEDGED = re.compile(r"hedged", re.I)
_US_EXPOSURE = re.compile(r"s&p 500|u\.?s\.?\b|nasdaq|total us|russell|dow jones|america", re.I)


# ------------------------------------------------------------------------------------------ helpers
def yahoo_url(symbol: Optional[str]) -> Optional[str]:
    return YAHOO.format(quote(symbol, safe=".-^=")) if symbol else None


def _is_fund(name: str, symbol: Optional[str]) -> bool:
    return bool(_FUND_NAME.search(name or "")) or bool(symbol and symbol.upper().endswith("XX"))


def _holding(raw: dict[str, Any], scale: float = 1.0) -> EtfHolding:
    symbol = raw.get("symbol") or None
    name = str(raw.get("name") or symbol or "Unknown")
    weight = finite(raw.get("weight"))
    return EtfHolding(symbol=symbol, name=name, weight=None if weight is None else weight * scale,
                      url=yahoo_url(symbol), is_fund=_is_fund(name, symbol))


def _weights(raw: dict[str, float], names: dict[str, str], minimum: float = 0.0005) -> list[EtfWeight]:
    rows = [EtfWeight(id=k, name=names.get(k, k.replace("_", " ").capitalize()), weight=v)
            for k, v in raw.items() if v is not None and v >= minimum and k in names]
    return sorted(rows, key=lambda w: -(w.weight or 0.0))


def classify(name: str, category: Optional[str], beta: Optional[float], assets: dict[str, float],
             sectors: dict[str, float], holdings: list[EtfHolding]) -> str:
    text = f"{name} {category or ''}"
    category_text = (category or "").lower()
    if is_leveraged(name, category, beta):
        return "leveraged"
    if "money market" in category_text or (_MONEY.search(name) and (assets.get("cashPosition") or 0) >= 0.5) \
            or (assets.get("cashPosition") or 0) >= 0.8:
        return "money_market"
    if "digital asset" in category_text or "commodit" in category_text or (
            _COMMODITY.search(name) and (assets.get("stockPosition") or 0) < 0.5 and (assets.get("bondPosition") or 0) < 0.5):
        return "commodity"
    if (assets.get("bondPosition") or 0) >= 0.6:
        return "bond"
    if "derivative income" in category_text or _OPTION.search(text):
        return "option_income"
    funds = [h for h in holdings if h.is_fund and (h.weight or 0) >= 0.03]
    if _PORTFOLIO.search(name) or (len(funds) >= 3 and sum(h.weight or 0 for h in funds) >= 0.7):
        return "portfolio"
    if _BROAD.search(name):
        return "broad_index"
    top_sector = max(sectors.values()) if sectors else 0.0
    if top_sector >= 0.5 or _SECTOR.search(name):
        return "sector"
    return "equity"


def _annualised(series: pd.Series, years: int) -> Optional[float]:
    """Annualised total return over ``years`` (dividends included), or None with too little history."""
    if series.empty:
        return None
    end = series.index[-1]
    start_at = end - pd.DateOffset(years=years)
    if series.index[0] > start_at + pd.Timedelta(days=10):
        return None
    start = series.asof(start_at)
    if start is None or not start or math.isnan(start):
        return None
    return (series.iloc[-1] / start) ** (1.0 / years) - 1.0


def _worst_drop(series: pd.Series) -> tuple[Optional[float], str]:
    window = series[series.index >= series.index[-1] - pd.DateOffset(years=5)]
    if len(window) < 60:
        return None, ""
    peaks = window.cummax()
    drawdown = window / peaks - 1.0
    trough_at = drawdown.idxmin()
    depth = float(drawdown.min())
    if depth > -0.02:
        return depth, "It has not fallen meaningfully in the last five years."
    peak_value = peaks[trough_at]
    peak_at = window[:trough_at][window[:trough_at] >= peak_value].index[-1]
    after = window[trough_at:]
    recovered = after[after >= peak_value]
    full = series.index[0] <= series.index[-1] - pd.DateOffset(years=5) + pd.Timedelta(days=10)
    span = "the last five years" if full else "its history"
    text = (f"Its deepest fall in {span} was {fmt.pct(depth, 0)}, from {peak_at:%b %Y} to {trough_at:%b %Y}. ")
    if len(recovered):
        months = max(1, round((recovered.index[0] - trough_at).days / 30.4))
        text += f"It took about {months} month{'s' if months != 1 else ''} to climb back to its old high."
    else:
        text += "It has not yet climbed back to that high."
    return depth, text


def reset_cost(total: pd.Series, factor: float, years: int) -> Optional[tuple[float, float, float]]:
    """What the daily reset did to a leveraged fund over the last ``years``: (what it follows, factor x that,
    what the fund returned). What it follows is worked back from the fund's own daily moves (each divided by
    the factor), so the fund's fees count against the fund. None with less than ``years`` of prices."""
    if total is None or len(total) < 2 or not factor:
        return None
    start = total.index[-1] - pd.DateOffset(years=years)
    if total.index[0] > start + pd.Timedelta(days=10):
        return None
    before = total[total.index <= start + pd.Timedelta(days=4)]
    window = total[total.index >= before.index[-1]] if len(before) else total
    daily = window.astype(float).pct_change().dropna()
    if len(daily) < 150 * years:
        return None
    fund = float((1.0 + daily).prod() - 1.0)
    followed = float((1.0 + daily / factor).prod() - 1.0)
    return followed, factor * followed, fund


def _reset_check(name: str, total: pd.Series, factor: Optional[float]) -> Optional[EtfCheck]:
    """The leveraged-fund check that shows the daily reset at work on this fund's own prices."""
    if factor is None:
        return EtfCheck(id="reset", question="What has the daily reset cost?", status="warn",
                        answer="Its name does not say how many times it multiplies each day",
                        detail="Check the fund provider's page for its daily multiple before going near it.")
    rows = [(years, reset_cost(total, factor, years)) for years in (1, 3, 5)]
    rows = [(y, r) for y, r in rows if r is not None]
    times = f"{abs(factor):g} times" if factor > 0 else f"minus {abs(factor):g} times"
    if not rows:
        return EtfCheck(id="reset", question="What has the daily reset cost?", status="warn",
                        answer="Too new to measure",
                        detail=f"It aims for {times} each day's move. With less than a year of prices the cost of the "
                               "daily reset cannot be measured yet; for similar funds it has often been large.")

    def line(years: int, r: tuple[float, float, float]) -> str:
        followed, naive, fund = r
        span = "the last 12 months" if years == 1 else f"the last {years} years"
        moved = f"{'rose' if followed >= 0 else 'fell'} about {fmt.pct(abs(followed), 0)}"
        return (f"Over {span}, what it follows {moved}. {times.capitalize()} that is {fmt.pct(naive, 0, True)}, "
                f"but the fund returned {fmt.pct(fund, 0, True)}.")
    longest_years, longest = rows[-1]
    followed, naive, fund = longest
    gap = naive - fund
    span = "Last 12 months" if longest_years == 1 else f"Last {longest_years} years"
    answer = f"{span}: what it follows {fmt.pct(followed, 0, True)}, the fund {fmt.pct(fund, 0, True)}"
    if gap > 0.05:
        status = "fail"
    elif gap < -0.05:
        answer, status = answer + " — the reset helped this time", "warn"
    else:
        answer, status = answer + " — little cost so far", "warn"
    detail = " ".join(line(y, r) for y, r in rows) + (
        " The gap is the daily reset: after a fall the fund has less money to multiply, so up-and-down markets "
        "grind it down. In a smooth, steady climb it can help instead — but you cannot know which market you "
        "will get. (What it follows is worked out from the fund's own daily moves, so fees count against it.)")
    return EtfCheck(id="reset", question="What has the daily reset cost?", status=status, answer=answer, detail=detail)


def _chart(symbol: str, currency: str, bars: pd.DataFrame) -> Optional[ChartData]:
    if bars is None or len(bars) < 2:
        return None
    frame = bars[bars.index >= bars.index[-1] - pd.DateOffset(years=5)]
    candles = [Candle(t=f"{t:%Y-%m-%d}", o=float(r.Open), h=float(r.High), l=float(r.Low), c=float(r.Close),
                      v=float(r.Volume or 0.0)) for t, r in frame.iterrows()]
    overlays = {}
    for window in (50, 200):
        line = bars["Close"].rolling(window).mean().reindex(frame.index).dropna()
        overlays[f"SMA {window}"] = [LinePoint(t=f"{t:%Y-%m-%d}", v=float(v)) for t, v in line.items()]
    return ChartData(symbol=symbol, currency=currency, candles=candles, overlays=overlays)


# ------------------------------------------------------------------------------------------- report
def build_report(symbol: str, query: str, info: dict[str, Any], profile: dict[str, Any], bars: pd.DataFrame,
                 parent: Optional[tuple[str, dict[str, Any]]] = None, mood: Optional[MarketMood] = None) -> EtfReport:
    """The ETF report from Yahoo's quote ``info``, fund ``profile`` (see YahooProvider.fund_profile), daily
    ``bars`` and, for a fund that mostly owns one other fund, that fund's symbol and profile."""
    name = str(info.get("longName") or info.get("shortName") or symbol)
    currency = str(info.get("currency") or "USD").upper()
    money = lambda v: fmt.money(v, currency)                                    # noqa: E731
    category = profile.get("category") or info.get("category")
    assets_mix = profile.get("asset_classes") or {}
    sectors_raw = profile.get("sectors") or {}
    holdings = [_holding(h) for h in profile.get("top_holdings") or []]

    look_through: list[EtfHolding] = []
    look_through_of = None
    if parent and holdings and (holdings[0].weight or 0) >= 0.5:
        look_through_of = parent[0]
        scale = holdings[0].weight or 1.0
        look_through = [_holding(h, scale) for h in parent[1].get("top_holdings") or []]
        if not sectors_raw:
            sectors_raw = parent[1].get("sectors") or {}

    beta = finite(info.get("beta3Year"))
    fund_type = classify(name, category, beta, assets_mix, sectors_raw, holdings)
    price = finite(info.get("regularMarketPrice")) or finite(info.get("previousClose"))
    if price is None and bars is not None and len(bars):
        price = float(bars["Close"].iloc[-1])
    previous = finite(info.get("regularMarketPreviousClose")) or finite(info.get("previousClose"))
    expense = finite(profile.get("expense_ratio"))
    if expense is None and finite(info.get("netExpenseRatio")) is not None:
        expense = finite(info.get("netExpenseRatio")) / 100.0
    assets = finite(info.get("totalAssets")) or finite(info.get("netAssets"))
    dist_yield = finite(info.get("yield"))
    if dist_yield is None and finite(info.get("dividendYield")) is not None:
        dist_yield = finite(info.get("dividendYield")) / 100.0
    volume = finite(info.get("averageDailyVolume3Month")) or finite(info.get("averageVolume"))
    avg_value = volume * price if volume is not None and price else None
    inception_raw = finite(info.get("fundInceptionDate"))
    inception = datetime.fromtimestamp(inception_raw, tz=timezone.utc).date() if inception_raw else None
    if inception is None and bars is not None and len(bars) > 1 \
            and bars.index[0] > bars.index[-1] - pd.DateOffset(years=9, months=11):
        inception = bars.index[0].date()          # no inception date from Yahoo: its prices start here
    holdings_pe = finite(profile.get("holdings_pe")) or finite(info.get("trailingPE"))
    turnover = finite(profile.get("turnover"))

    # ---- performance from the price history (dividends included)
    total = bars["AdjClose"].astype(float) if bars is not None and len(bars) else pd.Series(dtype=float)
    returns: list[EtfReturn] = []
    if len(total) > 250:
        returns.append(EtfReturn(label="Last 12 months", value=total.iloc[-1] / total.asof(total.index[-1] - pd.DateOffset(years=1)) - 1.0))
    for years in (3, 5, 10):
        value = _annualised(total, years)
        if value is not None:
            returns.append(EtfReturn(label=f"{years} years, per year", value=value))
    volatility = None
    if len(total) > 250:
        recent = total[total.index >= total.index[-1] - pd.DateOffset(years=3)]
        volatility = float(recent.pct_change().dropna().std() * math.sqrt(252))
    worst, worst_text = _worst_drop(total) if len(total) > 60 else (None, "")
    closes = bars["Close"].astype(float) if bars is not None and len(bars) else pd.Series(dtype=float)
    low52 = finite(info.get("fiftyTwoWeekLow")) or (float(closes.iloc[-252:].min()) if len(closes) else None)
    high52 = finite(info.get("fiftyTwoWeekHigh")) or (float(closes.iloc[-252:].max()) if len(closes) else None)
    trend_text = ""
    below_200 = None
    if len(closes) >= 200 and price:
        sma200 = float(closes.iloc[-200:].mean())
        below_200 = price < sma200
        off_high = price / high52 - 1.0 if high52 else None
        trend_text = (f"The price is {fmt.pct(abs(price / sma200 - 1.0), 0)} {'below' if below_200 else 'above'} its "
                      f"200-day average" + (f" and {fmt.pct(abs(off_high), 0)} below its 52-week high." if off_high is not None
                                            and off_high < -0.005 else ", at its 52-week high."))

    # ---- what it holds
    top10 = None
    shown = look_through if look_through else holdings
    if shown:
        share = sum(h.weight or 0.0 for h in shown[:10])
        top10 = share / (holdings[0].weight or 1.0) if look_through else share
    sectors = _weights(sectors_raw, SECTOR_NAMES)
    asset_rows = _weights(assets_mix, ASSET_NAMES, minimum=0.005)
    ratings = _weights(profile.get("bond_ratings") or {}, RATING_NAMES, minimum=0.005)
    holdings_note = None
    if look_through_of:
        holdings_note = (f"{symbol} puts {fmt.pct(holdings[0].weight, 0)} of its money into one other fund, "
                         f"{look_through_of}. The companies you really own are that fund's holdings, shown below.")
    elif fund_type == "portfolio":
        holdings_note = "This is an all-in-one fund: it owns other ETFs. Click one to see what it holds."
    elif not holdings and fund_type == "bond":
        holdings_note = "Yahoo does not list individual bonds for this fund; the credit ratings below show what kind it holds."
    elif not holdings:
        holdings_note = "Yahoo does not publish this fund's holdings. The fund provider's website lists them."

    checks = _checks(fund_type, currency, name, expense, assets, avg_value, holdings, look_through, top10, sectors,
                     ratings, inception, worst, worst_text, volatility, turnover, dist_yield, holdings_pe)
    factor, warning = None, None
    if fund_type == "leveraged":
        factor = leverage(name, category)
        reset = _reset_check(name, total, factor)
        at = next((i + 1 for i, c in enumerate(checks) if c.id == "structure"), len(checks))
        checks.insert(at, reset)
        what = (f"multiplies each day's move by {factor:g}" if factor and factor > 0 else
                f"moves {abs(factor):g} times the opposite way to what it follows, each day" if factor else
                "multiplies or reverses each day's move")
        warning = (f"Leveraged trading fund ({leverage_label(factor)}). It {what} and starts again the next day. "
                   "It is built for traders who hold it for hours or days. Held for months it can lose money even "
                   "when the market it follows goes up, and it can fall 50–90% in a bad year.")
    answer, tone, reason = _answer(name, fund_type, checks, expense, assets, avg_value, currency)
    timing = _timing(fund_type, mood, trend_text, below_200)

    change = (price / previous - 1.0) if price and previous else None
    return EtfReport(
        query=query, symbol=symbol, name=name, exchange=exchange_label(info.get("exchange")), currency=currency,
        family=profile.get("family") or info.get("fundFamily"), category=category, fund_type=fund_type,
        fund_type_label=TYPE_SHORT[fund_type],
        description=profile.get("description") or info.get("longBusinessSummary") or None,
        yahoo_url=yahoo_url(symbol) or "", holdings_url=(yahoo_url(symbol) or "") + "holdings/",
        price=price, change_pct=change,
        price_as_of=bars.index[-1].date() if bars is not None and len(bars) else None,
        inception=inception, assets=assets, expense_ratio=expense, distribution_yield=dist_yield, turnover=turnover,
        holdings_pe=holdings_pe, avg_daily_value=avg_value, fifty_two_week_low=low52, fifty_two_week_high=high52,
        asset_classes=asset_rows, sectors=sectors, bond_ratings=ratings, holdings=holdings, holdings_note=holdings_note,
        look_through=look_through, look_through_of=look_through_of, top10_weight=top10, returns=returns,
        volatility=volatility, worst_drop=worst, worst_drop_text=worst_text, trend_text=trend_text, checks=checks,
        answer=answer, answer_tone=tone, answer_reason=reason, timing=timing, leverage=factor, warning=warning,
        chart=_chart(symbol, currency, bars), glossary=GLOSSARY,
        notes=[f"Assets, costs and holdings are Yahoo Finance's latest figures for {symbol}; returns are worked out "
               "from the daily prices with distributions reinvested, before any tax.",
               "Past returns show what the ride has been like, not what the next years will bring."])


def _checks(fund_type: str, currency: str, name: str, expense: Optional[float], assets: Optional[float],
            avg_value: Optional[float], holdings: list[EtfHolding], look_through: list[EtfHolding],
            top10: Optional[float], sectors: list[EtfWeight], ratings: list[EtfWeight], inception: Optional[date],
            worst: Optional[float], worst_text: str, volatility: Optional[float], turnover: Optional[float],
            dist_yield: Optional[float], holdings_pe: Optional[float]) -> list[EtfCheck]:
    money = lambda v: fmt.money(v, currency)                                    # noqa: E731
    sign = fmt.currency_symbol(currency)
    checks: list[EtfCheck] = []

    # ---- cost
    if expense is not None:
        cheap_kind = fund_type in ("broad_index", "bond", "portfolio", "money_market")
        cheap, fair, dear = (0.0015, 0.0030, 0.0060) if cheap_kind else (0.0020, 0.0050, 0.0100)
        per_10k = f"about {sign}{expense * 10000:,.0f} a year on every {sign}10,000 invested"
        status, word = (("pass", "Very little") if expense <= cheap else ("pass", "Little") if expense <= fair
                        else ("warn", "On the high side") if expense <= dear else ("fail", "A lot"))
        checks.append(EtfCheck(id="cost", question="What does it cost to own?", status=status,
                               answer=f"{word} — {fmt.pct(expense, 2)} a year",
                               detail=f"The fund takes {per_10k}, whether it goes up or down. Over 20 years every 0.5% "
                                      "a year adds up to roughly a tenth of your money, so cost matters more than it looks."))
    else:
        checks.append(EtfCheck(id="cost", question="What does it cost to own?", status="info", answer="Not published",
                               detail="Yahoo has no expense ratio for this fund: check the provider's fact sheet."))

    # ---- size
    if assets is not None:
        status, word = (("pass", "Large") if assets >= 1e9 else ("pass", "Medium-sized") if assets >= 1e8
                        else ("warn", "Small") if assets >= 2.5e7 else ("fail", "Very small"))
        detail = (f"It manages {money(assets)}. "
                  + ("Funds this size are well established." if assets >= 1e8 else
                     "Small funds are sometimes closed by the provider: you get your money back, but may owe tax and "
                     "have to reinvest."))
        checks.append(EtfCheck(id="size", question="Is the fund big enough?", status=status,
                               answer=f"{word} — {money(assets)}", detail=detail))

    # ---- trading
    if avg_value is not None:
        status, word = (("pass", "Very easy") if avg_value >= 1e7 else ("pass", "Easy") if avg_value >= 1e6
                        else ("warn", "Thinly traded") if avg_value >= 1e5 else ("fail", "Hard"))
        detail = (f"About {money(avg_value)} of it changes hands on a normal day. "
                  + ("You can buy and sell close to its real value." if avg_value >= 1e6 else
                     "Use a limit order (set your price) so you do not pay too much when buying or get too little when "
                     "selling."))
        checks.append(EtfCheck(id="trading", question="Is it easy to buy and sell?", status=status,
                               answer=f"{word} — {money(avg_value)} a day", detail=detail))

    # ---- how spread out
    if fund_type == "bond" and ratings:
        junk = sum(r.weight or 0 for r in ratings if r.id in ("bb", "b", "below_b"))
        top = sum(r.weight or 0 for r in ratings if r.id in ("aaa", "aa", "a"))
        status = "warn" if junk >= 0.5 else "pass"
        checks.append(EtfCheck(id="spread", question="What kind of bonds does it hold?", status=status,
                               answer=("Mostly high-yield (riskier) bonds" if junk >= 0.5 else
                                       f"Mostly high-quality bonds — {fmt.pct(top, 0)} rated A or better"),
                               detail=("High-yield bonds pay more because the borrowers are more likely to default; "
                                       "they fall with stocks in a crisis." if junk >= 0.5 else
                                       "Bonds from governments and strong companies: the steady part of a portfolio. "
                                       "Their prices still drop when interest rates rise.")))
    elif fund_type == "portfolio":
        funds = [h for h in holdings if h.is_fund]
        checks.append(EtfCheck(id="spread", question="Is your money spread out?", status="pass",
                               answer=f"Yes — it owns {len(funds) or len(holdings)} funds",
                               detail="Each of those funds owns hundreds or thousands of companies, so one fund gives "
                                      "you a whole diversified portfolio."))
    elif top10 is not None and (look_through or holdings) and fund_type not in ("money_market", "commodity", "leveraged"):
        rows = look_through or holdings
        biggest = max((h for h in rows if not h.is_fund), key=lambda h: h.weight or 0.0, default=None)
        biggest_share = (biggest.weight or 0.0) / ((holdings[0].weight or 1.0) if look_through else 1.0) if biggest else 0.0
        if top10 >= 0.6 or biggest_share >= 0.2:
            status, answer = "warn", f"Concentrated — the 10 largest holdings are {fmt.pct(top10, 0)} of the fund"
        else:
            status, answer = "pass", f"Yes — the 10 largest holdings are {fmt.pct(top10, 0)} of the fund"
        detail = (f"The largest single holding, {biggest.name}, is {fmt.pct(biggest_share, 1)}. " if biggest else "") + \
            ("A few companies move this fund a lot." if status == "warn" else "No single company can sink it.")
        checks.append(EtfCheck(id="spread", question="Is your money spread out?", status=status, answer=answer, detail=detail))
    if sectors and fund_type in ("broad_index", "equity", "portfolio", "option_income") and (sectors[0].weight or 0) >= 0.4:
        checks.append(EtfCheck(id="sector", question="Does one industry dominate?", status="warn",
                               answer=f"{sectors[0].name} is {fmt.pct(sectors[0].weight, 0)} of the fund",
                               detail=f"If {sectors[0].name.lower()} has a bad year, so will this fund. That is the "
                                      "nature of this index, not a fault of the fund — just know it."))

    # ---- how it is built
    built = {
        "leveraged": ("fail", "No — it is built for day-trading",
                      "It multiplies (or reverses) each day's move and resets every day. Over weeks and months that "
                      "reset eats away at the value, so it can lose money even when the index it follows ends up "
                      "higher. Professionals hold these for hours or days; it is not for long-term investors."),
        "option_income": ("warn", "With a trade-off — it sells away some upside",
                          "It earns its high payout by selling options on its holdings. In strong markets it lags "
                          "behind a plain index fund, and the payout is not guaranteed. Judge it on total return "
                          "(price change plus payouts), not on the yield alone."),
        "commodity": ("warn", "With care — what it holds earns nothing",
                      "Gold, oil or crypto produce no profits, rent or interest: the price depends only on what the "
                      "next buyer will pay, which makes it swing hard. Best as a small part of a portfolio, if at all."),
        "money_market": ("pass", "Yes — as a parking place for cash",
                         "Steady and low-risk, like a savings account, but it will barely beat inflation over time."),
        "sector": ("warn", "Yes, but it is a narrow bet",
                   "It holds one industry or theme. That can beat the market or badly lag it; most investors keep "
                   "such funds to a small slice next to a broad index fund."),
    }.get(fund_type, ("pass", "Yes — it simply holds its investments",
                      "A plain fund: no borrowing, no options, no daily reset. Suitable for buying and holding."))
    checks.append(EtfCheck(id="structure", question="Is it built for long-term holding?", status=built[0],
                           answer=built[1], detail=built[2]))

    # ---- history
    if inception:
        age = (date.today() - inception).days / 365.25
        status = "pass" if age >= 5 else "info" if age >= 3 else "warn"
        checks.append(EtfCheck(id="history", question="How long has it existed?", status=status,
                               answer=f"Since {inception:%B %Y} ({age:.0f} year{'s' if round(age) != 1 else ''})",
                               detail=("A long record through good and bad markets." if age >= 5 else
                                       "A young fund: it has not been through many market storms yet, and young funds "
                                       "are closed more often.")))

    # ---- the ride
    if worst is not None or volatility is not None:
        bumpy = worst is not None and worst <= -0.5
        parts = [worst_text] if worst_text else []
        if volatility is not None:
            parts.append(f"In a typical year its price swings by about ±{fmt.pct(volatility, 0)}.")
        parts.append("Only invest money you could leave alone through a fall like that.")
        checks.append(EtfCheck(id="ride", question="How rough has the ride been?", status="warn" if bumpy else "info",
                               answer=(f"Worst fall {fmt.pct(worst, 0)} "
                                   f"{'in five years' if not inception or (date.today() - inception).days >= 5 * 365 else 'since it started'}"
                                   if worst is not None and worst < -0.02 else "Smooth"),
                               detail=" ".join(parts)))

    # ---- trading inside the fund (actively run funds only: Yahoo's turnover for index funds counts the
    # in-and-out flows of new money, which costs holders nothing)
    if turnover is not None and turnover > 1.0 and fund_type in ("equity", "sector", "option_income"):
        checks.append(EtfCheck(id="turnover", question="How much does it trade its holdings?", status="warn",
                               answer=f"A lot — {fmt.pct(turnover, 0)} of the portfolio a year",
                               detail="Heavy trading adds hidden costs and, outside a tax-sheltered account (TFSA, RRSP, "
                                      "IRA, 401k), can mean yearly tax bills on gains."))

    # ---- income
    if dist_yield is not None and dist_yield > 0.001:
        high = dist_yield >= 0.06 and fund_type not in ("bond", "money_market")
        checks.append(EtfCheck(id="income", question="What does it pay out?", status="warn" if high else "info",
                               answer=f"About {fmt.pct(dist_yield, 1)} a year",
                               detail=("A payout this high usually comes partly from options or from handing back your "
                                       "own capital; check that the price is not slowly falling." if high else
                                       f"That is about {sign}{dist_yield * 10000:,.0f} a year on every {sign}10,000, paid "
                                       "out in cash or reinvested.")))

    # ---- what the holdings cost
    if holdings_pe is not None and fund_type in ("broad_index", "equity", "portfolio", "sector", "option_income") \
            and 3.0 < holdings_pe < 200.0:
        dear = holdings_pe > 28
        checks.append(EtfCheck(id="valuation", question="Are the stocks inside expensive?",
                               status="warn" if dear else "info", answer=f"About {holdings_pe:.0f} times profits",
                               detail=(f"The companies it holds cost about {holdings_pe:.0f} times their yearly profits "
                                       "(P/E). For broad markets 15-20 is typical over the long run; higher means "
                                       "investors expect a lot of growth, which leaves less room for disappointment.")))

    # ---- currency
    if currency == "CAD" and _US_EXPOSURE.search(name):
        hedged = bool(_HEDGED.search(name))
        checks.append(EtfCheck(id="currency", question="Does the exchange rate matter?", status="info",
                               answer="It is currency-hedged" if hedged else "Yes — it owns US companies",
                               detail=("The fund uses contracts to remove most of the CAD/USD effect, which costs a "
                                       "little each year." if hedged else
                                       "It trades in Canadian dollars but owns US companies, so a stronger US dollar "
                                       "lifts its value and a weaker one lowers it. A CAD-hedged version removes that, "
                                       "for a small yearly cost.")))
    return checks


def _answer(name: str, fund_type: str, checks: list[EtfCheck], expense: Optional[float], assets: Optional[float],
            avg_value: Optional[float], currency: str) -> tuple[str, str, str]:
    by_id = {c.id: c for c in checks}
    core = [by_id[k] for k in ("cost", "size", "trading", "spread", "structure", "history") if k in by_id]
    fails = [c for c in core if c.status == "fail"]
    warns = [c for c in core if c.status == "warn"]
    facts = []
    if expense is not None:
        facts.append(f"costs {fmt.pct(expense, 2)} a year")
    if assets is not None:
        facts.append(f"manages {fmt.money(assets, currency)}")
    if avg_value is not None:
        facts.append("trades easily" if avg_value >= 1e6 else "trades thinly")
    reason = f"{name} is {TYPE_LABELS[fund_type]}." + (f" It {', '.join(facts[:-1]) + ' and ' + facts[-1] if len(facts) > 1 else facts[0]}." if facts else "")
    if by_id.get("structure") and by_id["structure"].status == "fail":
        return ("Not for long-term investors", "negative",
                reason + " It is built for short-term trading: holding it for months can lose money even when the market rises.")
    if fails:
        return ("Use with care", "negative", reason + " Problem: " + "; ".join(f"{c.question.lower()} {c.answer.lower()}" for c in fails) + ".")
    if len(warns) >= 2:
        return ("Reasonable, with points to watch", "neutral",
                reason + " Watch: " + "; ".join(c.answer[0].lower() + c.answer[1:] for c in warns) + ".")
    if warns:
        good = {"sector": "A sound fund, but a narrow bet", "option_income": "A sound fund, with a trade-off",
                "commodity": "Sound, but a speculative holding"}.get(fund_type, "A sound fund, with one point to watch")
        return (good, "neutral" if fund_type in ("sector", "commodity") else "positive",
                reason + " Watch: " + warns[0].answer[0].lower() + warns[0].answer[1:] + ".")
    return ({"broad_index": "A solid, low-cost core holding", "portfolio": "A simple all-in-one holding",
             "bond": "A sound, low-cost bond fund", "money_market": "A sound place to park cash"}
            .get(fund_type, "A sound fund for what it does"), "positive", reason)


def _timing(fund_type: str, mood: Optional[MarketMood], trend_text: str, below_200: Optional[bool]) -> str:
    parts = []
    if mood is not None and mood.score is not None:
        parts.append(f"The US market mood today is {mood.label.lower()} ({mood.score:.0f} out of 100).")
    if trend_text:
        parts.append(trend_text)
    if fund_type == "leveraged":
        parts.append("For a fund like this, timing is everything — one more reason it does not suit beginners.")
    elif fund_type in ("broad_index", "portfolio", "bond", "equity", "option_income", "sector"):
        parts.append("For a fund you plan to hold for years, investing a fixed amount every month (dollar-cost "
                     "averaging) matters far more than picking the day.")
        if mood is not None and mood.label in ("Fear", "Extreme fear"):
            parts.append("Fearful markets have usually been better times to add than euphoric ones — but they can get "
                         "worse before they get better, so spread it out.")
        elif mood is not None and mood.label in ("Greed", "Extreme greed"):
            parts.append("With the market in a greedy mood, avoid putting a large lump sum in at once.")
    return " ".join(parts)


GLOSSARY = [
    PlainTerm(term="ETF", meaning="Exchange-traded fund: one share that owns a basket of investments, bought and sold "
                                  "on the stock exchange like a single stock."),
    PlainTerm(term="Index fund", meaning="A fund that simply copies a list of companies (such as the S&P 500) instead "
                                         "of paying a manager to pick them. Usually cheap."),
    PlainTerm(term="Expense ratio (MER)", meaning="What the fund charges each year, as a share of your money. 0.10% "
                                                  "means $10 a year on $10,000."),
    PlainTerm(term="Net assets", meaning="How much money the fund manages in total."),
    PlainTerm(term="Distribution yield", meaning="The cash the fund paid out over a year, as a share of its price."),
    PlainTerm(term="Look-through", meaning="When a fund owns another fund, the companies you really own are that "
                                           "other fund's holdings."),
    PlainTerm(term="Worst fall (drawdown)", meaning="How far the price dropped from a high before recovering."),
    PlainTerm(term="Volatility", meaning="How much the price usually swings in a year. Higher means a bumpier ride."),
    PlainTerm(term="Dollar-cost averaging", meaning="Investing the same amount on a schedule (say monthly), so you buy "
                                                    "more when prices are low and less when they are high."),
    PlainTerm(term="Currency hedging", meaning="Contracts that remove the effect of exchange-rate moves, for a small cost."),
    PlainTerm(term="Leveraged ETF", meaning="A fund that tries to deliver 2x or 3x (or the opposite of) one day's move. "
                                            "Made for short-term traders."),
    PlainTerm(term="P/E", meaning="Price divided by a year's profit: how many years of today's profit you pay for."),
    PlainTerm(term="Market mood", meaning="Our fear-and-greed meter from 0 (extreme fear) to 100 (extreme greed), "
                                          "built from seven market readings."),
]


# ------------------------------------------------------------------------------------------- fetch
def analyze_etf(symbol: str, provider, query: str = "", progress: Optional[ProgressFn] = None,
                mood: Optional[MarketMood] = None) -> EtfReport:
    """Fetch everything for ``symbol`` and build the report. Raises ``ScanFailure``."""
    tick = progress or (lambda *_: None)
    tick("data", f"{symbol} is an ETF — loading what it holds and what it costs…", 20)
    try:
        info = provider.info(symbol)
    except Exception as exc:  # noqa: BLE001
        raise ScanFailure("data_unavailable", f"Could not load {symbol} from Yahoo Finance ({type(exc).__name__}).",
                          query) from exc
    exchange = info.get("exchange")
    if exchange not in C.US_MAJOR and exchange not in C.CA_MAJOR and exchange not in C.US_OTC:
        raise ScanFailure("unsupported_market", f"{symbol} trades on {exchange_label(exchange)}. Only US and Canadian "
                          "listings are supported.", query)
    try:
        profile = provider.fund_profile(symbol)
    except Exception:  # noqa: BLE001 - holdings are optional; the checks say what is missing
        profile = {}
    try:
        bars = provider.bars(symbol)
    except Exception:  # noqa: BLE001
        bars = pd.DataFrame()
    tick("peers", "Looking through to the companies it owns…", 55)
    parent = None
    top = (profile.get("top_holdings") or [None])[0]
    if top and (finite(top.get("weight")) or 0) >= 0.5 and top.get("symbol") and _is_fund(str(top.get("name")), top.get("symbol")):
        try:
            parent = (top["symbol"], provider.fund_profile(top["symbol"]))
        except Exception:  # noqa: BLE001
            parent = None
    tick("market", "Reading the market mood…", 80)
    if mood is None:
        from nrscanner.market_mood import load_mood
        mood = load_mood(provider)
    tick("verdict", "Running the investor checks…", 95)
    return build_report(symbol, query or symbol, info, profile, bars, parent, mood)
