"""Company card, risk overlay and market regime — the context around the fundamental score.

Risk is scored separately from quality on purpose: a wonderful business can still be a violent stock.
``risk_score`` runs 0-100 with HIGHER = RISKIER; each metric shows a "safety" sub-score (100 - risk
points) so that green still means good everywhere in the UI.
"""

from __future__ import annotations

import math
from zoneinfo import ZoneInfo
from typing import Optional

import numpy as np
import pandas as pd

from nrscanner import fmt
from nrscanner.core import Curve, curve_score, weighted_score
from nrscanner.datatypes import CompanyData, MarketContext, finite
from nrscanner.facts import Facts
from nrscanner.models import CompanyCard, Flag, MarketBenchmark, MarketSummary, Metric, RiskReport

TRADING_DAYS = 252

# value -> RISK points (0 = no risk, 100 = extreme)
RISK_CURVES: dict[str, Curve] = {
    "volatility":        [(0.15, 8), (0.25, 28), (0.35, 48), (0.50, 68), (0.70, 86), (1.00, 100)],
    "downside_deviation": [(0.10, 8), (0.18, 32), (0.28, 58), (0.40, 80), (0.60, 100)],
    "max_drawdown":      [(0.15, 8), (0.25, 28), (0.40, 54), (0.55, 74), (0.75, 95)],
    "beta":              [(0.5, 12), (0.8, 28), (1.0, 40), (1.3, 56), (1.7, 74), (2.5, 95)],
    "liquidity":         [(0.5e6, 96), (2e6, 76), (10e6, 50), (50e6, 26), (250e6, 8)],        # avg $ volume (USD)
    "size":              [(0.3e9, 92), (2e9, 66), (10e9, 45), (50e9, 28), (200e9, 14)],       # market cap (USD)
    "leverage":          [(0.0, 8), (1.5, 28), (3.0, 54), (5.0, 80), (7.0, 96)],              # net debt / EBITDA
    "leverage_capital_heavy": [(3.0, 15), (5.0, 40), (6.5, 62), (8.0, 84), (10.0, 98)],
    "bank_cushion":      [(0.04, 85), (0.06, 55), (0.08, 35), (0.10, 20), (0.13, 8)],         # equity / assets
    "short_interest":    [(0.02, 12), (0.05, 34), (0.10, 60), (0.20, 86), (0.35, 100)],
    "implied_move":      [(0.04, 12), (0.08, 38), (0.12, 60), (0.18, 80), (0.25, 96)],        # 30-day option-implied move
    "target_dispersion": [(0.20, 12), (0.40, 38), (0.70, 64), (1.20, 92)],                    # (high - low) / mean target
}
WEIGHTS = {"volatility": 3.0, "downside_deviation": 1.0, "max_drawdown": 2.0, "beta": 1.5, "liquidity": 1.5,
           "size": 1.0, "leverage": 1.5, "short_interest": 0.75, "event": 1.0, "implied_move": 1.0,
           "target_dispersion": 0.5}
LABELS = [(25, "Low"), (45, "Moderate"), (60, "Elevated"), (78, "High"), (101, "Extreme")]
SIZING = {"Low": 1.0, "Moderate": 1.0, "Elevated": 0.75, "High": 0.5, "Extreme": 0.33}


def usd_rate(currency: str, market: MarketContext) -> Optional[float]:
    """Multiply an amount in ``currency`` by this to get USD (None if unknown)."""
    if currency == "USD":
        return 1.0
    if currency == "CAD" and market.usdcad:
        return 1.0 / market.usdcad
    return None


# ================================================================================================ card
def build_card(company: CompanyData, facts: Facts, market: MarketContext, *, is_target: bool = False,
               peer_reason: Optional[str] = None) -> CompanyCard:
    profile, info = company.profile, company.info_num
    price = company.price
    previous = info("regularMarketPreviousClose") or info("previousClose")
    if previous is None and len(company.prices) >= 2:
        previous = finite(company.prices["Close"].iloc[-2])
    volume = info("averageVolume") or info("averageDailyVolume3Month")
    if volume is None and len(company.prices) >= 20:
        volume = float(company.prices["Volume"].tail(63).mean())
    cap = company.market_cap
    rate = usd_rate(profile.currency, market)
    extended = company.extended_quote
    extended_time = None
    if extended is not None:
        try:
            local = extended.time.astimezone(ZoneInfo(str(company.info.get("exchangeTimezoneName") or "America/New_York")))
            hour = local.hour % 12 or 12
            extended_time = (f"{local:%b} {local.day}, {hour}:{local:%M} {'AM' if local.hour < 12 else 'PM'} "
                             f"{company.info.get('exchangeTimezoneShortName') or 'ET'}")
        except Exception:  # noqa: BLE001 - unknown zone: show UTC
            extended_time = f"{extended.time:%b %d, %H:%M} UTC"
    return CompanyCard(
        symbol=company.symbol, name=profile.name, exchange=profile.exchange, exchange_name=profile.exchange_name,
        market=profile.market, country=profile.country, currency=profile.currency,
        financial_currency=profile.financial_currency, sector=profile.sector, industry=profile.industry,
        summary=profile.summary, website=profile.website, employees=profile.employees, price=price,
        previous_close=previous, change_pct=(price / previous - 1.0) if price and previous else None,
        extended_price=extended.price if extended else None,
        extended_change_pct=extended.change_pct if extended else None,
        extended_session=extended.label if extended else None, extended_time=extended_time,
        market_cap=cap, market_cap_usd=cap * rate if cap and rate else None,
        fifty_two_week_low=info("fiftyTwoWeekLow"), fifty_two_week_high=info("fiftyTwoWeekHigh"),
        avg_volume=volume, avg_dollar_volume=volume * price if volume and price else None, beta=info("beta"),
        dividend_yield=facts.get("dividend_yield"), next_earnings_date=company.next_earnings_date,
        last_earnings_date=company.last_earnings_date,
        price_as_of=str(company.prices.index[-1].date()) if len(company.prices) else None,
        is_target=is_target, peer_reason=peer_reason)


# ================================================================================================ risk
def price_risk_stats(prices: pd.DataFrame) -> dict[str, Optional[float]]:
    """Annualised volatility and downside deviation (1 year), maximum drawdown (3 years), current drawdown."""
    out: dict[str, Optional[float]] = {"volatility": None, "downside_deviation": None, "max_drawdown": None,
                                       "current_drawdown": None, "return_1y": None}
    if len(prices) < 60:
        return out
    close = prices["AdjClose"].astype(float)
    returns = np.log(close / close.shift(1)).dropna().tail(TRADING_DAYS)
    if len(returns) >= 40:
        out["volatility"] = float(returns.std(ddof=1) * math.sqrt(TRADING_DAYS))
        negative = returns[returns < 0]
        if len(negative) >= 10:
            out["downside_deviation"] = float(math.sqrt((negative ** 2).sum() / len(returns)) * math.sqrt(TRADING_DAYS))
    window = prices["Close"].astype(float).tail(TRADING_DAYS * 3)
    peak = window.cummax()
    out["max_drawdown"] = float(-(window / peak - 1.0).min())
    year = prices["Close"].astype(float).tail(TRADING_DAYS)
    out["current_drawdown"] = float(-(year.iloc[-1] / year.max() - 1.0))
    if len(close) > TRADING_DAYS:
        out["return_1y"] = float(close.iloc[-1] / close.iloc[-TRADING_DAYS - 1] - 1.0)
    return out


def assess_risk(company: CompanyData, facts: Facts, market: MarketContext) -> RiskReport:
    stats = price_risk_stats(company.prices)
    price = company.price
    rate = usd_rate(company.profile.currency, market)
    volume = company.info_num("averageVolume")
    dollar_volume = volume * price * rate if volume and price and rate else None
    cap_usd = company.market_cap * rate if company.market_cap and rate else None
    template = facts.template
    metrics: list[Metric] = []
    scored: list[tuple[Optional[float], float]] = []
    flags: list[Flag] = []

    def add(mid: str, name: str, value: Optional[float], unit: str, curve: Optional[str], weight_key: str,
            formula: str, period: Optional[str] = None, points: Optional[float] = None,
            reason: Optional[str] = None, currency: Optional[str] = None) -> Optional[float]:
        risk_points = points if points is not None else (curve_score(value, RISK_CURVES[curve]) if curve else None)
        weight = WEIGHTS[weight_key]
        scored.append((risk_points, weight))
        safety = None if risk_points is None else 100.0 - risk_points
        word = None
        if risk_points is not None:
            word = ("Low risk" if risk_points < 25 else "Moderate risk" if risk_points < 45 else "Elevated risk"
                    if risk_points < 60 else "High risk" if risk_points < 78 else "Extreme risk")
        metrics.append(Metric(id=mid, name=name, value=value, display=fmt.by_unit(value, unit, currency), unit=unit,
                              period=period, formula=formula, score=safety, weight=weight,
                              interpretation=f"{word}." if word else None, reason=reason if value is None else None,
                              tone=None if safety is None else ("positive" if safety >= 70 else "negative" if safety < 40 else "neutral"),
                              context={} if risk_points is None else {"risk_points": round(risk_points, 1)}))
        return risk_points

    short = "less than 60 days of price history"
    add("volatility", "Volatility (annualised)", stats["volatility"], "pct", "volatility", "volatility",
        "Standard deviation of daily returns over the last year × √252", "1 year", reason=short)
    add("downside_deviation", "Downside deviation", stats["downside_deviation"], "pct", "downside_deviation",
        "downside_deviation", "Volatility of the losing days only, annualised", "1 year", reason=short)
    add("max_drawdown", "Maximum drawdown", stats["max_drawdown"], "pct", "max_drawdown", "max_drawdown",
        "Largest peak-to-trough fall in the last three years", "3 years", reason=short)
    add("beta", "Beta", company.info_num("beta"), "ratio", "beta", "beta",
        "Sensitivity to the market (5-year monthly)", "5 years", reason="not reported")
    add("liquidity", "Average daily value traded (USD)", dollar_volume, "money", "liquidity", "liquidity",
        "Average daily volume × price, in US dollars", "3 months", reason="volume not reported", currency="USD")
    add("size", "Market capitalisation (USD)", cap_usd, "money", "size", "size",
        "Smaller companies are more fragile and less followed", "latest", reason="not available", currency="USD")
    if template in ("bank", "insurer"):
        add("leverage", "Equity / assets", facts.get("equity_to_assets"), "pct", "bank_cushion", "leverage",
            "Balance-sheet cushion: common equity / total assets", reason="not reported")
    else:
        leverage = facts.fact("net_debt_to_ebitda")
        distressed = leverage.value is None and leverage.context.get("score_override") == 0.0
        add("leverage", "Net debt / EBITDA", leverage.value, "x",
            "leverage_capital_heavy" if template in ("utility", "reit") else "leverage", "leverage",
            "Debt burden relative to earnings power", points=100.0 if distressed else None,
            reason=leverage.reason)
    add("short_interest", "Short interest (% of float)", facts.get("short_interest"), "pct", "short_interest",
        "short_interest", "Shares sold short / float", "latest", reason="not reported for this listing")
    days = facts.get("days_to_earnings")
    event_points = None if days is None else (85.0 if days <= 5 else 65.0 if days <= 10 else 40.0 if days <= 21 else 15.0)
    add("days_to_earnings", "Days to next earnings", days, "days", None, "event",
        "Earnings reports are the largest scheduled price shocks", points=event_points, reason="date not announced")
    implied = company.options.implied_move_pct if company.options else None
    add("implied_move", "Option-implied move", implied, "pct", "implied_move", "implied_move",
        "At-the-money straddle price / share price: the move the options market expects",
        f"to {company.options.expiry}" if company.options else None, reason="no listed options data")
    targets = company.price_targets or {}
    high, low, mean_target = finite(targets.get("high")), finite(targets.get("low")), finite(targets.get("mean"))
    dispersion = (high - low) / mean_target if high and low and mean_target else None
    add("target_dispersion", "Analyst target dispersion", dispersion, "pct", "target_dispersion", "target_dispersion",
        "(Highest - lowest price target) / mean target: how much analysts disagree", "latest",
        reason="fewer than 3 analysts")

    score, coverage = weighted_score(scored)
    label = "Not rated"
    if score is not None and coverage >= 0.4:
        label = next(text for ceiling, text in LABELS if score < ceiling)
    else:
        score = None

    if days is not None and 0 <= days <= 7:
        flags.append(Flag(code="earnings_soon", severity="warning", title="Earnings within a week",
                          message="A new position would be exposed to the earnings gap in both directions.",
                          evidence=f"{int(days)} day{'s' if days != 1 else ''} to the report"))
    if dollar_volume is not None and dollar_volume < 1e6:
        flags.append(Flag(code="illiquid", severity="warning", title="Thinly traded",
                          message="Low daily turnover: wide spreads and difficulty exiting in size.",
                          evidence=f"{fmt.money(dollar_volume, 'USD')} traded per day"))
    if stats["volatility"] is not None and stats["volatility"] > 0.70:
        flags.append(Flag(code="extreme_volatility", severity="warning", title="Extreme volatility",
                          message="Daily swings are large enough that ordinary stop distances will be hit by noise.",
                          evidence=f"{stats['volatility'] * 100:.0f}% annualised"))
    if not company.same_currency:
        flags.append(Flag(code="currency", severity="info", title="Currency exposure",
                          message=f"The shares trade in {company.profile.currency} but the business reports in "
                                  f"{company.profile.financial_currency}: the exchange rate moves the share price too.",
                          evidence=f"1 {company.profile.financial_currency} = "
                                   f"{company.fx_fin_to_trade:.4f} {company.profile.currency}" if company.fx_fin_to_trade else None))

    worst = sorted((m for m in metrics if m.context.get("risk_points") is not None),
                   key=lambda m: -m.context["risk_points"] * m.weight)[:2]
    summary = (f"{label} risk (score {score:.0f}/100, higher is riskier)."
               + (" Main drivers: " + ", ".join(f"{m.name.lower()} {m.display}" for m in worst) + "." if worst else "")
               ) if score is not None else "Too little price history to rate the risk."
    return RiskReport(risk_score=None if score is None else round(score, 1), label=label, summary=summary,
                      metrics=metrics, flags=flags, sizing_multiplier=SIZING.get(label))


# ============================================================================================== market
BENCHMARK_NAMES = {"^GSPC": "S&P 500", "^GSPTSE": "S&P/TSX Composite"}
REGIME_LABELS = {"risk_on": "Risk-on", "neutral": "Neutral", "cautious": "Cautious", "risk_off": "Risk-off"}
REGIME_SIZING = {"risk_on": 1.0, "neutral": 1.0, "cautious": 0.75, "risk_off": 0.5}


def _benchmark(market_code: str, symbol: str, frame: Optional[pd.DataFrame]) -> Optional[MarketBenchmark]:
    if frame is None or len(frame) < 220:
        return None
    close = frame["Close"].astype(float)
    last = float(close.iloc[-1])
    sma50, sma200 = float(close.tail(50).mean()), float(close.tail(200).mean())
    if last > sma200 and sma50 > sma200:
        trend = "uptrend"
    elif last < sma200 and sma50 < sma200:
        trend = "downtrend"
    else:
        trend = "sideways"

    def change(bars: int) -> Optional[float]:
        return float(last / close.iloc[-bars - 1] - 1.0) if len(close) > bars else None

    return MarketBenchmark(market=market_code, symbol=symbol, name=BENCHMARK_NAMES.get(symbol, symbol), last=last,
                           trend=trend, above_200d=last > sma200, return_1m=change(21), return_3m=change(63),
                           return_1y=change(TRADING_DAYS), drawdown=float(last / close.tail(TRADING_DAYS).max() - 1.0))


def summarize_market(market: MarketContext) -> MarketSummary:
    benchmarks = [b for b in (_benchmark(code, symbol, market.series.get(symbol))
                              for code, symbol in market.benchmark_symbol.items()) if b is not None]
    us = next((b for b in benchmarks if b.market == "US"), None)
    vix = market.vix
    vix_label = None if vix is None else ("calm" if vix < 14 else "normal" if vix < 20 else "elevated" if vix < 28 else "stressed")
    points = 0
    if us is not None:
        points += {"uptrend": 2, "sideways": 0, "downtrend": -2}[us.trend or "sideways"]
        if us.drawdown is not None and us.drawdown < -0.10:
            points -= 1
    if vix_label:
        points += {"calm": 1, "normal": 0, "elevated": -1, "stressed": -2}[vix_label]
    if us is None and vix is None:
        regime = "unknown"
    else:
        regime = "risk_on" if points >= 2 else "neutral" if points >= 0 else "cautious" if points >= -2 else "risk_off"
    notes: list[str] = []
    for benchmark in benchmarks:
        notes.append(f"{benchmark.name}: {benchmark.trend}, {'above' if benchmark.above_200d else 'below'} its 200-day "
                     f"average, {fmt.pct(benchmark.return_3m, signed=True)} over 3 months, "
                     f"{fmt.pct(benchmark.drawdown)} from its 52-week high.")
    if vix is not None:
        notes.append(f"VIX {vix:.1f} ({vix_label}): {'option markets are relaxed' if vix < 20 else 'investors are paying up for protection'}.")
    tnx = market.series.get("^TNX")
    if market.risk_free_us is not None:
        move = ""
        if tnx is not None and len(tnx) > 63:
            delta = float(tnx["Close"].iloc[-1] - tnx["Close"].iloc[-64])
            move = f", {'up' if delta >= 0 else 'down'} {abs(delta):.2f} points in 3 months"
        notes.append(f"US 10-year yield {market.risk_free_us * 100:.2f}%{move}"
                     + (f"; Canada 10-year {market.risk_free_ca * 100:.2f}%." if market.risk_free_ca is not None else "."))
    sizing = REGIME_SIZING.get(regime, 1.0)
    summary = {
        "risk_on": "The broad market is in an uptrend with contained volatility: conditions favour taking new positions.",
        "neutral": "The market backdrop is mixed: fine for selective entries at planned levels.",
        "cautious": "The market backdrop is weak or nervous: position sizes are reduced by a quarter.",
        "risk_off": "The market is in a downtrend with stressed volatility: new long positions are sized at half.",
        "unknown": "Market data was unavailable, so no regime adjustment is applied.",
    }[regime]
    tone = "positive" if regime == "risk_on" else "negative" if regime in ("cautious", "risk_off") else "neutral"
    return MarketSummary(regime=regime, regime_label=REGIME_LABELS.get(regime, "Unknown"), tone=tone, summary=summary,
                         benchmarks=benchmarks, vix=vix, vix_label=vix_label, risk_free_us=market.risk_free_us,
                         risk_free_ca=market.risk_free_ca, usdcad=market.usdcad, sizing_multiplier=sizing, notes=notes)
