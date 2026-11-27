"""Support / resistance detection (spec section B).

Pipeline:  raw levels from 10 families  ->  confluence zones  ->  ranked supports / resistances.
All prices are in *traded* (split-adjusted, NOT dividend-adjusted) price space.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import indicators as I
from .config import TechConfig


# --------------------------------------------------------------------------- containers
@dataclass
class Level:
    price: float
    kind: str            # e.g. "pivot_zone", "sma50", "avwap_earnings", "fib_ret_382"
    family: str          # pivot | ma | avwap | profile | round | extreme | gap | fib | projection | anchor
    strength: float      # 0..100 stand-alone strength
    low: float = 0.0
    high: float = 0.0
    detail: str = ""

    def __post_init__(self) -> None:
        if not self.low:
            self.low = self.price
        if not self.high:
            self.high = self.price


@dataclass
class Zone:
    price: float
    low: float
    high: float
    strength: float
    members: list[Level]
    side: str = ""        # "support" | "resistance"
    dist_pct: float = 0.0
    dist_atr: float = 0.0

    @property
    def sources(self) -> list[str]:
        return [m.kind for m in sorted(self.members, key=lambda m: -m.strength)]

    @property
    def families(self) -> set[str]:
        return {m.family for m in self.members}


@dataclass
class Swing:
    kind: str             # "up" | "down"
    start_pos: int
    start_price: float
    end_pos: int
    end_price: float


@dataclass
class LevelSet:
    levels: list[Level]
    zones: list[Zone]
    supports: list[Zone]            # nearest first
    resistances: list[Zone]         # nearest first
    pivots: list[dict]
    zigzag: list[dict]
    up_swing: Swing | None
    down_swing: Swing | None
    dominant: str | None            # "up" | "down"
    profile: dict | None
    gaps: list[dict]
    avwaps: dict[str, float] = field(default_factory=dict)


# --------------------------------------------------------------------------- pivots
def find_pivots(high: np.ndarray, low: np.ndarray, k: int) -> list[tuple[int, str]]:
    """Fractal pivots confirmed by k bars on each side.

    high[i] is a pivot high iff high[i] >= max(high[i-k:i]) and high[i] > max(high[i+1:i+k+1]).
    (>= on the left, > on the right: a flat top yields exactly one pivot, at its last bar.)
    """
    out: list[tuple[int, str]] = []
    n = len(high)
    for i in range(k, n - k):
        if high[i] >= high[i - k:i].max() and high[i] > high[i + 1:i + k + 1].max():
            out.append((i, "H"))
        if low[i] <= low[i - k:i].min() and low[i] < low[i + 1:i + k + 1].min():
            out.append((i, "L"))
    return out


def zigzag(high: np.ndarray, low: np.ndarray, thr: float) -> list[dict]:
    """Percent zigzag. The last element is the provisional (unconfirmed) extreme of the live leg."""
    n = len(high)
    piv: list[dict] = []
    if n < 3:
        return piv
    direction, hi_pos, lo_pos, cur = 0, 0, 0, 0
    for i in range(1, n):
        if direction == 0:
            if high[i] > high[hi_pos]:
                hi_pos = i
            if low[i] < low[lo_pos]:
                lo_pos = i
            if high[hi_pos] / low[lo_pos] - 1.0 >= thr:
                if lo_pos < hi_pos:
                    piv.append(dict(pos=lo_pos, price=float(low[lo_pos]), type="L", provisional=False))
                    direction, cur = 1, hi_pos
                else:
                    piv.append(dict(pos=hi_pos, price=float(high[hi_pos]), type="H", provisional=False))
                    direction, cur = -1, lo_pos
        elif direction == 1:
            if high[i] > high[cur]:
                cur = i
            elif low[i] <= high[cur] * (1.0 - thr):
                piv.append(dict(pos=cur, price=float(high[cur]), type="H", provisional=False))
                direction, cur = -1, i
        else:
            if low[i] < low[cur]:
                cur = i
            elif high[i] >= low[cur] * (1.0 + thr):
                piv.append(dict(pos=cur, price=float(low[cur]), type="L", provisional=False))
                direction, cur = 1, i
    if direction == 1:
        piv.append(dict(pos=cur, price=float(high[cur]), type="H", provisional=True))
    elif direction == -1:
        piv.append(dict(pos=cur, price=float(low[cur]), type="L", provisional=True))
    return piv


def _collect_pivots(px: pd.DataFrame, wk: pd.DataFrame, ind: pd.DataFrame, cfg: TechConfig) -> list[dict]:
    n = len(px)
    h, l = px["High"].to_numpy(float), px["Low"].to_numpy(float)
    vol = px["Volume"].to_numpy(float)
    vavg = ind["vol_sma50"].to_numpy(float)
    atr = ind["atr14"].to_numpy(float)
    start = max(0, n - cfg.pivot_lookback_daily)
    found: dict[tuple[int, str], dict] = {}

    def add(pos: int, typ: str, tf: str) -> None:
        k = cfg.pivot_k_major if tf == "major" else cfg.pivot_k_minor
        price = h[pos] if typ == "H" else l[pos]
        a = atr[pos] if not np.isnan(atr[pos]) and atr[pos] > 0 else np.nan
        fwd_lo, fwd_hi = l[pos + 1:pos + k + 1], h[pos + 1:pos + k + 1]
        if len(fwd_lo) and not np.isnan(a):
            react = (price - fwd_lo.min()) / a if typ == "H" else (fwd_hi.max() - price) / a
        else:
            react = np.nan
        rv = vol[pos] / vavg[pos] if not np.isnan(vavg[pos]) and vavg[pos] > 0 and not np.isnan(vol[pos]) else np.nan
        found[(pos, typ)] = dict(pos=pos, price=float(price), type=typ, tf=tf, age=n - 1 - pos,
                                 react_atr=None if np.isnan(react) else float(react),
                                 rvol=None if np.isnan(rv) else float(rv))

    for pos, typ in find_pivots(h[start:], l[start:], cfg.pivot_k_minor):
        add(pos + start, typ, "minor")
    for pos, typ in find_pivots(h[start:], l[start:], cfg.pivot_k_major):
        add(pos + start, typ, "major")                      # overwrites the minor record: highest grade wins

    # weekly pivots: promote the matching daily pivot, or add an older stand-alone one
    wh, wl = wk["High"].to_numpy(float), wk["Low"].to_numpy(float)
    wstart = max(0, len(wk) - cfg.pivot_lookback_weekly)
    by_price = {(round(p["price"], 6), p["type"]): key for key, p in found.items()}
    for wpos, typ in find_pivots(wh[wstart:], wl[wstart:], cfg.pivot_k_weekly):
        wpos += wstart
        price = float(wh[wpos] if typ == "H" else wl[wpos])
        key = by_price.get((round(price, 6), typ))
        if key is not None:
            found[key]["tf"] = "weekly"
        else:
            age = 5 * (len(wk) - 1 - wpos)
            found[(-wpos - 1, typ)] = dict(pos=None, price=price, type=typ, tf="weekly", age=age,
                                          react_atr=None, rvol=None)
    return sorted(found.values(), key=lambda p: p["price"])


# --------------------------------------------------------------------------- clustering
def _split_groups(items: list, prices: list[float], tol: float, max_width: float) -> list[list]:
    """Single-linkage 1-D clustering (gap > tol starts a new group); any group wider than
    max_width is split recursively at its largest internal gap."""
    if not items:
        return []
    order = np.argsort(prices)
    items = [items[i] for i in order]
    prices = [prices[i] for i in order]
    groups: list[tuple[list, list[float]]] = [([items[0]], [prices[0]])]
    for it, p in zip(items[1:], prices[1:]):
        if p - groups[-1][1][-1] <= tol:
            groups[-1][0].append(it)
            groups[-1][1].append(p)
        else:
            groups.append(([it], [p]))
    out: list[list] = []
    stack = groups[::-1]
    while stack:
        its, ps = stack.pop()
        if len(its) > 1 and ps[-1] - ps[0] > max_width:
            gaps = np.diff(ps)
            cut = int(np.argmax(gaps)) + 1
            stack.append((its[cut:], ps[cut:]))
            stack.append((its[:cut], ps[:cut]))
        else:
            out.append(its)
    return out


def _chop_factor(closes: np.ndarray, price: float, cfg: TechConfig) -> tuple[float, int]:
    """A static level that recent closes keep slicing through is not a level.
    crossings = sign changes of (close - price) over the last chop_lookback bars; the first is free."""
    d = np.sign(closes[-cfg.chop_lookback:] - price)
    d = d[d != 0]
    crossings = int(np.sum(d[1:] != d[:-1])) if len(d) > 1 else 0
    return max(cfg.chop_floor, cfg.chop_decay ** max(0, crossings - 1)), crossings


def _pivot_zones(pivots: list[dict], atr_ref: float, close: float, closes: np.ndarray,
                 cfg: TechConfig) -> list[Level]:
    tol = max(cfg.cluster_tol_atr * atr_ref, cfg.cluster_tol_min_pct * close)
    width = max(cfg.zone_max_width_atr * atr_ref, 2 * cfg.cluster_tol_min_pct * close)
    hl = dict(minor=cfg.recency_half_life_minor, major=cfg.recency_half_life_major,
              weekly=cfg.recency_half_life_weekly)
    tfw = dict(minor=cfg.tf_weight_minor, major=cfg.tf_weight_major, weekly=cfg.tf_weight_weekly)
    out: list[Level] = []
    for grp in _split_groups(pivots, [p["price"] for p in pivots], tol, width):
        pts, wsum, pw = 0.0, 0.0, 0.0
        for p in grp:
            rec = 0.5 ** (p["age"] / hl[p["tf"]])
            react = 1.0 if p["react_atr"] is None else float(np.clip(p["react_atr"] / 3.0, 0.5, 1.5))
            volw = 1.0 if p["rvol"] is None else float(np.clip(0.75 + 0.25 * p["rvol"], 0.75, 1.5))
            w = tfw[p["tf"]] * rec * react * volw
            pts += w
            wsum += w
            pw += w * p["price"]
        strength = 100.0 * (1.0 - math.exp(-pts / cfg.pivot_pts_scale))
        types = {p["type"] for p in grp}
        if len(types) == 2:
            strength += cfg.role_reversal_bonus
        chop, crossings = _chop_factor(closes, pw / wsum, cfg)
        strength = float(min(100.0, strength) * chop)
        n_h = sum(p["type"] == "H" for p in grp)
        n_l = len(grp) - n_h
        youngest = min(p["age"] for p in grp)
        tfs = sorted({p["tf"] for p in grp})
        out.append(Level(price=pw / wsum, kind="pivot_zone", family="pivot", strength=strength,
                         low=min(p["price"] for p in grp), high=max(p["price"] for p in grp),
                         detail=f"{len(grp)} pivots ({n_h} highs, {n_l} lows; {'/'.join(tfs)}), "
                                f"last touch {youngest} bars ago, {crossings} close-crossings in "
                                f"{cfg.chop_lookback} bars"))
    return out


# --------------------------------------------------------------------------- volume profile
def volume_profile(px: pd.DataFrame, cfg: TechConfig) -> dict | None:
    w = px.iloc[-cfg.profile_lookback:]
    v = w["Volume"].to_numpy(float)
    if np.isnan(v).all() or np.nansum(v) <= 0:
        return None
    v = np.nan_to_num(v)
    h, l = w["High"].to_numpy(float), w["Low"].to_numpy(float)
    lo, hi = float(l.min()), float(h.max())
    if hi <= lo:
        return None
    edges = np.linspace(lo, hi, cfg.profile_bins + 1)
    rng = np.maximum(h - l, 1e-12)
    overlap = np.clip(np.minimum(h[:, None], edges[None, 1:]) - np.maximum(l[:, None], edges[None, :-1]), 0, None)
    share = overlap / rng[:, None]
    flat = (h - l) <= 1e-12                                  # zero-range bars: all volume in one bin
    if flat.any():
        b = np.clip(np.searchsorted(edges, l[flat], side="right") - 1, 0, cfg.profile_bins - 1)
        share[flat, :] = 0.0
        share[np.flatnonzero(flat), b] = 1.0
    hist = (share * v[:, None]).sum(axis=0)
    centers = (edges[:-1] + edges[1:]) / 2.0
    poc_i = int(np.argmax(hist))
    total = hist.sum()
    lo_i = hi_i = poc_i
    acc = hist[poc_i]
    while acc < cfg.value_area_pct * total and (lo_i > 0 or hi_i < len(hist) - 1):
        below = hist[lo_i - 1] if lo_i > 0 else -1.0
        above = hist[hi_i + 1] if hi_i < len(hist) - 1 else -1.0
        if above >= below:
            hi_i += 1
            acc += hist[hi_i]
        else:
            lo_i -= 1
            acc += hist[lo_i]
    sm = np.convolve(hist, np.ones(3) / 3.0, mode="same")
    mean = sm.mean()
    hvn = [float(centers[i]) for i in range(1, len(sm) - 1)
           if sm[i] >= sm[i - 1] and sm[i] > sm[i + 1] and sm[i] >= cfg.hvn_min_ratio * mean and i != poc_i]
    return dict(poc=float(centers[poc_i]), vah=float(edges[hi_i + 1]), val=float(edges[lo_i]), hvn=hvn,
                bin_width=float(edges[1] - edges[0]), centers=centers, hist=hist)


# --------------------------------------------------------------------------- gaps
def open_gaps(px: pd.DataFrame, ind: pd.DataFrame, cfg: TechConfig) -> list[dict]:
    """Unfilled true gaps (window between consecutive bars' ranges) of >= gap_min_atr."""
    n = len(px)
    h, l, o, c = (px[k].to_numpy(float) for k in ("High", "Low", "Open", "Close"))
    atr = ind["atr14"].to_numpy(float)
    rv = ind["rvol50"].to_numpy(float)
    out = []
    for t in range(max(1, n - cfg.gap_lookback), n):
        a = atr[t - 1]
        if np.isnan(a) or a <= 0:
            continue
        if l[t] > h[t - 1] and (o[t] - c[t - 1]) >= cfg.gap_min_atr * a:
            lowest_after = l[t + 1:].min() if t + 1 < n else np.inf
            if lowest_after > h[t - 1]:                       # not fully filled
                top = min(l[t], lowest_after)
                out.append(dict(pos=t, dir="up", bottom=float(h[t - 1]), top=float(top),
                                size_atr=float((l[t] - h[t - 1]) / a), rvol=None if np.isnan(rv[t]) else float(rv[t]),
                                age=n - 1 - t))
        elif h[t] < l[t - 1] and (c[t - 1] - o[t]) >= cfg.gap_min_atr * a:
            highest_after = h[t + 1:].max() if t + 1 < n else -np.inf
            if highest_after < l[t - 1]:
                bottom = max(h[t], highest_after)
                out.append(dict(pos=t, dir="down", bottom=float(bottom), top=float(l[t - 1]),
                                size_atr=float((l[t - 1] - h[t]) / a), rvol=None if np.isnan(rv[t]) else float(rv[t]),
                                age=n - 1 - t))
    return out


# --------------------------------------------------------------------------- round numbers
def round_step(price: float) -> float:
    if price < 1:
        return 0.10
    if price < 10:
        return 1.0
    if price < 50:
        return 5.0
    if price < 200:
        return 10.0
    if price < 1000:
        return 50.0
    if price < 5000:
        return 100.0
    return 500.0


# --------------------------------------------------------------------------- swings / fib
def dominant_swings(px: pd.DataFrame, thr: float, cfg: TechConfig) -> tuple[Swing | None, Swing | None, str | None]:
    n = len(px)
    h, l = px["High"].to_numpy(float), px["Low"].to_numpy(float)
    c = float(px["Close"].iloc[-1])
    w0 = max(0, n - cfg.fib_lookback)
    h_pos = w0 + int(len(h[w0:]) - 1 - np.argmax(h[w0:][::-1]))       # last occurrence of the max
    up = down = None
    b0 = max(0, h_pos - cfg.fib_lookback)
    if h_pos > b0:
        l1 = b0 + int(np.argmin(l[b0:h_pos + 1]))
        if l1 < h_pos and h[h_pos] > l[l1]:
            up = Swing("up", l1, float(l[l1]), h_pos, float(h[h_pos]))
    if h_pos < n - 1:
        l2 = h_pos + 1 + int(np.argmin(l[h_pos + 1:]))
        if 1.0 - l[l2] / h[h_pos] >= thr:
            down = Swing("down", h_pos, float(h[h_pos]), l2, float(l[l2]))
    dominant = None
    if down is not None and c < down.end_price + 0.5 * (down.start_price - down.end_price):
        dominant = "down"
    elif up is not None:
        dominant = "up"
    elif down is not None:
        dominant = "down"
    return up, down, dominant


FIB_RET_STRENGTH = {0.236: 20.0, 0.382: 35.0, 0.5: 40.0, 0.618: 40.0, 0.786: 20.0}
SUPPORT_ONLY_MAS = ("ema21", "sma20")
MA_BASE_STRENGTH = {"sma200": 60.0, "sma50": 55.0, "sma100": 40.0, "sma150": 40.0, "ema21": 40.0, "sma20": 30.0}


def _ma_levels(px: pd.DataFrame, ind: pd.DataFrame, wk: pd.DataFrame, cfg: TechConfig) -> list[Level]:
    c = float(px["Close"].iloc[-1])
    atr = float(ind["atr14"].iloc[-1])
    out: list[Level] = []
    lowv, closev = px["Low"], px["Close"]
    for name, base in MA_BASE_STRENGTH.items():
        s = ind[name]
        v = s.iloc[-1]
        if np.isnan(v):
            continue
        if name in SUPPORT_ONLY_MAS and v > c:               # a short MA above price is the pullback itself
            continue
        n_slope = 21 if name in ("sma200", "sma150", "sma100") else 10
        prev = s.iloc[-1 - n_slope] if len(s) > n_slope else np.nan
        rising = (not np.isnan(prev)) and v > prev
        below = v <= c
        mult = (1.0 if rising else 0.7) if below else (0.8 if rising else 1.0)
        # "respect" bonus: successful tests of the MA from above in the last 126 bars
        w = slice(-126, None)
        a14 = ind["atr14"].iloc[w]
        tested = (lowv.iloc[w] <= s.iloc[w] + 0.25 * a14) & (closev.iloc[w] > s.iloc[w])
        came_from_above = (closev.shift(1).rolling(5).min() > s.shift(1)).iloc[w]
        hits = (tested & came_from_above).to_numpy()
        # count separate test episodes (>= 5 bars apart)
        bounces, last = 0, -99
        for i in np.flatnonzero(hits):
            if i - last >= 5:
                bounces += 1
            last = i
        strength = min(100.0, base * mult + 5.0 * min(bounces, 3))
        out.append(Level(float(v), name, "ma", strength,
                         detail=f"{name.upper()} {'rising' if rising else 'falling'}, {bounces} successful tests in 126 bars"))
    if len(wk) >= 30:
        w30 = wk["Close"].rolling(30).mean().iloc[-1]
        if not np.isnan(w30):
            out.append(Level(float(w30), "wma30", "ma", 35.0, detail="30-week SMA"))
    return out


# --------------------------------------------------------------------------- confluence
def _noisy_or(members: list[Level]) -> float:
    fam: dict[str, float] = {}
    for m in members:
        fam[m.family] = max(fam.get(m.family, 0.0), m.strength)
    prod = 1.0
    for s in fam.values():
        prod *= 1.0 - min(s, 100.0) / 100.0
    return 100.0 * (1.0 - prod)


def build_zones(levels: list[Level], close: float, atr_ref: float, cfg: TechConfig) -> list[Zone]:
    tol = max(cfg.cluster_tol_atr * atr_ref, cfg.cluster_tol_min_pct * close)
    width = max(cfg.zone_max_width_atr * atr_ref, 2 * cfg.cluster_tol_min_pct * close)
    zones: list[Zone] = []
    for grp in _split_groups(levels, [lv.price for lv in levels], tol, width):
        wsum = sum(m.strength for m in grp) or 1.0
        price = sum(m.price * m.strength for m in grp) / wsum
        z = Zone(price=price, low=min(m.low for m in grp), high=max(m.high for m in grp),
                 strength=_noisy_or(grp), members=grp)
        z.side = "support" if z.price <= close else "resistance"
        z.dist_pct = z.price / close - 1.0
        z.dist_atr = (z.price - close) / atr_ref
        zones.append(z)
    return sorted(zones, key=lambda z: z.price)


# --------------------------------------------------------------------------- main entry
def build_levels(px: pd.DataFrame, ind: pd.DataFrame, wk: pd.DataFrame, cfg: TechConfig,
                 earnings_pos: int | None = None, fair_value: float | None = None,
                 analyst_target: float | None = None) -> LevelSet:
    n = len(px)
    h, l, c, v = px["High"], px["Low"], px["Close"], px["Volume"]
    close = float(c.iloc[-1])
    atr = float(ind["atr14"].iloc[-1])
    atr_med_pct = float(ind["atr_pct_med63"].iloc[-1])
    atr_ref = close * atr_med_pct / 100.0                     # stable ATR for geometry
    thr = float(np.clip(cfg.zigzag_atr_mult * atr_med_pct / 100.0, cfg.zigzag_min_pct, cfg.zigzag_max_pct))
    lo_bound, hi_bound = close * (1 - cfg.level_window_pct), close * (1 + cfg.level_window_pct)
    levels: list[Level] = []

    # 1. pivot zones
    pivots = _collect_pivots(px, wk, ind, cfg)
    levels += _pivot_zones([p for p in pivots if lo_bound <= p["price"] <= hi_bound], atr_ref, close,
                           c.to_numpy(float), cfg)

    # 2. moving averages
    levels += _ma_levels(px, ind, wk, cfg)

    # 3. anchored VWAPs
    avwaps: dict[str, float] = {}
    w252 = slice(max(0, n - 252), n)
    lo_pos = max(0, n - 252) + int(np.argmin(l.iloc[w252].to_numpy()))
    hi_pos = max(0, n - 252) + int(np.argmax(h.iloc[w252].to_numpy()))
    zz = zigzag(h.to_numpy(float), l.to_numpy(float), thr)
    confirmed = [p for p in zz if not p["provisional"]]
    anchors = [("avwap_52w_low", lo_pos, 45.0), ("avwap_52w_high", hi_pos, 45.0)]
    if earnings_pos is not None and 0 <= earnings_pos < n:
        anchors.append(("avwap_earnings", earnings_pos, 50.0))
    if confirmed:
        anchors.append(("avwap_swing", confirmed[-1]["pos"], 40.0))
    if n < cfg.min_bars_full:
        anchors.append(("avwap_ipo", 0, 50.0))
    seen_pos: set[int] = set()
    for name, pos, strength in anchors:
        if pos in seen_pos or pos >= n - 1:                   # an anchor on the last bar is just the last bar
            continue
        seen_pos.add(pos)
        val = float(I.anchored_vwap(h, l, c, v, pos).iloc[-1])
        if not np.isnan(val):
            avwaps[name] = val
            age = n - 1 - pos
            levels.append(Level(val, name, "avwap", strength * min(1.0, age / cfg.avwap_mature_bars),
                                detail=f"anchored {px.index[pos].date()} ({age} bars ago)"))

    # 4. volume profile
    prof = volume_profile(px, cfg)
    if prof is not None:
        levels.append(Level(prof["poc"], "poc", "profile", 50.0, detail="252-bar point of control"))
        levels.append(Level(prof["vah"], "vah", "profile", 30.0, detail="value-area high"))
        levels.append(Level(prof["val"], "val", "profile", 30.0, detail="value-area low"))
        for x in prof["hvn"]:
            levels.append(Level(x, "hvn", "profile", 40.0, detail="high-volume node"))

    # 5. extremes
    hi252, lo252, ath = float(ind["hi252"].iloc[-1]), float(ind["lo252"].iloc[-1]), float(ind["ath"].iloc[-1])
    levels.append(Level(hi252, "high_52w", "extreme", 65.0, detail=f"set {px.index[hi_pos].date()}"))
    levels.append(Level(lo252, "low_52w", "extreme", 65.0, detail=f"set {px.index[lo_pos].date()}"))
    if ath > hi252 * 1.0001:
        levels.append(Level(ath, "all_time_high", "extreme", 75.0))
    elif n >= 504:
        levels[-2].kind, levels[-2].strength = "high_52w_ath", 75.0

    # 6. gap edges
    gaps = open_gaps(px, ind, cfg)
    for g in gaps:
        s = 40.0 + 5.0 * min(g["size_atr"], 2.0) + (10.0 if (g["rvol"] or 0) >= 2.0 else 0.0)
        tag = f"{g['dir']}-gap {px.index[g['pos']].date()} ({g['size_atr']:.1f} ATR)"
        levels.append(Level(g["top"], "gap_top", "gap", s, detail=tag))
        levels.append(Level(g["bottom"], "gap_bottom", "gap", s, detail=tag))

    # 7. round numbers
    step = round_step(close)
    k = math.floor(lo_bound / step)
    while k * step <= hi_bound:
        p = k * step
        if p >= lo_bound and p > 0:
            major = abs(p / (10 * step) - round(p / (10 * step))) < 1e-9
            levels.append(Level(float(p), "round", "round", 35.0 if major else 25.0))
        k += 1

    # 8. fibonacci of the dominant swings + measured move of the latest leg
    up, down, dominant = dominant_swings(px, thr, cfg)
    if up is not None:
        rng = up.end_price - up.start_price
        for r, s in FIB_RET_STRENGTH.items():
            p = up.end_price - r * rng
            if p < close:
                levels.append(Level(p, f"fib_ret_{int(r * 1000)}", "fib", s,
                                    detail=f"{r:.1%} retracement of {up.start_price:.2f}->{up.end_price:.2f}"))
        for r in (1.272, 1.618):
            levels.append(Level(up.start_price + r * rng, f"fib_ext_{int(r * 1000)}", "projection", 30.0,
                                detail=f"{r} extension of {up.start_price:.2f}->{up.end_price:.2f}"))
    if down is not None:
        rng = down.start_price - down.end_price
        for r, s in ((0.382, 35.0), (0.5, 40.0), (0.618, 40.0)):
            p = down.end_price + r * rng
            if p > close:
                levels.append(Level(p, f"fib_rec_{int(r * 1000)}", "fib", s,
                                    detail=f"{r:.1%} recovery of {down.start_price:.2f}->{down.end_price:.2f}"))
    mm = measured_move(zz)
    if mm is not None and mm["target"] > close:
        levels.append(Level(mm["target"], "measured_move", "projection", 35.0,
                            detail=f"AB=CD: {mm['a']:.2f}->{mm['b']:.2f}, from {mm['c']:.2f}"))

    # 9. external anchors
    if fair_value and fair_value > 0:
        levels.append(Level(float(fair_value), "fair_value", "anchor", 45.0, detail="fundamental fair value"))
    if analyst_target and analyst_target > 0:
        levels.append(Level(float(analyst_target), "analyst_target", "anchor", 35.0, detail="analyst mean target"))

    levels = [lv for lv in levels if lo_bound <= lv.price <= hi_bound or lv.family in ("anchor", "projection")]
    zones = build_zones(levels, close, atr_ref, cfg)
    supports = sorted([z for z in zones if z.side == "support"], key=lambda z: -z.price)
    resistances = sorted([z for z in zones if z.side == "resistance"], key=lambda z: z.price)
    return LevelSet(levels=levels, zones=zones, supports=supports, resistances=resistances, pivots=pivots,
                    zigzag=zz, up_swing=up, down_swing=down, dominant=dominant, profile=prof, gaps=gaps,
                    avwaps=avwaps)


def measured_move(zz: list[dict]) -> dict | None:
    """AB=CD projection of the latest completed up-leg from the low that followed it."""
    if len(zz) < 3:
        return None
    # find the last (L, H, L) triple; the final L may be provisional
    for i in range(len(zz) - 1, 1, -1):
        a, b, c = zz[i - 2], zz[i - 1], zz[i]
        if a["type"] == "L" and b["type"] == "H" and c["type"] == "L":
            return dict(a=a["price"], b=b["price"], c=c["price"], target=c["price"] + (b["price"] - a["price"]))
    return None
