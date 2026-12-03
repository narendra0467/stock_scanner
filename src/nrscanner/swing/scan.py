"""The swing scan: every stock with a tradable 2x fund and where it stands today, the dip setups to buy, and
what past trades say.

    scan, data = run_swing_scan(provider, progress=...)      (network: ~450 daily price histories, ~2 minutes
                                                              the first time each trading day)
    test_plan(data, plan, symbol="NVDA")                     any exit plan against every past setup

Signals are decided on the last COMPLETE trading day's close; the plan buys at the next open.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Optional

import numpy as np
import pandas as pd

from nrscanner import fmt
from nrscanner.datatypes import finite
from nrscanner.models import (SwingAccount, SwingFund, SwingPlan, SwingPlanResult, SwingPlanTest, SwingRow, SwingScan,
                              SwingStats)
from nrscanner.swing import core
from nrscanner.swing import funds as fund_names
from nrscanner.swing.core import Panel, Plan

log = logging.getLogger("nrscanner.swing")

UNIVERSE_SIZE = 450                 # the largest US companies by market value
MIN_CAP = 10e9
HISTORY_START = "2010-01-01"
INDEX = "SPY"
EARNINGS_DAYS = 14
RANDOM_SEEDS = (1, 2, 3)
THIN_VOLUME = 2e6                   # dollars a day: below this a fund costs more to trade than the test assumed
UNIVERSE_TEXT = f"the {UNIVERSE_SIZE} largest US companies"
OUTSIDE_MONTHS = 30                 # of prices for a stock outside the tested list: enough for its 200-day average
STATUS_ORDER = {"buy": 0, "strong": 1, "uptrend": 2, "weak": 3}

Progress = Callable[[str, float], None]


@dataclass
class SwingData:
    """What the plan tester needs after a scan: kept in memory by the API."""

    panel: Panel
    index: pd.Series                 # the S&P 500 fund's daily closes
    companies: dict[str, dict[str, Any]]
    session: str


def plan_model(plan: Plan) -> SwingPlan:
    return SwingPlan(target=plan.target, stop=plan.stop, days=plan.days, bounce=plan.bounce, label=plan.label)


def stats_model(found: dict[str, Any]) -> SwingStats:
    return SwingStats(**{k: v for k, v in found.items() if k in SwingStats.model_fields})


# ---------------------------------------------------------------------------------------------- data
def load_data(provider: Any, *, progress: Optional[Progress] = None, now: Optional[datetime] = None) -> SwingData:
    def tick(label: str, pct: float) -> None:
        if progress:
            try:
                progress(label, pct)
            except Exception:  # noqa: BLE001
                pass

    tick("Listing the largest US companies…", 2)
    rows = [r for r in provider.universe("us", MIN_CAP) if r.get("market_cap")]
    rows.sort(key=lambda r: -float(r["market_cap"]))
    rows = rows[:UNIVERSE_SIZE]
    if not rows:
        raise RuntimeError("Yahoo Finance's screener returned no companies. Try again in a few minutes.")
    companies = {r["symbol"]: r for r in rows}
    tick(f"Loading daily prices for {len(rows)} companies…", 5)
    frames = provider.daily_many(list(companies) + [INDEX], start=HISTORY_START, tag="swing", now=now,
                                 progress=lambda done, total: tick(f"Loading daily prices: {done} of {total}…",
                                                                   5 + 60 * done / max(total, 1)))
    index_frame = frames.pop(INDEX, None)
    frames = {s: f for s, f in frames.items() if len(f) >= 260}
    if len(frames) < 20:
        raise RuntimeError("Yahoo Finance returned too few price histories. Try again in a few minutes.")
    tick("Measuring momentum and dips…", 68)
    calendar = index_frame.index if index_frame is not None and len(index_frame) else None
    panel = core.build_panel(frames, dates=calendar, consume=True)      # frees the raw bars as it goes
    index = index_frame["Close"].astype(float) if calendar is not None else pd.Series(dtype=float)
    return SwingData(panel=panel, index=index, companies=companies, session=str(panel.dates[-1].date()))


# ---------------------------------------------------------------------------------------------- evidence
def whole_pct(value: float) -> str:
    """A whole percent without a stray minus on zero: -0.004 -> "0%"."""
    return f"{int(round(value * 100)) + 0}%"


def yearly(low: float, high: float) -> str:
    """'grew 5% to 7% a year' / 'lost 2% to 4% a year' / 'made between -1% and 2% a year'."""
    a, b = int(round(low * 100)), int(round(high * 100))
    if a >= 0:
        return f"grew {a}% a year" if a == b else f"grew {a}% to {b}% a year"
    if b <= 0:
        return f"lost {-b}% a year" if a == b else f"lost {-b}% to {-a}% a year"
    return f"made between −{-a}% and {b}% a year"


def account_model(data: SwingData, plan: Plan, trigger: str = "dip") -> SwingAccount:
    panel = data.panel
    curves = [core.account(panel, plan, trigger=trigger, pick="momentum")]
    curves += [core.account(panel, plan, trigger=trigger, pick="random", seed=seed) for seed in RANDOM_SEEDS]
    whole = [core.curve_stats(c) for c in curves]
    since = [core.curve_stats(c, core.SPLIT) for c in curves]
    if not whole[0]:
        return SwingAccount(text="Not enough history to follow a small account.")

    def pair(stats: list[dict]) -> tuple[Optional[float], Optional[float]]:
        if not stats[0]:
            return None, None
        a = stats[0]["per_year"]
        rest = [s["per_year"] for s in stats[1:] if s]
        b = float(np.mean(rest)) if rest else a
        return min(a, b), max(a, b)

    low, high = pair(whole)
    since_low, since_high = pair(since)
    start = whole[0]["from"]
    index = data.index.loc[start:] if len(data.index) else data.index
    idx, idx_since = core.curve_stats(index), core.curve_stats(index, core.SPLIT)
    out = SwingAccount(low=low, high=high, deepest_fall=min(s["deepest_fall"] for s in whole if s),
                       since_low=since_low, since_high=since_high,
                       trades_per_year=curves[0].attrs.get("trades", 0) / max(whole[0]["years"], 0.1),
                       index_per_year=idx.get("per_year"), index_deepest_fall=idx.get("deepest_fall"),
                       index_since=idx_since.get("per_year"), from_date=start)
    text = (f"A small account taking these trades (up to {core.SLOTS} positions of {fmt.pct(core.STAKE, 0)} each, about "
            f"{out.trades_per_year:.0f} trades a year) {yearly(low, high)} since {start[:4]}, and at its worst was down "
            f"{whole_pct(abs(out.deepest_fall))} from its high.")
    if out.index_per_year is not None:
        text += f" Simply holding the S&P 500 grew {whole_pct(out.index_per_year)} a year."
    if since_low is not None and out.index_since is not None:
        text += (f" Since {core.SPLIT[:4]} the account {yearly(since_low, since_high)}, against "
                 f"{whole_pct(out.index_since)} a year for the S&P 500.")
    out.text = text
    return out


def verdict_of(stats: dict[str, Any]) -> str:
    avg, late, base = stats.get("avg"), stats.get("late_avg"), stats.get("any_day_avg")
    if not stats.get("trades") or avg is None:
        return ""
    edge = avg - (base or 0.0)
    if avg >= 0.005 and (late is None or late >= 0.003) and edge > 0:
        return "works"
    return "weak" if avg > 0 and edge > 0 else "fails"


def describe(stats: dict[str, Any], plan: Plan) -> str:
    if not stats.get("trades"):
        return "No past trades to judge this plan by."
    text = (f"{stats['trades']:,} past trades since {stats['first'][:4]}: {fmt.pct(stats['win_rate'], 0)} made money, "
            f"{fmt.pct(stats['avg'], 1, signed=True)} on average")
    if stats.get("avg_win") is not None and stats.get("avg_loss") is not None:
        text += (f" (a winner {fmt.pct(stats['avg_win'], 1, signed=True)}, a loser "
                 f"{fmt.pct(stats['avg_loss'], 1, signed=True)}, the worst {fmt.pct(stats['worst'], 0, signed=True)})")
    text += "."
    if plan.stop is not None and stats.get("stopped") is not None:
        text += f" The stop was hit in {fmt.pct(stats['stopped'], 0)} of them."
    if stats.get("late_avg") is not None and stats.get("late_trades"):
        text += f" Since {core.SPLIT[:4]}: {fmt.pct(stats['late_avg'], 1, signed=True)} on average."
    return text


EVIDENCE = (
    ("dip_tested", "Buy a dip, sell on the first bounce, −20% safety stop", "dip", core.TESTED, True),
    ("dip_no_stop", "Buy a dip, sell on the first bounce, no stop", "dip", Plan(None, None, core.MAX_DAYS, True), False),
    ("dip_quick", "Buy a dip, +10% target / −5% stop", "dip", core.QUICK, True),
    ("dip_tight", "Buy a dip, +5% target / −3% stop", "dip", core.TIGHT, False),
    ("breakout_quick", "Buy a new 20-day high, +10% target / −5% stop", "breakout", core.QUICK, False),
    ("breakout_tight", "Buy a new 20-day high, +5% target / −3% stop", "breakout", core.TIGHT, False),
)


def evidence(data: SwingData) -> list[SwingPlanResult]:
    out = []
    for key, title, trigger, plan, with_account in EVIDENCE:
        stats = core.evaluate(data.panel, plan, trigger)
        out.append(SwingPlanResult(id=key, title=title, entry=trigger, plan=plan_model(plan), stats=stats_model(stats),
                                   account=account_model(data, plan, trigger) if with_account else None,
                                   verdict=verdict_of(stats), text=describe(stats, plan)))
    return out


def test_plan(data: SwingData, plan: Plan, symbol: Optional[str] = None) -> SwingPlanTest:
    """An exit plan of the user's choosing on every past dip, beside the tested plan."""
    panel = data.panel
    stats, tested = core.evaluate(panel, plan), core.evaluate(panel, core.TESTED)
    out = SwingPlanTest(plan=plan_model(plan), market=stats_model(stats), breakout=stats_model(core.evaluate(panel, plan, "breakout")),
                        account=account_model(data, plan), tested_plan=plan_model(core.TESTED), tested=stats_model(tested),
                        verdict=verdict_of(stats))
    verdict_text = {"works": "On past dips this plan made money and beat buying on any momentum day.",
                    "weak": "On past dips this plan made a little, with not much to spare after costs.",
                    "fails": "On past dips this plan did not pay."}.get(out.verdict, "")
    out.text = " ".join(part for part in (verdict_text, describe(stats, plan)) if part)
    if plan.stop is not None and stats.get("stopped", 0) >= 0.4:
        out.notes.append(f"The stop is inside a normal day's movement for a 2x position: it was hit in "
                         f"{fmt.pct(stats['stopped'], 0)} of the trades.")
    if stats.get("trades") and tested.get("trades") and stats["avg"] < tested["avg"]:
        out.notes.append(f"The tested plan ({core.TESTED.label}) averaged {fmt.pct(tested['avg'], 1, signed=True)} "
                         f"on the same dips.")
    if symbol:
        ticker = symbol.strip().upper()
        if ticker in panel.index:
            out.symbol = ticker
            out.symbol_stats = stats_model(core.evaluate_symbol(panel, ticker, plan))
            out.symbol_tested = stats_model(core.evaluate_symbol(panel, ticker, core.TESTED))
            if out.symbol_stats.trades < 20:
                out.notes.append(f"{ticker} has only {out.symbol_stats.trades} past dips as a momentum stock: too few to "
                                 "trust on their own. Read the all-stocks line first.")
        else:
            out.notes.append(f"{ticker} is not among {UNIVERSE_TEXT}, so only the all-stocks result is shown.")
    return out


# ---------------------------------------------------------------------------------------------- today's list
def _earnings(info: Optional[dict[str, Any]]) -> Optional[date]:
    for key in ("earningsTimestampStart", "earningsTimestamp"):
        stamp = finite((info or {}).get(key))
        if stamp:
            try:
                return datetime.fromtimestamp(stamp, tz=timezone.utc).date()
            except (OverflowError, OSError, ValueError):
                continue
    return None


def _listed_funds(provider: Any, companies: dict[str, dict[str, Any]],
                  errors: list[str]) -> Optional[dict[str, tuple[SwingFund, list[str]]]]:
    """{stock: (its most traded 2x fund, the others' tickers)} for every single-stock 2x fund in Yahoo's fund
    screener. None when the screener does not answer: the caller then looks the momentum stocks up one by one."""
    if not hasattr(provider, "leveraged_etfs"):
        return None
    try:
        etfs = provider.leveraged_etfs()
    except Exception as exc:  # noqa: BLE001
        log.warning("the list of leveraged funds could not be loaded (%s)", type(exc).__name__)
        errors.append(f"Yahoo's list of 2x funds did not load ({type(exc).__name__}), so only today's momentum stocks "
                      "were checked for one. Other stocks with a 2x fund are missing from this page.")
        return None
    out = {}
    for stock, found in fund_names.by_stock(etfs, companies).items():
        best = found[0]
        volume = best.get("dollar_volume") or 0.0
        out[stock] = (SwingFund(symbol=best["symbol"], name=best["name"], price=best.get("price"),
                                dollar_volume=best.get("dollar_volume"), thin=volume < THIN_VOLUME),
                      [f["symbol"] for f in found[1:]])
    return out


def _check_funds(provider: Any, funds: dict[str, tuple[SwingFund, list[str]]], stock_close: Callable[[str], Optional[pd.Series]],
                 session: date, errors: list[str]) -> dict[str, tuple[SwingFund, list[str]]]:
    """Fill in each fund's last close and normal daily range from its own prices, and drop a fund that does
    not move about twice its stock: its name was misread."""
    wanted = sorted({fund.symbol for fund, _ in funds.values() if not fund.thin})
    if not wanted:
        return funds
    start = (pd.Timestamp(session) - pd.DateOffset(months=4)).replace(day=1)
    try:
        bars = provider.daily_many(wanted, start=str(start.date()), tag="swingfunds")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"The 2x funds' prices could not be loaded ({type(exc).__name__}).")
        return funds
    out = {}
    for stock, (fund, others) in funds.items():
        frame = bars.get(fund.symbol)
        if frame is not None and len(frame) >= 5:
            if fund_names.follows(frame["Close"], stock_close(stock)) is False:
                log.warning("%s does not move like 2x %s: left out", fund.symbol, stock)
                continue
            tail = frame.tail(60)
            fund.price = float(frame["Close"].iloc[-1])
            fund.dollar_volume = float((tail["Close"] * tail["Volume"]).tail(20).median())
            spread = ((tail["High"] - tail["Low"]) / tail["Close"].shift(1)).dropna()
            fund.day_range = float(spread.median()) if len(spread) >= 5 else None
            fund.thin = fund.dollar_volume < THIN_VOLUME
        out[stock] = (fund, others)
    return out


def _pick_funds(provider: Any, symbols: list[str], session: date, errors: list[str]) -> dict[str, tuple[SwingFund, list[str]]]:
    """The most traded 2x fund of each stock (and the tickers of the others), looked up one stock at a time."""
    found = provider.map(provider.leveraged_funds, symbols)
    candidates = {s: f for s, f in zip(symbols, found) if isinstance(f, list) and f}
    wanted = sorted({c["symbol"] for funds in candidates.values() for c in funds})
    bars: dict[str, pd.DataFrame] = {}
    if wanted:
        start = (pd.Timestamp(session) - pd.DateOffset(months=4)).replace(day=1)
        try:
            bars = provider.daily_many(wanted, start=str(start.date()), tag="swingfunds")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"The 2x funds' prices could not be loaded ({type(exc).__name__}).")
    out = {}
    for symbol, funds in candidates.items():
        rated = []
        for fund in funds:
            frame = bars.get(fund["symbol"])
            item = SwingFund(symbol=fund["symbol"], name=fund["name"])
            if frame is not None and len(frame) >= 5:
                tail = frame.tail(60)
                item.price = float(frame["Close"].iloc[-1])
                item.dollar_volume = float((tail["Close"] * tail["Volume"]).tail(20).median())
                spread = ((tail["High"] - tail["Low"]) / tail["Close"].shift(1)).dropna()
                item.day_range = float(spread.median()) if len(spread) >= 5 else None
                item.thin = item.dollar_volume < THIN_VOLUME
            rated.append(item)
        rated.sort(key=lambda f: -(f.dollar_volume or 0.0))
        out[symbol] = (rated[0], [f.symbol for f in rated[1:]])
    return out


def run_swing_scan(provider: Any, *, progress: Optional[Progress] = None,
                   now: Optional[datetime] = None) -> tuple[SwingScan, SwingData]:
    def tick(label: str, pct: float) -> None:
        if progress:
            try:
                progress(label, pct)
            except Exception:  # noqa: BLE001
                pass

    errors: list[str] = []
    data = load_data(provider, progress=progress, now=now)
    panel, last = data.panel, len(data.panel.dates) - 1
    session = panel.dates[-1].date()

    tick("Testing the exit plans on past trades…", 72)
    results = evidence(data)

    tick("Listing the 2x funds…", 84)
    columns = [j for j in np.flatnonzero(panel.momentum[last]) if np.isfinite(panel.close[last, j])]
    columns.sort(key=lambda j: -float(panel.rank[last, j]))
    symbols = [panel.symbols[j] for j in columns]
    listed = _listed_funds(provider, data.companies, errors)
    funds = listed if listed is not None else (_pick_funds(provider, symbols, session, errors) if symbols else {})

    # A stock with a 2x fund that is not on the tested list is judged by the same rules, from its own prices.
    outside: dict[str, dict[str, Any]] = {}
    outside_close: dict[str, pd.Series] = {}
    wanted = sorted(s for s, (fund, _) in funds.items() if s not in panel.index and not fund.thin)
    if wanted:
        tick(f"Loading prices for {len(wanted)} more stocks that have a 2x fund…", 86)
        start = (pd.Timestamp(session) - pd.DateOffset(months=OUTSIDE_MONTHS)).replace(day=1)
        try:
            frames = provider.daily_many(wanted, start=str(start.date()), tag="swingoutside")
        except Exception as exc:  # noqa: BLE001
            frames = {}
            errors.append(f"Prices for the stocks outside {UNIVERSE_TEXT} could not be loaded ({type(exc).__name__}).")
        for symbol, frame in frames.items():
            found = core.lone_signals(frame["Close"].to_numpy(float)) if frame is not None and len(frame) else None
            if found is not None:
                outside[symbol], outside_close[symbol] = found, frame["Close"].astype(float)

    def stock_close(symbol: str) -> Optional[pd.Series]:
        if symbol in panel.index:
            return pd.Series(panel.close[:, panel.index[symbol]], index=panel.dates, dtype=float).dropna().tail(120)
        return outside_close.get(symbol)

    if listed is not None:
        tick("Checking each fund against its stock…", 90)
        funds = _check_funds(provider, funds, stock_close, session, errors)

    tick("Writing today's list…", 94)
    days_ahead = core.trading_days_after(session, core.MAX_DAYS)
    buy_on, sell_by = days_ahead[0], days_ahead[-1]
    gains = np.sort(panel.gain[last][np.isfinite(panel.gain[last])].astype(float))

    def fall(closes: np.ndarray) -> Optional[float]:
        return float(closes[-1] / closes[-4] - 1.0) if len(closes) >= 4 and np.isfinite(closes[-4]) and closes[-4] > 0 else None

    def panel_row(j: int, symbol: str) -> Optional[SwingRow]:
        closes = panel.close[:last + 1, j]
        if not np.isfinite(closes[-1]):
            return None
        company = data.companies.get(symbol, {})
        fund, others = funds.get(symbol, (None, []))
        momentum, dip = bool(panel.momentum[last, j]), bool(panel.dip[last, j])
        if momentum:
            status = "buy" if dip else "strong"
        else:
            alone = core.lone_signals(closes)
            status = "uptrend" if alone is not None and alone["uptrend"] else "weak"
        return SwingRow(
            symbol=symbol, name=str(company.get("name") or symbol), sector=str(company.get("sector") or ""),
            price=float(closes[-1]), gain_6m=float(panel.gain[last, j]) if np.isfinite(panel.gain[last, j]) else None,
            rank=float(panel.rank[last, j]) if np.isfinite(panel.rank[last, j]) else None,
            fund=fund, other_funds=others, dip=dip, status=status, fall_3d=fall(closes),
            bounce_level=float(np.mean(closes[-core.BOUNCE_DAYS:])),
            day_range=(fund.day_range if fund is not None and fund.day_range else core.normal_range(panel, j)))

    def outside_row(symbol: str) -> SwingRow:
        found, (fund, others) = outside[symbol], funds[symbol]
        rank = float(np.searchsorted(gains, found["gain"], side="right") / len(gains)) if len(gains) else 0.0
        strong = found["uptrend"] and rank >= core.TOP
        dip = strong and found["rsi"] < core.RSI_DIP
        return SwingRow(
            symbol=symbol, name=symbol, price=found["price"], gain_6m=found["gain"], rank=rank, fund=fund, other_funds=others,
            dip=dip, tested=False, status="buy" if dip else "strong" if strong else "uptrend" if found["uptrend"] else "weak",
            fall_3d=fall(outside_close[symbol].to_numpy(float)), bounce_level=found["bounce_level"],
            day_range=fund.day_range or found["day_range"])

    rows = [row for row in (panel_row(j, symbol) for j, symbol in zip(columns, symbols)) if row is not None]
    momentum_rows = {row.symbol: row for row in rows}
    board: list[SwingRow] = []
    for symbol, (fund, _) in funds.items():
        if fund.thin:
            continue
        row = momentum_rows.get(symbol) or (panel_row(panel.index[symbol], symbol) if symbol in panel.index
                                            else outside_row(symbol) if symbol in outside else None)
        if row is not None:
            board.append(row)
    for row in [r for r in board if not r.tested and r.status in ("buy", "strong")]:
        info = provider.try_info(row.symbol) if hasattr(provider, "try_info") else None
        if info and str(info.get("quoteType") or "EQUITY").upper() != "EQUITY":
            board.remove(row)                                # a fund on a fund or an index, not on a company
        elif info:
            row.name = str(info.get("longName") or info.get("shortName") or row.symbol)
            row.sector = str(info.get("sector") or "")
    board.sort(key=lambda r: (STATUS_ORDER.get(r.status, 9), -(r.rank or 0.0)))

    setups = sorted([r for r in rows if r.dip] + [r for r in board if r.dip and not r.tested],
                    key=lambda r: (r.fund is None or r.fund.thin, -(r.rank or 0.0)))
    for row in setups:
        record = core.evaluate_symbol(panel, row.symbol, core.TESTED) if row.tested else {}
        row.record = stats_model(record) if record else None
        row.sell_by = sell_by
        info = provider.try_info(row.symbol) if hasattr(provider, "try_info") else None
        row.earnings_date = _earnings(info)
        if row.earnings_date and 0 <= (row.earnings_date - session).days <= EARNINGS_DAYS:
            row.earnings_soon = True
        text = f"{row.symbol} fell {fmt.pct(abs(row.fall_3d or 0.0), 1)} in three days and is still in its uptrend. "
        if row.fund is None:
            text += ("No fund moves 2x this stock, so this one is not followed as a practice trade. The same plan with the share "
                     "itself moves about half as much, up and down.")
        else:
            text += (f"The tested plan: buy {row.fund.symbol} at the next open; sell at the open after {row.symbol} first "
                     f"closes above its 5-day average (${row.bounce_level:,.2f} today), or after {core.MAX_DAYS} trading "
                     f"days; safety stop {fmt.pct(core.SAFETY_STOP, 0)} under your buy price; no more than "
                     f"{fmt.pct(core.STAKE, 0)} of your money.")
            if row.fund.thin:
                text += (f" {row.fund.symbol} is thinly traded (about ${row.fund.dollar_volume / 1e6:.1f} million a day), so "
                         "buying and selling it will cost more than the test assumed.")
        if not row.tested:
            text += f" {row.symbol} is not one of {UNIVERSE_TEXT} the plan was tested on; the same rule is applied to it."
        if record.get("trades"):
            text += (f" On {row.symbol}'s own {record['trades']} past dips the plan made money {fmt.pct(record['win_rate'], 0)} "
                     f"of the time, {fmt.pct(record['avg'], 1, signed=True)} on average"
                     + (" (too few to trust on their own)." if record["trades"] < 20 else "."))
        if row.earnings_soon:
            text += (f" It reports results on {row.earnings_date:%b %-d}: holding a 2x position through an earnings "
                     "report was not tested, and the next-day jump or drop is doubled.")
        row.text = text

    tested = next((r for r in results if r.id == "dip_tested"), None)
    buys = [r for r in setups if r.fund is not None and not r.fund.thin]
    scan = SwingScan(as_of=datetime.now(timezone.utc).isoformat(timespec="seconds"), session=session.isoformat(),
                     universe=len(panel.symbols), universe_text=UNIVERSE_TEXT, history_from=str(panel.dates[0].date()),
                     momentum_count=len(rows), with_fund=sum(1 for r in rows if r.fund is not None),
                     tested_plan=plan_model(core.TESTED), setups=setups, board=board, funds_listed=len(funds),
                     buy_on=buy_on, watching=sum(1 for r in board if r.status == "strong"),
                     rows=rows, evidence=results, errors=errors)
    opening = f"the open on {buy_on:%a, %b %-d}"
    if buys:
        names = [f"{r.fund.symbol} (2x {r.symbol})" for r in buys]
        scan.headline = (f"Buy at {opening}: " + ", ".join(names[:5])
                         + (f" and {len(names) - 5} more" if len(names) > 5 else "") + ".")
    else:
        scan.headline = f"Nothing to buy at {opening}."
    count = len(setups)
    scan.text = (f"Of {UNIVERSE_TEXT}, {len(rows)} are momentum stocks today (the strongest fifth by six-month gain, "
                 f"and in an uptrend). {scan.with_fund} of them have a fund that moves 2x the stock each day.")
    if tested is not None and tested.stats.trades:
        s, acct = tested.stats, tested.account
        scan.bottom_line = (f"One plan had an edge in the test: buy a short dip in a strong stock and sell on the first "
                            f"bounce. It made money {fmt.pct(s.win_rate, 0)} of the time, {fmt.pct(s.avg, 1, signed=True)} a "
                            f"trade after costs. Tight stops and buying new highs lost money.")
        if acct is not None and acct.low is not None and acct.index_per_year is not None:
            behind = acct.high < acct.index_per_year
            scan.bottom_line += (f" Even so, a small account taking those dip trades {yearly(acct.low, acct.high)} "
                                 f"since {acct.from_date[:4]}, {'less than' if behind else 'against'} the "
                                 f"{whole_pct(acct.index_per_year)} a year from simply holding the S&P 500. "
                                 + ("Treat quick swings as a small side bet, not as a way to beat the market."
                                    if behind else "The stock list flatters that figure: see the notes."))
    if count >= 10:
        scan.text += (f" {count} dips on one day means the whole market fell: in the test such days gave the best trades, "
                      "but a small account can only take a few of them.")
    scan.notes = [
        f"Tested on {UNIVERSE_TEXT} since {panel.dates[0].year}, each traded as a 2x position built from the stock's own "
        f"daily prices: 2x each day's move, less {fmt.pct(core.DRAG, 0)} a year for the fund's fees and borrowing and "
        f"{fmt.pct(core.COST, 1)} a trade each way. Those costs were set to match real 2x funds.",
        "Decisions use the day's closing prices; the buy is at the next morning's open. A target or stop fills at its "
        "price, or at the open when the open has already passed it.",
        "These are today's large companies. They all survived and grew, so every figure here is better than a person "
        "would have got at the time. Compare a plan with the 'any momentum day' column, which has the same flaw.",
        "Not tested: earnings days, news, and trading before or after the regular session.",
        "Every dip setup that has a 2x fund is written down on the day and graded by the tested plan: the paper "
        "trades above keep that score.",
    ]
    tick("Done", 100)
    return scan, data


def is_stale(as_of: str, now: Optional[datetime] = None) -> bool:
    """True when a US session has closed since the scan was made (so newer signals exist)."""
    from zoneinfo import ZoneInfo

    from nrscanner.data.provider import MARKET_ZONE, last_closed_session
    now = now or datetime.now(timezone.utc)
    try:
        made = datetime.fromisoformat(as_of)
    except (TypeError, ValueError):
        return True
    if made.tzinfo is None:
        made = made.replace(tzinfo=timezone.utc)
    closed = datetime.combine(last_closed_session(now), datetime.min.time(), tzinfo=ZoneInfo(MARKET_ZONE)) + timedelta(hours=16, minutes=10)
    return made < closed
