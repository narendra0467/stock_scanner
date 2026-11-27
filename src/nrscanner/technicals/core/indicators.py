"""Indicator catalog (spec section A). Pure pandas/numpy, no look-ahead.

Conventions
-----------
* Every function returns a Series/DataFrame aligned to the input index.
* A value at bar t uses bars <= t only.
* Warm-up bars are NaN (never a partially-filled window).
* ``sma``  : arithmetic mean of the last n values.
* ``ema``  : alpha = 2/(n+1), seeded with the SMA of the first n values (value first defined at bar n-1).
* ``rma``  : Wilder smoothing, alpha = 1/n, seeded with the SMA of the first n values.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


# --------------------------------------------------------------------------- smoothing
def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def _seeded_ewm(s: pd.Series, n: int, alpha: float) -> pd.Series:
    """Recursive average seeded with the SMA of the first n non-NaN values."""
    out = pd.Series(np.nan, index=s.index, dtype=float)
    v = s.to_numpy(dtype=float)
    valid = np.flatnonzero(~np.isnan(v))
    if len(valid) < n:
        return out
    start = valid[0]
    seed_at = start + n - 1
    if np.isnan(v[start:seed_at + 1]).any():
        # interior NaN inside the seed window: fall back to the first clean window
        clean = pd.Series(v).rolling(n, min_periods=n).mean()
        idx = np.flatnonzero(~np.isnan(clean.to_numpy()))
        if len(idx) == 0:
            return out
        seed_at = idx[0]
    res = np.full(len(v), np.nan)
    res[seed_at] = np.nanmean(v[seed_at - n + 1:seed_at + 1])
    for i in range(seed_at + 1, len(v)):
        x = v[i]
        res[i] = res[i - 1] if np.isnan(x) else res[i - 1] + alpha * (x - res[i - 1])
    out[:] = res
    return out


def ema(s: pd.Series, n: int) -> pd.Series:
    return _seeded_ewm(s, n, 2.0 / (n + 1.0))


def rma(s: pd.Series, n: int) -> pd.Series:
    """Wilder's smoothing (a.k.a. RMA / SMMA)."""
    return _seeded_ewm(s, n, 1.0 / n)


# --------------------------------------------------------------------------- volatility
def true_range(h: pd.Series, l: pd.Series, c: pd.Series) -> pd.Series:
    pc = c.shift(1)
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    tr.iloc[0] = h.iloc[0] - l.iloc[0]
    return tr


def atr(h, l, c, n: int = 14) -> pd.Series:
    return rma(true_range(h, l, c), n)


def realised_vol(c: pd.Series, n: int) -> pd.Series:
    """Annualised close-to-close volatility, fraction (0.35 = 35%)."""
    r = np.log(c / c.shift(1))
    return r.rolling(n, min_periods=n).std(ddof=1) * np.sqrt(252.0)


def pct_rank(s: pd.Series, n: int) -> pd.Series:
    """Percentile (0-100) of the latest value inside its trailing n-bar window (inclusive)."""
    def _rank(w: np.ndarray) -> float:
        x = w[-1]
        if np.isnan(x):
            return np.nan
        w = w[~np.isnan(w)]
        return 100.0 * (np.sum(w <= x) - 1) / max(len(w) - 1, 1)
    return s.rolling(n, min_periods=max(20, n // 4)).apply(_rank, raw=True)


# --------------------------------------------------------------------------- momentum
def rsi(c: pd.Series, n: int = 14) -> pd.Series:
    d = c.diff()
    gain = d.clip(lower=0.0)
    loss = (-d).clip(lower=0.0)
    gain.iloc[0] = np.nan
    loss.iloc[0] = np.nan
    ag, al = rma(gain, n), rma(loss, n)
    out = 100.0 - 100.0 / (1.0 + ag / al)
    out = out.where(al != 0.0, 100.0)
    out = out.where(~((al == 0.0) & (ag == 0.0)), 50.0)
    return out.where(ag.notna())


def macd(c: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = ema(c, fast) - ema(c, slow)
    sig = ema(line, signal)
    return pd.DataFrame({"macd": line, "macd_signal": sig, "macd_hist": line - sig})


def stochastic(h, l, c, n: int = 14, smooth_k: int = 3, smooth_d: int = 3) -> pd.DataFrame:
    hh = h.rolling(n, min_periods=n).max()
    ll = l.rolling(n, min_periods=n).min()
    rng = hh - ll
    raw = (100.0 * (c - ll) / rng).where(rng > 0, 50.0).where(hh.notna())
    k = sma(raw, smooth_k)
    return pd.DataFrame({"stoch_k": k, "stoch_d": sma(k, smooth_d)})


def adx(h, l, c, n: int = 14) -> pd.DataFrame:
    up = h.diff()
    dn = -l.diff()
    plus_dm = up.where((up > dn) & (up > 0), 0.0)
    minus_dm = dn.where((dn > up) & (dn > 0), 0.0)
    plus_dm.iloc[0] = np.nan
    minus_dm.iloc[0] = np.nan
    tr = true_range(h, l, c)
    tr.iloc[0] = np.nan
    atr_n = rma(tr, n)
    pdi = 100.0 * rma(plus_dm, n) / atr_n
    mdi = 100.0 * rma(minus_dm, n) / atr_n
    s = pdi + mdi
    dx = (100.0 * (pdi - mdi).abs() / s).where(s > 0, 0.0).where(s.notna())
    return pd.DataFrame({"plus_di": pdi, "minus_di": mdi, "adx": rma(dx, n)})


def roc(c: pd.Series, n: int) -> pd.Series:
    """Rate of change as a fraction (0.12 = +12%)."""
    return c / c.shift(n) - 1.0


# --------------------------------------------------------------------------- bands
def bollinger(c: pd.Series, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    mid = sma(c, n)
    sd = c.rolling(n, min_periods=n).std(ddof=0)
    up, lo = mid + k * sd, mid - k * sd
    width = up - lo
    return pd.DataFrame({
        "bb_mid": mid, "bb_upper": up, "bb_lower": lo,
        "bb_pctb": ((c - lo) / width).where(width > 0, 0.5).where(mid.notna()),
        "bb_bandwidth": (width / mid).where(mid > 0),
    })


def keltner(h, l, c, n: int = 20, atr_n: int = 20, k: float = 1.5) -> pd.DataFrame:
    mid = ema(c, n)
    a = atr(h, l, c, atr_n)
    return pd.DataFrame({"kc_mid": mid, "kc_upper": mid + k * a, "kc_lower": mid - k * a})


# --------------------------------------------------------------------------- volume
def obv(c: pd.Series, v: pd.Series) -> pd.Series:
    return (np.sign(c.diff()).fillna(0.0) * v).cumsum()


def close_location_value(h, l, c) -> pd.Series:
    rng = h - l
    return (((c - l) - (h - c)) / rng).where(rng > 0, 0.0)


def ad_line(h, l, c, v) -> pd.Series:
    return (close_location_value(h, l, c) * v).cumsum()


def cmf(h, l, c, v, n: int = 20) -> pd.Series:
    mfv = close_location_value(h, l, c) * v
    vs = v.rolling(n, min_periods=n).sum()
    return (mfv.rolling(n, min_periods=n).sum() / vs).where(vs > 0)


def rvol(v: pd.Series, n: int = 50) -> pd.Series:
    """Today's volume / mean volume of the previous n sessions (today excluded)."""
    base = v.shift(1).rolling(n, min_periods=n).mean()
    return (v / base).where(base > 0)


def up_down_volume_ratio(c: pd.Series, v: pd.Series, n: int = 50, cap: float = 5.0) -> pd.Series:
    d = c.diff()
    upv = v.where(d > 0, 0.0).rolling(n, min_periods=n).sum()
    dnv = v.where(d < 0, 0.0).rolling(n, min_periods=n).sum()
    ratio = (upv / dnv).where(dnv > 0, cap).clip(upper=cap)
    return ratio.where(upv.notna())


def anchored_vwap(h, l, c, v, anchor_pos: int) -> pd.Series:
    """VWAP of typical price from positional index ``anchor_pos`` (inclusive) to each later bar."""
    tp = (h + l + c) / 3.0
    out = pd.Series(np.nan, index=c.index, dtype=float)
    if anchor_pos is None or anchor_pos < 0 or anchor_pos >= len(c):
        return out
    vv = v.iloc[anchor_pos:].fillna(0.0)
    if float(vv.sum()) <= 0.0:                       # missing volume: equal-weighted fallback
        out.iloc[anchor_pos:] = tp.iloc[anchor_pos:].expanding().mean().to_numpy()
        return out
    cum_v = vv.cumsum()
    cum_pv = (tp.iloc[anchor_pos:] * vv).cumsum()
    out.iloc[anchor_pos:] = (cum_pv / cum_v.where(cum_v > 0)).to_numpy()
    return out


# --------------------------------------------------------------------------- frames
def weekly_bars(px: pd.DataFrame) -> pd.DataFrame:
    """Daily -> weekly (weeks end Friday). The current, possibly partial, week is the last row.

    The row label is the last *trading* date of each week (never a future date).
    """
    idx = px.index
    key = idx.tz_localize(None).to_period("W-FRI") if idx.tz is not None else idx.to_period("W-FRI")
    g = px.groupby(key)
    wk = pd.DataFrame({
        "Open": g["Open"].first(), "High": g["High"].max(), "Low": g["Low"].min(),
        "Close": g["Close"].last(), "Volume": g["Volume"].sum(),
    })
    wk.index = pd.DatetimeIndex(g["Close"].apply(lambda s: s.index[-1]).to_numpy())
    wk["n_sessions"] = g["Close"].count().to_numpy()
    return wk


def compute_indicators(px: pd.DataFrame, tr_close: pd.Series) -> pd.DataFrame:
    """All per-bar daily indicators used downstream.

    px        split-adjusted OHLCV (levels, ATR, oscillators are in *traded* price space)
    tr_close  total-return close (split + dividend adjusted) for return-type measures
    """
    o, h, l, c, v = px["Open"], px["High"], px["Low"], px["Close"], px["Volume"]
    has_vol = bool(v.notna().any() and (v.fillna(0) > 0).sum() >= 0.8 * len(v))
    ind = pd.DataFrame(index=px.index)
    for n in (20, 50, 100, 150, 200):
        ind[f"sma{n}"] = sma(c, n)
    for n in (9, 21, 50):
        ind[f"ema{n}"] = ema(c, n)
    ind = ind.join(macd(c))
    ind["rsi14"] = rsi(c, 14)
    ind = ind.join(stochastic(h, l, c))
    ind = ind.join(adx(h, l, c, 14))
    ind["atr14"] = atr(h, l, c, 14)
    ind["atr_pct"] = 100.0 * ind["atr14"] / c
    ind["atr_pct_med63"] = ind["atr_pct"].rolling(63, min_periods=20).median()
    ind["atr_pct_rank252"] = pct_rank(ind["atr_pct"], 252)
    ind = ind.join(bollinger(c))
    ind["bb_bw_rank126"] = pct_rank(ind["bb_bandwidth"], 126)
    ind = ind.join(keltner(h, l, c))
    ind["squeeze_on"] = (ind["bb_upper"] < ind["kc_upper"]) & (ind["bb_lower"] > ind["kc_lower"])
    if has_vol:
        ind["obv"] = obv(c, v)
        ind["ad_line"] = ad_line(h, l, c, v)
        ind["cmf20"] = cmf(h, l, c, v, 20)
        ind["rvol50"] = rvol(v, 50)
        ind["vol_sma50"] = sma(v, 50)
        ind["udvr50"] = up_down_volume_ratio(c, v, 50)
        vs = v.rolling(50, min_periods=50).sum()
        ind["obv_slope50"] = ((ind["obv"] - ind["obv"].shift(50)) / vs).where(vs > 0)
        ind["ad_slope50"] = ((ind["ad_line"] - ind["ad_line"].shift(50)) / vs).where(vs > 0)
    else:
        for k in ("obv", "ad_line", "cmf20", "rvol50", "vol_sma50", "udvr50", "obv_slope50", "ad_slope50"):
            ind[k] = np.nan
    for name, n in (("roc21", 21), ("roc63", 63), ("roc126", 126), ("roc189", 189), ("roc252", 252)):
        ind[name] = roc(tr_close, n)
    ind["mom_12_1"] = tr_close.shift(21) / tr_close.shift(252) - 1.0
    ind["hi252"] = h.rolling(252, min_periods=20).max()
    ind["lo252"] = l.rolling(252, min_periods=20).min()
    ind["dist_hi252"] = c / ind["hi252"] - 1.0
    ind["dist_lo252"] = c / ind["lo252"] - 1.0
    rng = ind["hi252"] - ind["lo252"]
    ind["range_pos252"] = ((c - ind["lo252"]) / rng).where(rng > 0)
    ind["ath"] = h.cummax()
    peak = tr_close.rolling(252, min_periods=20).max()
    ind["drawdown252"] = tr_close / peak - 1.0
    ind["max_dd252"] = ind["drawdown252"].rolling(252, min_periods=20).min()
    ind["rvol_21"] = realised_vol(tr_close, 21)
    ind["rvol_63"] = realised_vol(tr_close, 63)
    ind["ext21_atr"] = (c - ind["ema21"]) / ind["atr14"]
    ind["ext50_atr"] = (c - ind["sma50"]) / ind["atr14"]
    ind["ext200_atr"] = (c - ind["sma200"]) / ind["atr14"]
    ind["ext50_pct"] = c / ind["sma50"] - 1.0
    ind["ext200_pct"] = c / ind["sma200"] - 1.0
    pc = c.shift(1)
    patr = ind["atr14"].shift(1)
    ind["gap_pct"] = o / pc - 1.0
    ind["gap_atr"] = (o - pc) / patr
    ind["true_gap_up"] = l > h.shift(1)
    ind["true_gap_down"] = h < l.shift(1)
    ind["chg_atr"] = (c - pc) / patr
    return ind


def relative_strength(tr_close: pd.Series, bench_tr: pd.Series | None) -> pd.DataFrame | None:
    """Ratio line vs a benchmark and its derived measures. None when no benchmark."""
    if bench_tr is None or len(bench_tr) == 0:
        return None
    a = tr_close.copy()
    a.index = a.index.tz_localize(None).normalize() if a.index.tz is not None else a.index.normalize()
    b = bench_tr.copy()
    b.index = b.index.tz_localize(None).normalize() if b.index.tz is not None else b.index.normalize()
    b = b[~b.index.duplicated(keep="last")].reindex(a.index, method="ffill", limit=3)
    ratio = a / b
    out = pd.DataFrame({"rs_ratio": ratio})
    out["rs_sma50"] = sma(ratio, 50)
    out["rs_sma50_slope21"] = out["rs_sma50"] / out["rs_sma50"].shift(21) - 1.0
    mx = ratio.rolling(252, min_periods=60).max()
    mn = ratio.rolling(252, min_periods=60).min()
    out["rs_pos252"] = (100.0 * (ratio - mn) / (mx - mn)).where(mx > mn)
    out["rs_from_high252"] = ratio / mx - 1.0

    def blend(s: pd.Series) -> pd.Series:
        return 0.4 * roc(s, 63) + 0.2 * roc(s, 126) + 0.2 * roc(s, 189) + 0.2 * roc(s, 252)

    out["rs_excess"] = 100.0 * (blend(a) - blend(b))            # percentage points
    out["rs_excess_63"] = 100.0 * (roc(a, 63) - roc(b, 63))
    out.index = tr_close.index
    return out


def interp_curve(x: float | None, curve: list[tuple[float, float]]) -> float | None:
    """Piecewise-linear score curve, clamped at both ends. None/NaN in -> None out."""
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return None
    xs = [p[0] for p in curve]
    ys = [p[1] for p in curve]
    return float(np.interp(float(x), xs, ys))
