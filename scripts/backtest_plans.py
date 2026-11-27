"""Walk-forward backtest of the technical trade plans.

For each ticker and each as-of date (no look-ahead: the engine sees only bars up to that date) build the
plan, then replay the following bars: was the order filled, was the stop or TP1 hit first, and what did
the plan's own management (thirds at TP1/TP2/TP3, stop to break-even after TP1) return in R multiples.
"""
import pickle, sys, time, warnings
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")
OUT = Path(sys.argv[1])
STEP, LOOKBACK, HORIZON = 10, 756, 60          # as-of every 10 sessions over 3 years; outcome window 60 sessions
OHLCV = ["Open", "High", "Low", "Close", "Volume"]


def load_universe():
    from nrscanner.data import DiskCache, YahooProvider
    fix = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
    data = {}
    for path in sorted(fix.glob("*.pkl")):
        if path.name.startswith("_") or path.stem in ("SPY", "NVDA.TO"):
            continue
        data[path.stem] = pickle.load(path.open("rb")).prices
    extra = ["PYPL", "DIS", "NKE", "PFE", "BA", "T", "F", "GE", "XOM", "WMT", "HD", "UNH", "V", "CRM", "ADBE", "NFLX", "TSLA", "META",
             "GOOGL", "AMZN", "ORCL", "CSCO", "PEP", "MCD", "SBUX", "SOFI", "PLTR", "SNAP", "UBER", "COIN", "ROKU", "ZM", "DOCU", "QCOM",
             "MU", "TXN", "CAT", "DE", "GS", "BAC", "C", "CVX", "MRK", "ABBV", "TMO", "LOW", "TGT", "INTU", "NOW", "SHOP",
             "BNS.TO", "BMO.TO", "SU.TO", "TRP.TO", "BCE.TO", "T.TO", "CNR.TO", "ATD.TO", "WCN.TO", "CP.TO", "MFC.TO", "NTR.TO", "TECK-B.TO", "L.TO"]
    provider = YahooProvider(DiskCache())
    for symbol in extra:
        if symbol in data:
            continue
        try:
            bars = provider.bars(symbol)
            if len(bars) > 600:
                data[symbol] = bars
        except Exception as exc:
            print("skip", symbol, exc)
    market = pickle.load((fix / "_market.pkl").open("rb"))
    return data, market


def replay(px, pos, plan):
    """Simulate one plan from bar index pos+1. Returns dict of outcomes (or filled=False)."""
    entry, stop = plan.entry, plan.stop
    risk = entry - stop
    targets = [t for t in (plan.tp1, plan.tp2, plan.tp3) if t]
    o, h, l, c = (px[k].to_numpy() for k in ("Open", "High", "Low", "Close"))
    n = len(px)
    valid = plan.valid_sessions or 10
    fill_i = fill_px = None
    for i in range(pos + 1, min(pos + 1 + valid, n)):
        if plan.entry_type == "limit_pullback":
            if targets and h[i] >= targets[0] and l[i] > entry:
                return {"filled": False, "why": "ran_to_tp1_first"}
            if l[i] <= entry:
                fill_i, fill_px = i, min(entry, o[i])
                break
        elif plan.entry_type == "buy_stop_breakout":
            if h[i] >= entry:
                fill_i, fill_px = i, max(entry, o[i])
                break
        else:
            fill_i, fill_px = i, o[i]
            break
    if fill_i is None:
        return {"filled": False, "why": "not_reached"}
    # (a) simple: all out at TP1, or stop, or time exit
    simple = None
    for i in range(fill_i, min(fill_i + HORIZON, n)):
        if l[i] <= stop:                                   # stop first on ambiguous bars (conservative)
            simple = (min(stop, o[i]) if i > fill_i else stop) - fill_px
            break
        if targets and h[i] >= targets[0]:
            simple = targets[0] - fill_px
            break
    if simple is None:
        simple = c[min(fill_i + HORIZON, n) - 1] - fill_px
    # (b) managed: thirds at TP1/TP2/TP3, stop to break-even after TP1, time exit
    remaining, pnl, cur_stop, hit = 1.0, 0.0, stop, 0
    for i in range(fill_i, min(fill_i + HORIZON, n)):
        if l[i] <= cur_stop:
            pnl += remaining * ((min(cur_stop, o[i]) if i > fill_i else cur_stop) - fill_px)
            remaining = 0.0
            break
        while hit < len(targets) and h[i] >= targets[hit]:
            share = remaining if hit == len(targets) - 1 else min(1.0 / 3.0, remaining)
            pnl += share * (targets[hit] - fill_px)
            remaining -= share
            hit += 1
            if hit == 1:
                cur_stop = max(cur_stop, fill_px)
        if remaining <= 1e-9:
            break
    if remaining > 1e-9:
        pnl += remaining * (c[min(fill_i + HORIZON, n) - 1] - fill_px)
    return {"filled": True, "r_simple": simple / risk, "r_managed": pnl / risk, "tp1_first": simple > 0 and targets and abs(simple - (targets[0] - fill_px)) < 1e-9,
            "stopped": simple <= -0.999 * risk + 1e-9 or simple < 0 and abs(simple - (stop - fill_px)) < 1e-6, "bars_to_fill": fill_i - pos, "targets_hit": hit}


def run_symbol(args):
    symbol, prices, bench, vix = args
    from nrscanner.technicals.core.config import DEFAULT
    from nrscanner.technicals.core.engine import analyze
    from nrscanner.technicals.core.inputs import TechInputs
    px = prices[OHLCV].astype(float)
    tr = prices["AdjClose"].astype(float)
    n = len(px)
    rows = []
    start = max(260, n - LOOKBACK)
    for pos in range(start, n - HORIZON - 12, STEP):
        as_of = px.index[pos]
        try:
            res = analyze(TechInputs(symbol=symbol, px=px, tr_close=tr, bench_tr=bench["AdjClose"].astype(float), sector_tr=None,
                                     bench_px=bench[OHLCV].astype(float), vix=vix, exchange_country="CA" if "." in symbol and symbol.split(".")[-1] in ("TO", "V") else "US",
                                     last_earnings_session=None, next_earnings_session=None, as_of=as_of), DEFAULT)
        except Exception as exc:
            rows.append({"symbol": symbol, "date": as_of, "error": f"{type(exc).__name__}: {exc}"[:120]})
            continue
        plan, close = res.plan, float(px["Close"].iloc[pos])
        fwd20 = float(px["Close"].iloc[pos + 20] / close - 1.0)
        fwd60 = float(px["Close"].iloc[pos + 60] / close - 1.0)
        row = {"symbol": symbol, "date": as_of, "close": close, "regime": res.cls.regime, "setup": res.cls.setup, "weekly": res.cls.weekly_trend,
               "type": plan.entry_type, "fwd20": fwd20, "fwd60": fwd60, "atr_pct": res.cls.features.get("atr_pct")}
        if plan.entry_type != "wait" and plan.entry and plan.stop:
            row.update(entry=plan.entry, stop=plan.stop, tp1=plan.tp1, tp2=plan.tp2, tp3=plan.tp3, rr1=plan.rr1, rr2=plan.rr2,
                       entry_dist=plan.entry / close - 1.0, risk_pct=plan.risk_pct,
                       ordered=bool(plan.stop < plan.entry and (plan.tp1 is None or plan.entry < plan.tp1) and (plan.tp2 is None or plan.tp1 < plan.tp2) and (plan.tp3 is None or plan.tp2 < plan.tp3)))
            row.update(replay(px, pos, plan))
        rows.append(row)
    return rows


if __name__ == "__main__":
    t0 = time.time()
    data, market = load_universe()
    print(f"universe: {len(data)} tickers; loaded in {time.time() - t0:.0f}s")
    us, ca = market.series["^GSPC"], market.series["^GSPTSE"]
    vix = market.series["^VIX"]["Close"].astype(float)
    jobs = [(s, p, ca if s.endswith(".TO") else us, vix) for s, p in data.items()]
    with ProcessPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(run_symbol, jobs))
    frame = pd.DataFrame([r for rows in results for r in rows])
    frame.to_pickle(OUT / "backtest.pkl")
    print(f"plans: {len(frame)} in {time.time() - t0:.0f}s; errors: {int(frame.get('error').notna().sum()) if 'error' in frame else 0}")
