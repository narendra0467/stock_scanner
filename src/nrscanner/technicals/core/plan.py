"""Trade-plan construction (spec section D)."""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

import numpy as np
import pandas as pd

from .config import TechConfig
from .levels import LevelSet, Zone
from .regime import Classification


# --------------------------------------------------------------------------- ticks
def tick_size(price: float, country: str) -> float:
    """Minimum price increment. US: Reg NMS rule 612. CA: UMIR 6.1."""
    if country == "CA":
        return 0.005 if price < 0.50 else 0.01
    return 0.0001 if price < 1.00 else 0.01


def round_tick(price: float, country: str, mode: str) -> float:
    t = tick_size(price, country)
    q = price / t
    if mode == "down":
        q = math.floor(q + 1e-9)
    elif mode == "up":
        q = math.ceil(q - 1e-9)
    else:
        q = math.floor(q + 0.5)
    return round(q * t, 4)


# --------------------------------------------------------------------------- containers
@dataclass
class TradePlan:
    setup: str
    entry_type: str                         # limit_pullback | buy_stop_breakout | market | wait
    buy_zone_low: float | None = None
    buy_zone_high: float | None = None
    entry: float | None = None
    stop: float | None = None
    tp1: float | None = None
    tp2: float | None = None
    tp3: float | None = None
    rr1: float | None = None
    rr2: float | None = None
    rr3: float | None = None
    risk_per_share: float | None = None
    risk_pct: float | None = None           # (entry - stop) / entry
    stop_atr: float | None = None
    entry_dist_pct: float | None = None     # entry vs last close
    shares: int | None = None
    position_value: float | None = None
    risk_amount: float | None = None
    size_factor: float = 1.0
    binding_cap: str | None = None
    horizon_sessions_tp1: int | None = None
    horizon_sessions_tp2: int | None = None
    valid_sessions: int | None = None
    wait_reason: str | None = None
    triggers: list[dict] = field(default_factory=list)
    invalidation: list[str] = field(default_factory=list)
    management: list[str] = field(default_factory=list)
    adjustments: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    reasoning: list[str] = field(default_factory=list)
    levels_used: list[dict] = field(default_factory=list)
    preview: "TradePlan | None" = None      # what the plan would be once a wait condition clears
    reference: "TradePlan | None" = None    # wait plans: where buy / stop / targets would sit at the nearest support
    rise: "TradePlan | None" = None         # the other way in: what to do if the price rises instead of dipping
    risk_limit_pct: float | None = None     # reference only: the largest stop distance a real plan may have
    rr_required: float | None = None        # reference only: the reward-to-risk a real plan must reach at TP1


@dataclass
class Context:
    close: float
    atr: float
    country: str
    cfg: TechConfig
    ls: LevelSet
    cls: Classification
    min_rr1: float
    stop_buf: float
    fair_value: float | None
    analyst_target: float | None


# --------------------------------------------------------------------------- level helpers
def _zone_dict(role: str, z: Zone | None, price: float | None = None, note: str = "") -> dict:
    if z is None:
        return dict(role=role, price=price, low=price, high=price, strength=None, sources=[note] if note else [])
    return dict(role=role, price=round(z.price, 4), low=round(z.low, 4), high=round(z.high, 4),
                strength=round(z.strength, 1), sources=z.sources)


def _structure_stop(ctx: Context, entry: float, zone_low: float, extra_low: float | None = None,
                    absorb: bool = True) -> tuple[float, float, list[str]]:
    """Stop below structure. Returns (stop, structure_price, notes)."""
    cfg, atr = ctx.cfg, ctx.atr
    struct = zone_low
    notes: list[str] = []
    if extra_low is not None and struct - cfg.stop_merge_atr * atr <= extra_low < struct:
        struct = extra_low
        notes.append(f"reaction low {extra_low:.2f} absorbed into the stop structure")
    if absorb:
        # a stop resting just above another support is the classic stop-run location: go under that one too
        lower = [z for z in ctx.ls.zones
                 if z.price < struct and z.high >= struct - cfg.stop_merge_atr * atr
                 and z.low >= struct - cfg.stop_absorb_max_atr * atr and z.strength >= cfg.stop_absorb_min_strength]
        if lower:
            z2 = min(lower, key=lambda z: z.low)
            if z2.low < struct:
                struct = z2.low
                notes.append(f"support {z2.low:.2f}-{z2.high:.2f} lies within {cfg.stop_merge_atr:g} ATR below the "
                             f"entry zone: stop placed under it")
    return struct - ctx.stop_buf * atr, struct, notes


def _risk_bounds(ctx: Context, entry: float) -> tuple[float, float] | None:
    cfg, atr = ctx.cfg, ctx.atr
    rmin = max(cfg.min_stop_atr * atr, cfg.min_stop_pct * entry)
    rmax = min(cfg.max_stop_atr * atr, cfg.max_stop_pct * entry)
    if rmin > rmax:
        rmax = rmin
    if rmax > cfg.hard_max_stop_pct * entry:
        return None                                         # volatility too high for a defined-risk entry
    return rmin, rmax


def _target_ladder(ctx: Context, entry: float) -> list[tuple[float, Zone, int]]:
    """(target price, zone, tier) for every zone above the entry; tier 1 = meaningful resistance,
    tier 2 = projection (fib extension / measured move / external anchor)."""
    cfg, atr = ctx.cfg, ctx.atr
    out = []
    for z in ctx.ls.zones:
        if z.side != "resistance" or z.price <= entry:       # supports above a deeper entry are not targets
            continue
        tp = z.low - cfg.tp_sell_before_atr * atr
        if z.strength >= cfg.meaningful_strength:
            out.append((tp, z, 1))                           # may be <= entry: "entry sits under resistance"
        elif z.families & {"projection"} and tp >= entry + cfg.tp_min_dist_atr * atr:
            out.append((tp, z, 2))
    return sorted(out, key=lambda x: x[0])


def _pick_targets(ctx: Context, entry: float, stop: float, measured: float | None = None):
    """Returns ((tp1, z1, how1), (tp2, ...), (tp3, ...)). `how` in {resistance, projection, r_multiple, anchor}."""
    cfg, atr = ctx.cfg, ctx.atr
    risk = entry - stop
    ladder = _target_ladder(ctx, entry)
    cap = entry * (1.0 + cfg.tp3_max_pct)

    def nearest(min_price: float, tiers: tuple[int, ...], min_strength: float = 0.0):
        for tp, z, tier in ladder:
            if tier in tiers and tp >= min_price and tp <= cap and z.strength >= min_strength:
                return tp, z
        return None

    # ---- TP1: nearest meaningful resistance; blue sky -> projection >= min R:R; else R-multiple
    got = nearest(-math.inf, (1,))
    if got:
        t1 = (got[0], got[1], "resistance")
    else:
        proj = [p for p in ([measured] if measured else []) if p >= entry + ctx.min_rr1 * risk]
        g2 = nearest(entry + ctx.min_rr1 * risk, (2,))
        cands = proj + ([g2[0]] if g2 else [])
        r_mult = entry + cfg.tp1_r_fallback * risk
        if cands and min(cands) <= entry + 2 * cfg.tp1_r_fallback * risk:
            t1 = (min(cands), g2[1] if g2 and g2[0] == min(cands) else None, "projection")
        else:
            t1 = (r_mult, None, "r_multiple")

    # ---- TP2: next meaningful resistance beyond TP1, else projection, else R-multiple
    floor2 = max(t1[0], entry) + max(cfg.tp_gap_atr * atr, 0.5 * risk)
    got = nearest(floor2, (1,), cfg.strong_strength) or nearest(floor2, (1,))
    if got:
        t2 = (got[0], got[1], "resistance")
    else:
        cands = [(measured, None)] if measured and measured >= floor2 else []
        g2 = nearest(floor2, (2,))
        if g2:
            cands.append(g2)
        if cands:
            tp, z = min(cands, key=lambda x: x[0])
            t2 = (tp, z, "projection")
        else:
            t2 = (max(floor2, entry + cfg.tp2_r_fallback * risk), None, "r_multiple")

    # ---- TP3: fundamental / analyst anchor, else strong resistance, else projection, else R-multiple
    floor3 = t2[0] + max(cfg.tp_gap_atr * atr, 0.5 * risk)
    anchors = [(p, n) for p, n in ((ctx.fair_value, "fair_value"), (ctx.analyst_target, "analyst_target"))
               if p and floor3 <= p <= cap]
    if anchors:
        p, n = min(anchors, key=lambda x: x[0])
        t3 = (p, None, f"anchor:{n}")
    else:
        got = nearest(floor3, (1,), cfg.strong_strength - 10.0) or nearest(floor3, (2,))
        if got:
            t3 = (got[0], got[1], "resistance" if got[1].strength >= cfg.meaningful_strength else "projection")
        else:
            t3 = (min(max(floor3, entry + cfg.tp3_r_fallback * risk), max(cap, floor3)), None, "r_multiple")
    return t1, t2, t3


# --------------------------------------------------------------------------- candidate builders
def _assemble(ctx: Context, setup: str, entry_type: str, entry: float, stop: float, zone_lo: float,
              zone_hi: float, struct: float, entry_zone: Zone | None, measured: float | None,
              notes: list[str]) -> TradePlan | None:
    c = ctx.country
    entry = round_tick(entry, c, "up" if entry_type == "buy_stop_breakout" else "down")
    stop = round_tick(stop, c, "down")
    if stop >= entry:
        return None
    t1, t2, t3 = _pick_targets(ctx, entry, stop, measured)
    tps = [round_tick(t[0], c, "down") for t in (t1, t2, t3)]
    tick = tick_size(entry, c)
    for i in (1, 2):                                        # enforce strict ordering after rounding
        if tps[i] <= tps[i - 1]:
            tps[i] = round_tick(tps[i - 1] + max(tick, 0.5 * (entry - stop)), c, "up")
    if not (stop < entry < tps[0] < tps[1] < tps[2]):
        return None
    risk = entry - stop
    p = TradePlan(setup=setup, entry_type=entry_type,
                  buy_zone_low=round_tick(min(zone_lo, entry), c, "down"),
                  buy_zone_high=round_tick(max(zone_hi, entry), c, "up"),
                  entry=entry, stop=stop, tp1=tps[0], tp2=tps[1], tp3=tps[2],
                  rr1=round((tps[0] - entry) / risk, 2), rr2=round((tps[1] - entry) / risk, 2),
                  rr3=round((tps[2] - entry) / risk, 2),
                  risk_per_share=round(risk, 4), risk_pct=round(risk / entry, 4),
                  stop_atr=round(risk / ctx.atr, 2), entry_dist_pct=round(entry / ctx.close - 1.0, 4))
    p.reasoning += notes
    p.levels_used.append(_zone_dict("entry", entry_zone, entry))
    p.levels_used.append(dict(role="stop_structure", price=round(struct, 4), low=round(struct, 4),
                              high=round(struct, 4), strength=None, sources=["structure low"]))
    for name, t in (("tp1", t1), ("tp2", t2), ("tp3", t3)):
        d = _zone_dict(name, t[1], t[0], t[2])
        d["method"] = t[2]
        p.levels_used.append(d)
    return p


def _limit_at_zone(ctx: Context, setup: str, z: Zone, at_support: bool, extra_low: float | None = None):
    """Try a pullback/at-support entry against zone z. Returns (plan | None, reason, e_max)."""
    cfg, atr, close = ctx.cfg, ctx.atr, ctx.close
    entry = min(close, z.high + cfg.entry_front_run_atr * atr)
    for absorb in (True, False):
        stop, struct, notes = _structure_stop(ctx, entry, z.low, extra_low if at_support else None, absorb)
        bounds = _risk_bounds(ctx, entry)
        if bounds is None:
            return None, "volatility_untradeable", None
        rmin, rmax = bounds
        risk = entry - stop
        if risk < rmin:
            stop = entry - rmin
            notes.append(f"stop widened to the minimum distance ({cfg.min_stop_atr:g} ATR / {cfg.min_stop_pct:.1%})")
        if entry - stop <= rmax:
            break
    else:
        notes = list(notes)
    if entry - stop > rmax:
        lowered = stop + rmax                                 # buy deeper inside the zone instead of tightening the stop
        if lowered >= z.low:
            entry = lowered
            notes.append("entry lowered inside the zone so that the structural stop fits the maximum risk")
        else:
            return None, "stop_too_wide", None
    t1, _, _ = _pick_targets(ctx, entry, stop)
    rr1 = (t1[0] - entry) / (entry - stop)
    e_max = None
    if rr1 < ctx.min_rr1:
        e_max = (t1[0] + ctx.min_rr1 * stop) / (1.0 + ctx.min_rr1)
        if e_max >= z.low and e_max - stop >= rmin:
            notes.append(f"entry lowered from {entry:.2f} to {e_max:.2f} to reach R:R {ctx.min_rr1:g} to TP1")
            entry = e_max
        else:
            return None, "rr_insufficient", e_max
    etype = "market" if abs(entry - close) < tick_size(close, ctx.country) / 2 else "limit_pullback"
    plan = _assemble(ctx, setup, etype, entry, stop, max(z.low, stop + tick_size(entry, ctx.country)),
                     min(max(z.high, entry), close), struct, z, None, notes)
    if plan is None:
        return None, "inconsistent", e_max
    if plan.rr1 < ctx.min_rr1 - 0.02:
        return None, "rr_insufficient", e_max
    return plan, "ok", e_max


def _pullback_plan(ctx: Context, setup: str, dmin: float, first: Zone | None, extra_low: float | None):
    """Walk support zones from nearest to deepest; first zone that yields a valid plan wins."""
    cfg, atr, close = ctx.cfg, ctx.atr, ctx.close
    tried: list[tuple[Zone, str, float | None]] = []
    order: list[tuple[Zone, bool]] = []
    if first is not None:
        order.append((first, True))
    for z in ctx.ls.supports:
        if first is not None and z is first:
            continue
        depth = (close - z.high) / atr
        if z.strength < cfg.meaningful_strength + 10.0 or depth < dmin:
            continue
        if first is not None and z.price >= first.price:
            continue
        order.append((z, False))
    for z, at_sup in order:
        depth_atr = (close - z.high) / atr
        if depth_atr > cfg.max_entry_dist_atr or 1.0 - z.high / close > cfg.max_entry_dist_pct:
            tried.append((z, "too_far", None))
            break
        plan, why, e_max = _limit_at_zone(ctx, setup, z, at_sup, extra_low)
        if plan is not None:
            plan.reasoning = [f"nearer support {t.low:.2f}-{t.high:.2f} (strength {t.strength:.0f}) skipped: {w}"
                              for t, w, _ in tried] + plan.reasoning
            return plan, tried
        tried.append((z, why, e_max))
        if why == "volatility_untradeable":
            break
    return None, tried


def _breakout_plan(ctx: Context, setup: str, px: pd.DataFrame) -> tuple[TradePlan | None, str]:
    cfg, atr, close, base = ctx.cfg, ctx.atr, ctx.close, ctx.cls.base
    piv = base["pivot"]
    tick = tick_size(piv, ctx.country)
    entry = piv + max(cfg.breakout_buffer_atr * atr, tick)
    low10 = float(px["Low"].iloc[-10:].min())
    stop = low10 - ctx.stop_buf * atr
    bounds = _risk_bounds(ctx, entry)
    if bounds is None:
        return None, "volatility_untradeable"
    rmin, rmax = bounds
    notes = [f"buy-stop above the base pivot {piv:.2f} ({base['length']} bars, depth {base['depth']:.1%})"]
    struct = low10
    if entry - stop < rmin:
        stop = entry - rmin
    elif entry - stop > rmax:
        stop = entry - rmax
        struct = stop
        notes.append("structural stop (10-bar low) is wider than the maximum risk: volatility stop used instead")
    measured = piv + (piv - base["low"])
    plan = _assemble(ctx, setup, "buy_stop_breakout", entry, stop, entry, entry + cfg.breakout_chase_atr * atr,
                     struct, None, measured, notes)
    if plan is None:
        return None, "inconsistent"
    if plan.rr1 < ctx.min_rr1 - 0.02:
        return None, "rr_insufficient"
    plan.levels_used[0] = dict(role="entry", price=round(piv, 4), low=round(piv, 4), high=round(piv, 4),
                               strength=None, sources=["base_pivot"])
    plan.triggers.append(dict(kind="breakout_confirmation", price=plan.entry,
                              text=f"valid only if the breakout session trades >= {cfg.breakout_min_rvol:g}x its "
                                   f"50-day average volume and closes above {piv:.2f}; otherwise exit at the close"))
    return plan, "ok"


def _retest_plan(ctx: Context, setup: str, px: pd.DataFrame) -> tuple[TradePlan | None, str]:
    cfg, atr, close, base = ctx.cfg, ctx.atr, ctx.close, ctx.cls.base
    piv = base["pivot"]
    entry = min(close, piv + 0.5 * atr)
    bpos = base["breakout_pos"]
    blow = float(px["Low"].iloc[bpos:].min())
    struct = min(blow, piv - 0.5 * atr)
    stop = struct - ctx.stop_buf * atr
    bounds = _risk_bounds(ctx, entry)
    if bounds is None:
        return None, "volatility_untradeable"
    rmin, rmax = bounds
    notes = [f"breakout {base['bars_ago']} bars ago above {piv:.2f}; buy the retest of the pivot, not the extension"]
    if entry - stop < rmin:
        stop = entry - rmin
    elif entry - stop > rmax:
        stop = entry - rmax
        struct = stop
        notes.append("structural stop wider than the maximum risk: volatility stop used instead")
    measured = piv + (piv - base["low"])
    etype = "market" if abs(entry - close) < tick_size(close, ctx.country) / 2 else "limit_pullback"
    plan = _assemble(ctx, setup, etype, entry, stop, piv, max(entry, piv + 0.5 * atr), struct, None, measured, notes)
    if plan is None:
        return None, "inconsistent"
    if plan.rr1 < ctx.min_rr1 - 0.02:
        return None, "rr_insufficient"
    plan.levels_used[0] = dict(role="entry", price=round(piv, 4), low=round(piv, 4), high=round(piv + 0.5 * atr, 4),
                               strength=None, sources=["base_pivot (role reversal)"])
    return plan, "ok"


def _capitulation_plan(ctx: Context, px: pd.DataFrame) -> tuple[TradePlan | None, str]:
    cfg, atr, z = ctx.cfg, ctx.atr, ctx.cls.support_zone
    trig = float(px["High"].iloc[-2:].max())
    entry = trig + max(cfg.breakout_buffer_atr * atr, tick_size(trig, ctx.country))
    ll5 = float(px["Low"].iloc[-5:].min())
    struct = min(ll5, z.low)
    stop = struct - ctx.stop_buf * atr
    bounds = _risk_bounds(ctx, entry)
    if bounds is None:
        return None, "volatility_untradeable"
    rmin, rmax = bounds
    if entry - stop < rmin:
        stop = entry - rmin
    elif entry - stop > rmax:
        return None, "stop_too_wide"
    notes = [f"oversold into strong support {z.price:.2f} (strength {z.strength:.0f}); entry only on a reversal "
             f"through the two-bar high {trig:.2f}"]
    plan = _assemble(ctx, "capitulation_at_support", "buy_stop_breakout", entry, stop, entry,
                     entry + cfg.breakout_chase_atr * atr, struct, z, None, notes)
    if plan is None:
        return None, "inconsistent"
    if plan.rr1 < ctx.min_rr1 - 0.02:
        return None, "rr_insufficient"
    return plan, "ok"


RISE_SETUPS_OFF = ("downtrend", "breakdown", "capitulation_at_support", "insufficient_history")
RISE_WAITS = ("too_far", "rr_insufficient", "stop_too_wide", "no_support_in_reach", "inconsistent")
RISE_MIN_RR = 1.0                       # the first target must be at least as far above the buy as the stop is below


def _rise_plan(ctx: Context, setup: str, px: pd.DataFrame) -> TradePlan | None:
    """The other way in, for when the price rises instead of coming back to the buy zone: buy after a daily
    close above the nearest resistance (the 20-day high when nothing stands above), with the stop under the
    nearest support below today's price, capped at the usual maximum risk.

    Why it exists: a pullback order is never filled in the stocks that simply keep rising (walk-forward test,
    150 large US stocks, 2020-2025: the pullback price was not reached within a year in about one plan in
    four, and those stocks were a median third higher by then)."""
    cfg, atr, close, c = ctx.cfg, ctx.atr, ctx.close, ctx.country
    above = sorted((z for z in ctx.ls.resistances if z.low > close), key=lambda z: z.high)
    levels = [(z.high, f"resistance {z.low:.2f}-{z.high:.2f} ({', '.join(z.sources[:3])})") for z in above[:6]]
    if not levels:
        levels = [(max(float(px["High"].iloc[-20:].max()), close), "the 20-day high: no resistance stands above the price")]
    sup = _first_support(ctx, cfg.meaningful_strength)
    floor = sup.low if sup is not None else float(px["Low"].iloc[-10:].min())
    first: TradePlan | None = None
    for level, what in levels:                               # nearest first; skip a level with another right on top of it
        trigger = round_tick(level, c, "up")
        entry = trigger + max(cfg.breakout_buffer_atr * atr, tick_size(trigger, c))
        bounds = _risk_bounds(ctx, entry)
        if bounds is None:
            return None
        rmin, rmax = bounds
        struct, stop = floor, floor - ctx.stop_buf * atr
        notes = [f"if the price rises instead of dipping: buy only after a daily close above {trigger:.2f} ({what})"]
        if entry - stop < rmin:
            stop = entry - rmin
        elif entry - stop > rmax:
            stop = entry - rmax
            struct = stop
            notes.append("the nearest support is too far below for a stop: the maximum-risk stop is used instead")
        plan = _assemble(ctx, setup, "buy_stop_breakout", entry, stop, entry, entry + cfg.breakout_chase_atr * atr,
                         struct, None, None, notes)
        if plan is None:
            continue
        plan.triggers.append(dict(kind="close_above", price=trigger, text=f"daily close above {trigger:.2f} ({what})"))
        if plan.rr1 is not None and plan.rr1 >= RISE_MIN_RR:
            return plan                                      # there is room above this level
        first = first or plan
    return None if first is None or (first.rr1 or 0.0) < RISE_MIN_RR else first


def reference_levels(ctx: Context, setup: str, parent_reason: str | None) -> TradePlan | None:
    """Where a buyer at the nearest meaningful support would put the stop and the targets: the engine's
    own stop and target rules with the risk and reward-to-risk limits switched off.

    Never an order. A wait plan carries it so the reader can see the prices that matter, and
    ``wait_reason`` says which rule keeps them from adding up to a trade."""
    z = _first_support(ctx, ctx.cfg.meaningful_strength)
    if z is None:
        return None
    entry = min(ctx.close, z.high + ctx.cfg.entry_front_run_atr * ctx.atr)
    stop, struct, _notes = _structure_stop(ctx, entry, z.low, None, absorb=True)
    if stop <= 0 or stop >= entry:
        return None
    p = _assemble(ctx, setup, "reference", entry, stop, z.low, min(max(z.high, entry), ctx.close), struct, z, None, [])
    if p is None:
        return None
    bounds = _risk_bounds(ctx, p.entry)
    p.rr_required = ctx.min_rr1
    p.risk_limit_pct = round(bounds[1] / p.entry, 4) if bounds else None
    if bounds is None:
        p.wait_reason = "volatility_untradeable"
    elif p.entry - p.stop > bounds[1] + 1e-9:
        p.wait_reason = "stop_too_wide"
    elif p.rr1 is not None and p.rr1 < ctx.min_rr1 - 0.02:
        p.wait_reason = "rr_insufficient"
    else:
        p.wait_reason = parent_reason
    return p


# --------------------------------------------------------------------------- wait plans
def _wait(ctx: Context, setup: str, reason: str, triggers: list[dict], notes: list[str] | None = None) -> TradePlan:
    return TradePlan(setup=setup, entry_type="wait", wait_reason=reason, triggers=triggers,
                     reasoning=list(notes or []))


def _first_resistance(ctx: Context, min_strength: float | None = None) -> Zone | None:
    ms = ctx.cfg.meaningful_strength if min_strength is None else min_strength
    for z in ctx.ls.resistances:
        if z.strength >= ms and z.low > ctx.close:
            return z
    return None


def _first_support(ctx: Context, min_strength: float) -> Zone | None:
    for z in ctx.ls.supports:
        if z.strength >= min_strength and z.high < ctx.close:
            return z
    return None


def _wait_triggers(ctx: Context, tried: list[tuple[Zone, str, float | None]]) -> list[dict]:
    c = ctx.country
    trig: list[dict] = []
    res = _first_resistance(ctx)
    if res is not None:
        trig.append(dict(kind="close_above", price=round_tick(res.high, c, "up"),
                         text=f"daily close above {round_tick(res.high, c, 'up'):.2f} (resistance "
                              f"{res.low:.2f}-{res.high:.2f}: {', '.join(res.sources[:3])}) on >= "
                              f"{ctx.cfg.breakout_min_rvol:g}x average volume, then buy its retest"))
    for z, why, e_max in tried:
        if why == "rr_insufficient" and e_max is not None:
            trig.append(dict(kind="pullback_to", price=round_tick(e_max, c, "down"),
                             text=f"price at or below {round_tick(e_max, c, 'down'):.2f} while support "
                                  f"{z.low:.2f}-{z.high:.2f} still holds on a closing basis "
                                  f"(needed for R:R >= {ctx.min_rr1:g})"))
            break
    deep = _first_support(ctx, ctx.cfg.strong_strength)
    if deep is not None and not any(t["kind"] == "pullback_to" for t in trig):
        trig.append(dict(kind="pullback_to", price=round_tick(deep.high, c, "down"),
                         text=f"pullback into strong support {deep.low:.2f}-{deep.high:.2f} "
                              f"({', '.join(deep.sources[:3])}) with a bullish reversal bar"))
    return trig


def _downtrend_wait(ctx: Context, setup: str, reason: str) -> TradePlan:
    f, c, cfg = ctx.cls.features, ctx.country, ctx.cfg
    trig = []
    if not np.isnan(f["sma50"]) and ctx.close < f["sma50"]:
        trig.append(dict(kind="reclaim", price=round_tick(f["sma50"], c, "up"),
                         text=f"daily close back above the 50-day SMA ({f['sma50']:.2f}) with the 50-day rising "
                              f"(regime becomes recovery / early reversal)"))
    if not np.isnan(f["sma200"]) and ctx.close < f["sma200"]:
        trig.append(dict(kind="reclaim", price=round_tick(f["sma200"], c, "up"),
                         text=f"daily close back above the 200-day SMA ({f['sma200']:.2f})"))
    sup = _first_support(ctx, cfg.strong_strength - 5)
    if sup is not None:
        trig.append(dict(kind="capitulation", price=round_tick(sup.high, c, "down"),
                         text=f"washout into strong support {sup.low:.2f}-{sup.high:.2f} "
                              f"({', '.join(sup.sources[:3])}) with RSI(14) <= {cfg.rsi_capitulation:g}, "
                              f"then a close above the prior two-bar high"))
    return _wait(ctx, setup, reason, trig,
                 ["price is below a declining or freshly broken 200-day average: no long entry until structure repairs"])


# --------------------------------------------------------------------------- sizing / horizon
def horizon_sessions(dist_atr: float) -> int:
    """Median sessions to first touch a level dist_atr ATRs above entry (calibrated, spec D.9)."""
    return int(max(1, round(1.6 * max(dist_atr, 0.0) ** 1.6)))


def _size(plan: TradePlan, px: pd.DataFrame, cfg: TechConfig, account: float, risk_pct: float,
          size_factor: float) -> None:
    plan.size_factor = round(max(cfg.min_size_factor, size_factor), 3)
    plan.risk_amount = round(account * risk_pct * plan.size_factor, 2)
    by_risk = math.floor(plan.risk_amount / plan.risk_per_share)
    by_pos = math.floor(account * cfg.max_position_pct / plan.entry)
    vol20 = float(px["Volume"].iloc[-20:].median()) if px["Volume"].iloc[-20:].notna().any() else float("nan")
    by_liq = math.floor(cfg.max_adv_pct * vol20) if not np.isnan(vol20) and vol20 > 0 else by_risk
    shares = max(0, min(by_risk, by_pos, by_liq))
    plan.binding_cap = "risk_budget" if shares == by_risk else ("position_cap" if shares == by_pos else "liquidity_cap")
    plan.shares = int(shares)
    plan.position_value = round(shares * plan.entry, 2)


# --------------------------------------------------------------------------- main entry
def build_plan(px: pd.DataFrame, ind: pd.DataFrame, ls: LevelSet, cls: Classification, cfg: TechConfig,
               country: str = "US", sessions_to_earnings: int | None = None,
               fair_value: float | None = None, analyst_target: float | None = None,
               account_size: float | None = None, risk_pct: float | None = None) -> TradePlan:
    f = cls.features
    close, atr = f["close"], f["atr"]
    last = ind.iloc[-1]
    account = cfg.account_size if account_size is None else account_size
    rpct = cfg.risk_pct if risk_pct is None else risk_pct
    setup = cls.setup

    # ---- hygiene gates -------------------------------------------------------------------------
    flags: list[str] = []
    adjustments: list[str] = []
    size_factor = 1.0
    vol20 = px["Volume"].iloc[-20:]
    dollar_vol = float((vol20 * px["Close"].iloc[-20:]).median()) if vol20.notna().any() else float("nan")
    if setup == "insufficient_history":
        return TradePlan(setup=setup, entry_type="wait", wait_reason="insufficient_history",
                         triggers=[dict(kind="history", price=None, text=f"needs >= {cfg.min_bars_any} daily bars")])
    if close < cfg.min_price:
        return TradePlan(setup=setup, entry_type="wait", wait_reason="penny_stock", flags=["penny_stock"])
    if not np.isnan(dollar_vol) and dollar_vol < cfg.min_dollar_vol_plan:
        return TradePlan(setup=setup, entry_type="wait", wait_reason="illiquid", flags=["illiquid"])
    if np.isnan(dollar_vol):
        flags.append("volume_missing")
    elif dollar_vol < cfg.min_dollar_vol_ok:
        flags.append("thin_liquidity")

    # ---- situational state ------------------------------------------------------------------------
    atr_pct, rank = f["atr_pct"], float(last["atr_pct_rank252"])
    med252 = float(ind["atr_pct"].iloc[-252:].median())
    vol_extreme = atr_pct >= cfg.vol_extreme_atr_pct or (rank >= cfg.vol_extreme_pctile and atr_pct >= 1.5 * med252)
    stop_buf = cfg.stop_buffer_atr_highvol if vol_extreme else cfg.stop_buffer_atr
    min_rr1 = cfg.min_rr_tp1
    if vol_extreme:
        size_factor *= 0.5
        flags.append("volatility_extreme")
        adjustments.append(f"ATR is {atr_pct:.1f}% of price (percentile {rank:.0f}): stop buffer raised to "
                           f"{stop_buf:g} ATR and size halved")
    if cls.market_regime == "risk_off":
        size_factor *= 0.5
        min_rr1 = cfg.min_rr_tp1_risk_off
        adjustments.append(f"market is risk-off: size halved, minimum R:R to TP1 raised to {min_rr1:g}")
    if "weekly_downtrend_conflict" in cls.flags or setup in ("capitulation_at_support",) \
            or (setup == "early_reversal" and close < f["sma200"]):
        size_factor *= 0.5
        adjustments.append("counter-trend versus the weekly / 200-day trend: size halved")
    if "rs_lagging" in cls.flags:
        size_factor *= 0.75
        adjustments.append("relative strength is lagging the benchmark: size x0.75")
    if cls.regime.startswith("young_"):
        size_factor *= 0.5
        adjustments.append(f"only {f['n_bars']} bars of history: size halved, no 200-day context")
    chg_atr, gap_atr = float(last["chg_atr"]), float(last["gap_atr"])
    shock_down = chg_atr <= -cfg.shock_bar_atr or (gap_atr <= -cfg.gap_today_atr and bool(last["true_gap_down"]))
    gap_up = gap_atr >= cfg.gap_today_atr and bool(last["true_gap_up"])

    ctx = Context(close=close, atr=atr, country=country, cfg=cfg, ls=ls, cls=cls, min_rr1=min_rr1,
                  stop_buf=stop_buf, fair_value=fair_value, analyst_target=analyst_target)

    # ---- setup dispatch (spec D.2) ------------------------------------------------------------------
    plan: TradePlan | None = None
    tried: list = []
    why = ""
    if setup in ("downtrend", "breakdown"):
        plan = _downtrend_wait(ctx, setup, "no_long_setup_in_downtrend")
    elif setup == "capitulation_at_support":
        plan, why = _capitulation_plan(ctx, px)
        if plan is None:
            plan = _downtrend_wait(ctx, setup, why)
    elif setup == "base_breakout":
        plan, why = _breakout_plan(ctx, setup, px)
        if plan is None:                                    # breakout lacks room: fall back to buying support
            plan, tried = _pullback_plan(ctx, setup, 0.25, None, None)
    elif setup == "breakout_retest":
        plan, why = _retest_plan(ctx, setup, px)
        if plan is None:
            plan, tried = _pullback_plan(ctx, setup, 0.25, None, None)
    elif setup in ("uptrend_pullback", "range_support"):
        plan, tried = _pullback_plan(ctx, setup, 0.25, cls.support_zone, f["ll5"])
    elif setup == "early_reversal":
        plan, tried = _pullback_plan(ctx, setup, 0.25, cls.support_zone, f["ll5"])
    elif setup == "uptrend_extended":
        plan, tried = _pullback_plan(ctx, setup, 1.0, None, None)
    elif setup == "uptrend_correction":
        plan, tried = _pullback_plan(ctx, setup, -0.5, None, f["ll5"])
    else:                                                   # uptrend_continuation, range_mid
        plan, tried = _pullback_plan(ctx, setup, 0.25, None, None)

    if plan is None:
        reason = why or (tried[-1][1] if tried else "no_support_in_reach")
        notes = [f"support {z.low:.2f}-{z.high:.2f} rejected: {w}" for z, w, _ in tried]
        plan = _wait(ctx, setup, reason, _wait_triggers(ctx, tried), notes)

    # ---- overrides that turn an actionable plan into a wait (the plan is kept as preview) ---------
    def to_wait(p: TradePlan, reason: str, trig: dict) -> TradePlan:
        if p.entry_type == "wait":
            p.triggers.insert(0, trig)
            return p
        w = TradePlan(setup=p.setup, entry_type="wait", wait_reason=reason, triggers=[trig], preview=p,
                      reasoning=list(p.reasoning))
        return w

    if shock_down:
        flags.append("shock_down_bar")
        hi = float(px["High"].iloc[-1])
        plan = to_wait(plan, "shock_down_bar", dict(
            kind="stabilisation", price=round_tick(hi, country, "up"),
            text=f"last bar fell {abs(chg_atr):.1f} ATR (gap {gap_atr:+.1f} ATR): wait for a daily close above its "
                 f"high {hi:.2f}, or two sessions without a lower low, then re-run"))
    if gap_up:
        flags.append("gap_up_today")
        adjustments.append("gapped up today: do not chase; a market entry is replaced by a limit at the support zone")
        if plan.entry_type == "market":
            plan.entry_type = "limit_pullback"
    if sessions_to_earnings is not None and sessions_to_earnings <= cfg.earnings_blackout_sessions:
        flags.append("earnings_blackout")
        plan = to_wait(plan, "earnings_blackout", dict(
            kind="event", price=None,
            text=f"earnings in {sessions_to_earnings} session(s): no new entry; re-run after the report"))
    elif sessions_to_earnings is not None and sessions_to_earnings <= cfg.earnings_caution_sessions:
        flags.append("earnings_soon")
        size_factor *= 0.5
        adjustments.append(f"earnings in {sessions_to_earnings} sessions: size halved (gap risk can jump the stop)")

    # ---- the other way in: a pullback order alone never buys the stocks that keep rising -------------
    if setup not in RISE_SETUPS_OFF and (plan.entry_type == "limit_pullback"
                                         or (plan.entry_type == "wait" and plan.wait_reason in RISE_WAITS)):
        plan.rise = _rise_plan(ctx, setup, px)

    # ---- finishing ---------------------------------------------------------------------------------
    for p in (plan, plan.preview, plan.rise):
        if p is None or p.entry_type == "wait":
            continue
        _size(p, px, cfg, account, rpct, size_factor)
        p.horizon_sessions_tp1 = horizon_sessions((p.tp1 - p.entry) / atr)
        p.horizon_sessions_tp2 = horizon_sessions((p.tp2 - p.entry) / atr)
        p.valid_sessions = cfg.plan_valid_sessions
        p.invalidation = [
            f"daily close below {p.stop:.2f} (stop) - exit; if price gaps below the stop, exit at the open",
            f"order not filled within {cfg.plan_valid_sessions} sessions - cancel and re-run",
        ]
        if p.entry_type == "limit_pullback":
            p.invalidation.append(f"price reaches TP1 {p.tp1:.2f} before filling - cancel (the move happened without you)")
        if not np.isnan(f.get("sma200", float("nan"))) and f["sma200"] < p.stop:
            pass
        p.management = [
            f"at TP1 {p.tp1:.2f}: sell 1/3, raise the stop to break-even ({p.entry:.2f})",
            f"at TP2 {p.tp2:.2f}: sell 1/3, trail the rest under the higher of the 21-day EMA and "
            f"(highest close since entry - 3 x ATR)",
            f"at TP3 {p.tp3:.2f}: sell the remainder, or keep trailing if the weekly trend is still up",
        ]
    if plan.entry_type == "wait" and plan.preview is None:
        plan.reference = reference_levels(ctx, setup, plan.wait_reason)
    plan.flags = sorted(set(plan.flags + flags + cls.flags))
    plan.adjustments = adjustments + plan.adjustments
    if plan.preview is not None:
        plan.preview.flags = plan.flags
    return plan
