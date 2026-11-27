"""Regime and setup classification (spec section C). Explicit decision tables, first match wins."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .config import TechConfig
from .levels import LevelSet, Zone


@dataclass
class Classification:
    regime: str
    setup: str
    weekly_trend: str               # up | neutral | down | unknown
    weekly_stage: int | None        # Weinstein stage 1..4
    rs_confirmed: bool | None
    market_regime: str              # risk_on | neutral | risk_off | unknown
    flags: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    support_zone: Zone | None = None        # zone the setup is built on (if any)
    base: dict | None = None                # base / breakout geometry (if any)
    features: dict = field(default_factory=dict)


def _dir(slope: float, band: float) -> str:
    if np.isnan(slope):
        return "na"
    return "up" if slope > band else ("down" if slope < -band else "flat")


def weekly_state(wk: pd.DataFrame, atr_pct_med: float, range_pos252: float) -> tuple[str, int | None, dict]:
    c = wk["Close"]
    if len(c) < 34:
        return "unknown", None, {}
    w10, w30 = c.rolling(10).mean(), c.rolling(30).mean()
    slope = w30.iloc[-1] / w30.iloc[-5] - 1.0
    band = 0.25 * atr_pct_med / 100.0
    d = _dir(slope, band)
    last, a10, a30 = c.iloc[-1], w10.iloc[-1], w30.iloc[-1]
    info = dict(w_close=float(last), w_sma10=float(a10), w_sma30=float(a30), w_sma30_slope4=float(slope))
    if last > a30 and a10 > a30 and d == "up":
        return "up", 2, info
    if last < a30 and a10 < a30 and d == "down":
        return "down", 4, info
    stage = 3 if (not np.isnan(range_pos252) and range_pos252 >= 0.5) else 1
    return "neutral", stage, info


def market_regime(bench_px: pd.DataFrame | None, vix: pd.Series | None, cfg: TechConfig) -> tuple[str, dict]:
    """risk_off: benchmark < SMA200, or (benchmark < SMA50 and VIX > risk_off_vix).
    neutral : benchmark < SMA50 (and not risk_off).  risk_on: otherwise."""
    if bench_px is None or len(bench_px) < 200:
        return "unknown", {}
    c = bench_px["Close"]
    s50, s200 = c.rolling(50).mean().iloc[-1], c.rolling(200).mean().iloc[-1]
    v = float(vix.iloc[-1]) if vix is not None and len(vix) else float("nan")
    last = float(c.iloc[-1])
    info = dict(bench_close=last, bench_sma50=float(s50), bench_sma200=float(s200), vix=None if np.isnan(v) else v)
    if last < s200 or (last < s50 and not np.isnan(v) and v > cfg.risk_off_vix):
        return "risk_off", info
    if last < s50:
        return "neutral", info
    return "risk_on", info


def daily_regime(f: dict, cfg: TechConfig) -> str:
    """Decision table R1..R6 (spec C.2). f = feature snapshot of the last bar."""
    if f["n_bars"] < cfg.min_bars_any:
        return "insufficient_history"
    if np.isnan(f["sma200"]):                                    # young listing: SMA50-only logic
        if np.isnan(f["sma50"]):
            return "insufficient_history"
        if f["close"] > f["sma50"] and f["s50"] == "up":
            return "young_uptrend"
        if f["close"] < f["sma50"] and f["s50"] == "down":
            return "young_downtrend"
        return "young_range"
    a, b, c = f["close"] > f["sma200"], f["close"] > f["sma50"], f["sma50"] > f["sma200"]
    s50, s200 = f["s50"], f["s200"]
    if a and b and c and s200 == "up" and s50 == "up" and f["dist_hi252"] >= -0.25:
        return "strong_uptrend"
    if a and s200 != "down" and (c or (b and s200 == "up")):
        return "uptrend"
    if b and s50 == "up":
        return "recovery"
    if (not a) and (not b) and (c or s200 == "up"):
        return "breakdown"
    if (not a) and (not c) and s200 != "up":
        return "downtrend"
    return "range"


def detect_base(px: pd.DataFrame, ls: LevelSet, f: dict, cfg: TechConfig) -> dict | None:
    """Consolidation below an unbroken major pivot high (spec C.4).

    Returns {"state": "forming" | "broken_out", pivot, pivot_pos, low, length, depth, ...}.
    """
    n = len(px)
    h, l, c = px["High"].to_numpy(float), px["Low"].to_numpy(float), px["Close"].to_numpy(float)
    atr, close = f["atr"], f["close"]
    max_depth = float(np.clip(cfg.base_depth_k * f["atr_pct_med"] / 100.0, 0.10, 0.35))
    cands = [p for p in ls.pivots if p["type"] == "H" and p["pos"] is not None and p["tf"] in ("major", "weekly")
             and n - 1 - p["pos"] <= cfg.base_max_bars]
    best = None
    for p in sorted(cands, key=lambda p: abs(p["price"] - close)):
        pos, piv = p["pos"], p["price"]
        length = n - 1 - pos
        if length < cfg.base_min_bars:
            continue
        low = float(l[pos:].min())
        depth = 1.0 - low / piv
        if depth > max_depth:
            continue
        after_c = c[pos + 1:]
        # (a) forming: never closed above the pivot, highs have not exceeded it, price is close below it
        if h[pos + 1:].max() <= piv and 0 <= piv - close <= cfg.base_prox_atr * atr:
            rng10 = (h[-10:].max() - l[-10:].min()) / atr
            best = dict(state="forming", pivot=float(piv), pivot_pos=pos, low=low, length=length,
                        depth=float(depth), range10_atr=float(rng10))
            break
        # (b) broken out: first close above the pivot happened within the last N bars and price is not extended
        above = np.flatnonzero(after_c > piv)
        if len(above):
            first = pos + 1 + int(above[0])
            bars_ago = n - 1 - first
            if bars_ago < cfg.breakout_recent_bars and first - pos >= cfg.base_min_bars \
                    and close >= piv and close - piv <= cfg.breakout_max_ext_atr * atr:
                best = dict(state="broken_out", pivot=float(piv), pivot_pos=pos, low=float(l[pos:first].min()),
                            length=first - pos, depth=float(1.0 - l[pos:first].min() / piv),
                            breakout_pos=first, bars_ago=bars_ago)
                break
    return best


def _at_support(ls: LevelSet, f: dict, cfg: TechConfig) -> Zone | None:
    """Strongest meaningful support zone that price is sitting on (spec C.3)."""
    atr, close = f["atr"], f["close"]
    hits = [z for z in ls.zones
            if z.strength >= cfg.meaningful_strength
            and z.side == "support"
            and z.low - cfg.at_support_below_atr * atr <= close <= z.high + cfg.at_support_above_atr * atr]
    return max(hits, key=lambda z: z.strength) if hits else None


def classify(px: pd.DataFrame, ind: pd.DataFrame, wk: pd.DataFrame, ls: LevelSet | None,
             rs: pd.DataFrame | None, rs_sector: pd.DataFrame | None,
             bench_px: pd.DataFrame | None, vix: pd.Series | None, cfg: TechConfig) -> Classification:
    n = len(px)
    last = ind.iloc[-1]
    close = float(px["Close"].iloc[-1])
    atr_pct_med = float(last["atr_pct_med63"]) if not np.isnan(last["atr_pct_med63"]) else float(last["atr_pct"])

    def slope(col: str, bars: int) -> float:
        s = ind[col]
        if len(s) <= bars or np.isnan(s.iloc[-1]) or np.isnan(s.iloc[-1 - bars]):
            return float("nan")
        return float(s.iloc[-1] / s.iloc[-1 - bars] - 1.0)

    sl50, sl200 = slope("sma50", cfg.slope50_bars), slope("sma200", cfg.slope200_bars)
    f = dict(
        n_bars=n, close=close, atr=float(last["atr14"]), atr_pct=float(last["atr_pct"]), atr_pct_med=atr_pct_med,
        sma50=float(last["sma50"]), sma200=float(last["sma200"]), ema21=float(last["ema21"]),
        slope50=sl50, slope200=sl200,
        s50=_dir(sl50, cfg.slope50_flat_k * atr_pct_med / 100.0),
        s200=_dir(sl200, cfg.slope200_flat_k * atr_pct_med / 100.0),
        dist_hi252=float(last["dist_hi252"]), dist_lo252=float(last["dist_lo252"]),
        range_pos252=float(last["range_pos252"]), rsi14=float(last["rsi14"]),
        ext21_atr=float(last["ext21_atr"]), ext50_atr=float(last["ext50_atr"]),
        stoch_k=float(last["stoch_k"]), bb_pctb=float(last["bb_pctb"]), adx=float(last["adx"]),
        drawdown252=float(last["drawdown252"]), rvol50=float(last["rvol50"]),
        hh20=float(px["High"].iloc[-20:].max()), ll5=float(px["Low"].iloc[-5:].min()),
    )
    f["pullback_atr"] = (f["hh20"] - close) / f["atr"] if f["atr"] > 0 else float("nan")

    w_trend, w_stage, w_info = weekly_state(wk, atr_pct_med, f["range_pos252"])
    f.update(w_info)
    mkt, mkt_info = market_regime(bench_px, vix, cfg)
    f.update(mkt_info)

    rs_ok = None
    if rs is not None and not np.isnan(rs["rs_sma50"].iloc[-1]):
        r = rs.iloc[-1]
        rs_ok = bool(r["rs_ratio"] > r["rs_sma50"] or r["rs_excess"] > 0)
        f.update(rs_ratio_vs_sma50=float(r["rs_ratio"] / r["rs_sma50"] - 1.0), rs_excess=float(r["rs_excess"]),
                 rs_pos252=float(r["rs_pos252"]), rs_from_high252=float(r["rs_from_high252"]))
    if rs_sector is not None and not np.isnan(rs_sector["rs_sma50"].iloc[-1]):
        r = rs_sector.iloc[-1]
        f.update(rs_sector_excess=float(r["rs_excess"]),
                 rs_sector_ratio_vs_sma50=float(r["rs_ratio"] / r["rs_sma50"] - 1.0))

    regime = daily_regime(f, cfg)
    out = Classification(regime=regime, setup="", weekly_trend=w_trend, weekly_stage=w_stage,
                         rs_confirmed=rs_ok, market_regime=mkt, features=f)
    if regime == "insufficient_history" or ls is None:
        out.setup = "insufficient_history"
        return out

    base = detect_base(px, ls, f, cfg)
    at_sup = _at_support(ls, f, cfg)
    extended = (f["ext50_atr"] >= cfg.ext50_extended_atr or f["ext21_atr"] >= cfg.ext21_extended_atr
                or (f["rsi14"] >= cfg.rsi_overbought and f["ext21_atr"] >= 0.6 * cfg.ext21_extended_atr))
    oversold = (f["rsi14"] <= cfg.rsi_capitulation or f["stoch_k"] <= 15.0 or f["bb_pctb"] <= 0.0
                or f["ext50_atr"] <= -3.0)
    dd_min = max(0.20, cfg.capitulation_min_dd_k * atr_pct_med / 100.0)
    up_regimes = ("strong_uptrend", "uptrend", "young_uptrend")

    # ---- setup decision table (spec C.5), first match wins ---------------------------------------
    if regime in ("downtrend", "breakdown", "young_downtrend"):
        strong_sup = at_sup is not None and at_sup.strength >= cfg.strong_strength - 5
        if strong_sup and oversold and f["drawdown252"] <= -dd_min:
            out.setup, out.support_zone = "capitulation_at_support", at_sup
        else:
            out.setup = "breakdown" if regime == "breakdown" else "downtrend"
    elif regime in up_regimes:
        if base is not None and base["state"] == "broken_out":
            out.setup, out.base = "breakout_retest", base
        elif extended:
            out.setup = "uptrend_extended"
        elif base is not None and base["state"] == "forming":
            out.setup, out.base = "base_breakout", base
        elif at_sup is not None and f["pullback_atr"] >= 1.5:
            out.setup, out.support_zone = "uptrend_pullback", at_sup
        elif close < f["sma50"] and regime != "young_uptrend":
            out.setup = "uptrend_correction"
        else:
            out.setup = "uptrend_continuation"
    elif regime == "recovery":
        out.setup = "early_reversal"
        if at_sup is not None and not extended:
            out.support_zone = at_sup
    else:                                                       # range, young_range
        pos = f["range_pos252"] if n >= 252 else float("nan")
        hh, ll = float(px["High"].iloc[-126:].max()), float(px["Low"].iloc[-126:].min())
        rpos = (close - ll) / (hh - ll) if hh > ll else 0.5
        f.update(range_high126=hh, range_low126=ll, range_pos126=rpos)
        if base is not None and base["state"] == "broken_out":
            out.setup, out.base = "breakout_retest", base
        elif base is not None and base["state"] == "forming":
            out.setup, out.base = "base_breakout", base
        elif at_sup is not None and rpos <= cfg.range_buy_fraction:
            out.setup, out.support_zone = "range_support", at_sup
        else:
            out.setup = "range_mid"

    # ---- confirmations ---------------------------------------------------------------------------
    if out.setup in ("uptrend_pullback", "uptrend_continuation", "uptrend_extended", "base_breakout",
                     "breakout_retest", "uptrend_correction", "early_reversal", "range_support"):
        if w_trend == "down":
            out.flags.append("weekly_downtrend_conflict")
        elif w_trend == "up":
            out.flags.append("weekly_confirms")
        if rs_ok is False:
            out.flags.append("rs_lagging")
        elif rs_ok:
            out.flags.append("rs_confirms")
    if mkt == "risk_off":
        out.flags.append("market_risk_off")
    return out
