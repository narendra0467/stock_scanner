"""All tunable constants of the technical engine (spec 03_technicals.md, section H).

Every number the spec calls a "default" lives here and nowhere else.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TechConfig:
    # ---- history requirements -------------------------------------------------
    min_bars_any: int = 60            # below this: no technical analysis at all
    min_bars_full: int = 200          # below this: "young" mode (no SMA200 logic)
    max_bars: int = 2520              # only the last 10 years are used

    # ---- volatility reference -------------------------------------------------
    atr_n: int = 14
    atr_ref_window: int = 63          # median ATR% window used for thresholds

    # ---- pivots / swings ------------------------------------------------------
    pivot_k_minor: int = 5
    pivot_k_major: int = 10
    pivot_k_weekly: int = 3
    pivot_lookback_daily: int = 504
    pivot_lookback_weekly: int = 260
    zigzag_atr_mult: float = 4.0      # reversal threshold = mult * median ATR%
    zigzag_min_pct: float = 0.06
    zigzag_max_pct: float = 0.25

    # ---- pivot zone clustering ------------------------------------------------
    cluster_tol_atr: float = 0.5      # single-linkage gap
    cluster_tol_min_pct: float = 0.004
    zone_max_width_atr: float = 1.0
    recency_half_life_minor: float = 126.0
    recency_half_life_major: float = 189.0
    recency_half_life_weekly: float = 378.0
    tf_weight_minor: float = 1.0
    tf_weight_major: float = 1.5
    tf_weight_weekly: float = 2.0
    pivot_pts_scale: float = 2.5
    chop_lookback: int = 30
    chop_decay: float = 0.8
    chop_floor: float = 0.3
    avwap_mature_bars: int = 20
    role_reversal_bonus: float = 10.0
    level_window_pct: float = 0.40    # levels further than this from price are dropped

    # ---- volume profile -------------------------------------------------------
    profile_lookback: int = 252
    profile_bins: int = 60
    value_area_pct: float = 0.70
    hvn_min_ratio: float = 1.25

    # ---- gaps -----------------------------------------------------------------
    gap_min_atr: float = 1.0
    gap_lookback: int = 252

    # ---- fibonacci / swings ---------------------------------------------------
    fib_lookback: int = 252

    # ---- level thresholds -----------------------------------------------------
    meaningful_strength: float = 50.0
    strong_strength: float = 70.0

    # ---- regime ---------------------------------------------------------------
    slope50_bars: int = 10
    slope200_bars: int = 21
    slope50_flat_k: float = 0.25      # flat band = k * median ATR%
    slope200_flat_k: float = 0.20

    # ---- setup thresholds -----------------------------------------------------
    ext50_extended_atr: float = 4.0
    ext21_extended_atr: float = 2.5
    rsi_overbought: float = 75.0
    rsi_capitulation: float = 32.0
    at_support_above_atr: float = 0.75   # close within this many ATR above a zone = "at support"
    at_support_below_atr: float = 0.5
    base_min_bars: int = 15
    base_max_bars: int = 325
    base_depth_k: float = 6.0            # max depth = clamp(k * ATR%, 10%, 35%)
    base_prox_atr: float = 2.0           # close within this of the pivot
    breakout_recent_bars: int = 5
    breakout_max_ext_atr: float = 1.5
    breakout_min_rvol: float = 1.4
    capitulation_min_dd_k: float = 6.0   # drawdown >= max(20%, k * ATR%)
    range_min_width_atr: float = 5.0
    range_buy_fraction: float = 0.33

    # ---- trade plan -----------------------------------------------------------
    entry_front_run_atr: float = 0.15
    entry_dist_penalty: float = 5.0      # strength points per ATR of distance
    max_entry_dist_atr: float = 6.0      # deeper than this -> wait
    max_entry_dist_pct: float = 0.20
    stop_buffer_atr: float = 0.5
    stop_buffer_atr_highvol: float = 0.75
    stop_merge_atr: float = 1.0          # a support this close below the stop structure is absorbed
    stop_absorb_max_atr: float = 1.5     # ...provided its low is no further than this below the structure
    stop_absorb_min_strength: float = 30.0
    min_stop_atr: float = 1.25
    min_stop_pct: float = 0.015
    max_stop_atr: float = 3.5
    max_stop_pct: float = 0.12
    hard_max_stop_pct: float = 0.15
    tp_min_dist_atr: float = 0.5         # resistance closer than this to entry is ignored
    tp_gap_atr: float = 1.0              # min spacing between consecutive targets
    tp_sell_before_atr: float = 0.10     # target is placed this far in front of the level
    min_rr_tp1: float = 1.5
    min_rr_tp2: float = 2.5
    min_rr_tp1_risk_off: float = 2.0
    tp1_r_fallback: float = 2.0
    tp2_r_fallback: float = 3.5
    tp3_r_fallback: float = 5.0
    tp3_max_pct: float = 0.60
    breakout_buffer_atr: float = 0.10
    breakout_chase_atr: float = 0.75
    plan_valid_sessions: int = 10

    # ---- sizing ---------------------------------------------------------------
    account_size: float = 100_000.0
    risk_pct: float = 0.01
    max_position_pct: float = 0.20
    max_adv_pct: float = 0.01            # of 20-day median share volume
    min_size_factor: float = 0.25

    # ---- situational adjustments ----------------------------------------------
    earnings_blackout_sessions: int = 3  # <= this: wait
    earnings_caution_sessions: int = 10  # <= this: half size
    shock_bar_atr: float = 2.0           # |close-to-close| in prior-ATR units
    gap_today_atr: float = 1.0
    vol_extreme_pctile: float = 90.0     # ATR% percentile over 252 bars
    vol_extreme_atr_pct: float = 6.0
    risk_off_vix: float = 25.0

    # ---- liquidity / hygiene ----------------------------------------------------
    min_price: float = 1.00
    min_dollar_vol_plan: float = 500_000.0     # 20-day median
    min_dollar_vol_ok: float = 5_000_000.0
    stale_business_days: int = 3


DEFAULT = TechConfig()
