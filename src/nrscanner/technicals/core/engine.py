"""technicals.analyze(): one pure call from already-fetched data to regime, setup, plan."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from . import indicators as I
from .config import DEFAULT, TechConfig
from .inputs import TechInputs, sessions_until
from .levels import LevelSet, build_levels
from .plan import TradePlan, build_plan
from .regime import Classification, classify


@dataclass
class TechResult:
    symbol: str
    as_of: pd.Timestamp
    close: float
    ind: pd.DataFrame
    rs: pd.DataFrame | None
    rs_sector: pd.DataFrame | None
    levels: LevelSet | None
    cls: Classification
    plan: TradePlan


def analyze(inp: TechInputs, cfg: TechConfig = DEFAULT, account_size: float | None = None,
            risk_pct: float | None = None) -> TechResult:
    px, tr = inp.px, inp.tr_close
    if inp.as_of is not None:                                  # hard cut: nothing after as_of is visible
        px, tr = px.loc[:inp.as_of], tr.loc[:inp.as_of]
    px, tr = px.iloc[-cfg.max_bars:], tr.iloc[-cfg.max_bars:]
    as_of = px.index[-1]

    def cut(s):
        if s is None:
            return None
        a = as_of.tz_localize(None) if as_of.tzinfo is not None else as_of
        idx = s.index.tz_localize(None) if s.index.tz is not None else s.index
        return s[idx.normalize() <= a.normalize()]

    bench_tr, sector_tr, bench_px, vix = cut(inp.bench_tr), cut(inp.sector_tr), cut(inp.bench_px), cut(inp.vix)
    ind = I.compute_indicators(px, tr)
    wk = I.weekly_bars(px)
    rs = I.relative_strength(tr, bench_tr)
    rs_sector = I.relative_strength(tr, sector_tr)

    ls = None
    if len(px) >= cfg.min_bars_any:
        epos = None
        if inp.last_earnings_session is not None and inp.last_earnings_session <= as_of:
            epos = int(px.index.get_indexer([inp.last_earnings_session])[0])
            epos = None if epos < 0 else epos
        ls = build_levels(px, ind, wk, cfg, earnings_pos=epos, fair_value=inp.fair_value,
                          analyst_target=inp.analyst_target_mean)
    cls = classify(px, ind, wk, ls, rs, rs_sector, bench_px, vix, cfg)
    to_earn = None
    if inp.next_earnings_session is not None:
        to_earn = sessions_until(inp.next_earnings_session, as_of)
    plan = build_plan(px, ind, ls, cls, cfg, country=inp.exchange_country, sessions_to_earnings=to_earn,
                      fair_value=inp.fair_value, analyst_target=inp.analyst_target_mean,
                      account_size=account_size, risk_pct=risk_pct)
    return TechResult(symbol=inp.symbol, as_of=as_of, close=float(px["Close"].iloc[-1]), ind=ind, rs=rs,
                      rs_sector=rs_sector, levels=ls, cls=cls, plan=plan)
