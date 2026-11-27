"""Market mood: how fearful or greedy the US stock market is, from 0 (extreme fear) to 100 (extreme greed).

Seven readings, all from public prices, each scored as a percentile of its own last two years
(so "50" means "an ordinary day for this reading", whatever the absolute level):

    momentum     S&P 500 against its 125-day average
    strength     where the 11 US sector funds sit inside their 52-week range
    breadth      share of the 11 sector funds above their 50-day average
    volatility   VIX against its 50-day average (inverted: a rising VIX is fear)
    term         VIX against the 3-month VIX (inverted: near-term protection dearer than later = fear)
    safe_haven   stocks against long-term Treasuries over 20 trading days
    junk         high-yield bonds against Treasuries over 20 trading days

The meter is the average of the readings available on the day (at least four). It is our own
reconstruction in the spirit of the widely quoted Fear & Greed index, so it will not match any other
provider's number exactly.
"""

from __future__ import annotations

from datetime import date
from typing import Callable, Optional

import numpy as np
import pandas as pd

from nrscanner import fmt
from nrscanner.datatypes import finite
from nrscanner.models import MarketMood, MoodCompare, MoodComponent, MoodPoint

SECTOR_FUNDS = ("XLK", "XLF", "XLV", "XLY", "XLP", "XLE", "XLI", "XLB", "XLU", "XLRE", "XLC")
SYMBOLS = ("^GSPC", "^VIX", "^VIX3M", "SPY", "TLT", "HYG", "IEF") + SECTOR_FUNDS
WINDOW = 504                 # two years of trading days: the yardstick for "normal"
MIN_WINDOW = 252
MIN_COMPONENTS = 4
BANDS = [(25, "Extreme fear"), (45, "Fear"), (56, "Neutral"), (76, "Greed"), (101, "Extreme greed")]
NAMES = {
    "momentum": "Market momentum",
    "strength": "Price strength",
    "breadth": "Breadth",
    "volatility": "Volatility (VIX)",
    "term": "Near-term worry",
    "safe_haven": "Safe-haven demand",
    "junk": "Appetite for risky bonds",
}
EXPLAIN = {
    "momentum": "When prices rise above their average of the last six months, buyers are confident.",
    "strength": "Prices near the top of their 52-week range show confidence; near the bottom, fear.",
    "breadth": "A rise carried by many parts of the market is healthier than one carried by a few.",
    "volatility": "The VIX is what investors pay to protect themselves against falls over the next month — "
                  "often called the fear index. A VIX rising above its recent average signals worry.",
    "term": "Protection for the next month is normally cheaper than protection for three months. When it "
            "costs more, investors are bracing for trouble right now.",
    "safe_haven": "When frightened, investors sell stocks and buy government bonds.",
    "junk": "Investors buy riskier (high-yield) bonds when confident and sell them first when worried.",
}
MEANING = {
    "Extreme fear": "Investors are very worried and selling. Prices are often lower than usual at times like this, and "
                    "patient long-term investors have historically done well buying good investments during fear — "
                    "but prices can keep falling for weeks or months, so spread purchases out over time.",
    "Fear": "Investors are nervous. Prices may be softer than usual. For long-term money this is usually a reasonable "
            "time to keep investing regularly; avoid selling in a panic.",
    "Neutral": "Neither panic nor excitement. Nothing in the mood argues for or against investing now.",
    "Greed": "Investors are confident and prices have risen. Fine to keep investing regularly, but do not chase "
             "prices up or put a large sum in at once on excitement; dips are normal.",
    "Extreme greed": "Investors are euphoric and prices may be stretched. This is when rushing in is riskiest: stick to "
                     "regular purchases and keep large one-off investments for calmer moments.",
}


def label_for(score: Optional[float]) -> str:
    if score is None:
        return "Unknown"
    for ceiling, label in BANDS:
        if score < ceiling:
            return label
    return "Extreme greed"


def tone_for(label: str) -> str:
    return {"Extreme fear": "negative", "Fear": "negative", "Greed": "positive", "Extreme greed": "positive"}.get(label, "neutral")


def vix_band(vix: Optional[float]) -> str:
    if vix is None:
        return ""
    return "calm" if vix < 15 else "normal" if vix < 20 else "nervous" if vix < 30 else "panic"


# ----------------------------------------------------------------------------------------- scoring
def rolling_percentile(series: pd.Series, window: int = WINDOW, min_periods: int = MIN_WINDOW) -> pd.Series:
    """0-100: where each value sits among the values of the preceding ``window`` days (itself included)."""
    def rank(values: np.ndarray) -> float:
        last = values[-1]
        values = values[~np.isnan(values)]
        if np.isnan(last) or len(values) == 0:
            return np.nan
        return 100.0 * ((values < last).sum() + 0.5 * (values == last).sum()) / len(values)
    return series.rolling(window, min_periods=min_periods).apply(rank, raw=True)


def _close(series: dict[str, pd.DataFrame], symbol: str, index: pd.DatetimeIndex) -> Optional[pd.Series]:
    frame = series.get(symbol)
    if frame is None or not len(frame):
        return None
    column = "AdjClose" if "AdjClose" in frame.columns else "Close"
    return frame[column].astype(float).reindex(index).ffill(limit=5)


def indicators(series: dict[str, pd.DataFrame]) -> tuple[pd.DataFrame, dict[str, Callable[[pd.Timestamp], str]]]:
    """Raw daily indicator values (higher = greedier), aligned on S&P 500 trading days, and a function per
    indicator that describes the value on a given day in words."""
    spx_frame = series.get("^GSPC")
    if spx_frame is None or len(spx_frame) < MIN_WINDOW:
        return pd.DataFrame(), {}
    index = spx_frame.index
    spx = spx_frame["Close"].astype(float)
    raw: dict[str, pd.Series] = {}
    words: dict[str, Callable[[pd.Timestamp], str]] = {}

    average = spx.rolling(125).mean()
    raw["momentum"] = spx / average - 1.0
    words["momentum"] = lambda t: (f"The S&P 500 is {abs(raw['momentum'][t]) * 100:.1f}% "
                                   f"{'above' if raw['momentum'][t] >= 0 else 'below'} its average of the last 125 "
                                   "trading days (about six months).")

    sectors = {s: c for s in SECTOR_FUNDS if (c := _close(series, s, index)) is not None}
    if len(sectors) >= 6:
        position = pd.DataFrame({s: (c - c.rolling(252, min_periods=200).min())
                                 / (c.rolling(252, min_periods=200).max() - c.rolling(252, min_periods=200).min())
                                 for s, c in sectors.items()})
        raw["strength"] = position.mean(axis=1)
        words["strength"] = lambda t: (f"On average, the {len(sectors)} sectors of the US market sit "
                                       f"{raw['strength'][t] * 100:.0f}% of the way from their 52-week low to their "
                                       "52-week high.")
        above = pd.DataFrame({s: (c > c.rolling(50).mean()).astype(float).where(c.rolling(50).mean().notna())
                              for s, c in sectors.items()})
        raw["breadth"] = above.mean(axis=1)
        words["breadth"] = lambda t: (f"{round(raw['breadth'][t] * len(sectors))} of the {len(sectors)} sectors trade "
                                      "above their 50-day average.")

    vix = _close(series, "^VIX", index)
    if vix is not None:
        vix_average = vix.rolling(50).mean()
        raw["volatility"] = -(vix / vix_average - 1.0)
        words["volatility"] = lambda t: (f"The VIX is {vix[t]:.1f}, {abs(vix[t] / vix_average[t] - 1) * 100:.0f}% "
                                         f"{'above' if vix[t] >= vix_average[t] else 'below'} its 50-day average of "
                                         f"{vix_average[t]:.1f}.")
        vix3m = _close(series, "^VIX3M", index)
        if vix3m is not None:
            ratio = vix / vix3m
            raw["term"] = -ratio
            words["term"] = lambda t: (f"One-month protection costs {ratio[t]:.2f} times three-month protection "
                                       + ("(normally it is cheaper: investors are bracing for trouble now)."
                                          if ratio[t] >= 1 else "(the normal, calm pattern)."))

    spy, tlt = _close(series, "SPY", index), _close(series, "TLT", index)
    if spy is not None and tlt is not None:
        stocks, bonds = spy.pct_change(20, fill_method=None), tlt.pct_change(20, fill_method=None)
        raw["safe_haven"] = stocks - bonds
        words["safe_haven"] = lambda t: (f"Over the last 20 trading days stocks returned {stocks[t] * 100:+.1f}% and "
                                         f"long-term US government bonds {bonds[t] * 100:+.1f}%.")
    hyg, ief = _close(series, "HYG", index), _close(series, "IEF", index)
    if hyg is not None and ief is not None:
        junk, safe = hyg.pct_change(20, fill_method=None), ief.pct_change(20, fill_method=None)
        raw["junk"] = junk - safe
        words["junk"] = lambda t: (f"Over the last 20 trading days high-yield bonds returned {junk[t] * 100:+.1f}% "
                                   f"against {safe[t] * 100:+.1f}% for US government bonds.")
    return pd.DataFrame(raw, index=index), words


def compute_mood(series: dict[str, pd.DataFrame]) -> MarketMood:
    """The market mood from daily bars keyed by Yahoo symbol (see ``SYMBOLS``). Never raises."""
    raw, words = indicators(series)
    if raw.empty:
        return MarketMood(headline="Market data is unavailable, so the market mood cannot be measured right now.")
    scores = pd.DataFrame({column: rolling_percentile(raw[column]) for column in raw.columns})
    counted = scores.notna().sum(axis=1)
    composite = scores.mean(axis=1).where(counted >= MIN_COMPONENTS).dropna()
    if composite.empty:
        return MarketMood(headline="Not enough market history to measure the mood.")
    today = composite.index[-1]
    score = float(composite.iloc[-1])
    label = label_for(score)

    components = []
    for column in raw.columns:
        value = finite(scores[column].get(today))
        reading = words[column](today) if value is not None and column in words else "Not available today."
        components.append(MoodComponent(id=column, name=NAMES[column], score=value, label=label_for(value),
                                        reading=reading, explanation=EXPLAIN[column]))

    compare = []
    for lookback, text in ((5, "1 week ago"), (21, "1 month ago"), (252, "1 year ago")):
        if len(composite) > lookback:
            past = float(composite.iloc[-1 - lookback])
            compare.append(MoodCompare(label=text, score=past, mood=label_for(past)))
    year = composite.iloc[-253:]
    history = [MoodPoint(date=t.date(), score=float(v)) for t, v in year.iloc[::-5][::-1].items()]

    vix_frame = series.get("^VIX")
    vix = finite(vix_frame["Close"].iloc[-1]) if vix_frame is not None and len(vix_frame) else None
    band = vix_band(vix)
    vix_text = "" if vix is None else (
        f"The VIX is {vix:.1f}: {band}. Below 15 is calm, 15-20 normal, 20-30 nervous, above 30 panic. It measures how "
        "much investors are paying to insure against stock-market falls over the next month.")
    strongest = sorted((c for c in components if c.score is not None), key=lambda c: abs(c.score - 50.0), reverse=True)[:2]
    driver = " and ".join(f"{fmt.lower_first(c.name)} ({c.label.lower()})" for c in strongest)
    headline = f"The US stock market mood is {label.lower()} ({score:.0f} out of 100)" + (f", driven by {driver}." if driver else ".")
    return MarketMood(
        as_of=today.date(), score=round(score, 1), label=label, tone=tone_for(label), headline=headline,
        meaning=MEANING[label], vix=vix, vix_label=band, vix_text=vix_text, components=components, compare=compare,
        history=history,
        notes=["Each reading is compared with its own last two years, so 50 means an ordinary day. The meter is the "
               "average of the seven readings.",
               "Our own reconstruction from public prices, in the spirit of the widely quoted Fear & Greed index; it "
               "will not match any other provider's number exactly.",
               "A mood gauge, not a forecast: markets can stay fearful or greedy for months."])


def load_mood(provider) -> MarketMood:
    """Fetch the bars ``compute_mood`` needs (cached by the provider) and compute the mood. Never raises."""
    series: dict[str, pd.DataFrame] = {}
    try:
        for symbol, result in zip(SYMBOLS, provider.map(provider.bars, list(SYMBOLS))):
            if isinstance(result, pd.DataFrame) and len(result):
                series[symbol] = result
    except Exception:  # noqa: BLE001 - the meter is optional everywhere it appears
        return MarketMood(headline="Market data is unavailable, so the market mood cannot be measured right now.")
    try:
        return compute_mood(series)
    except Exception:  # noqa: BLE001
        return MarketMood(headline="The market mood could not be calculated from today's data.")
