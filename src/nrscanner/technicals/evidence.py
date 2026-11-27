"""What the walk-forward backtest says about the trade plans (reproduce: scripts/backtest_plans.py).

Run of 2026-11-16: 87 US and Canadian stocks, a plan every 10 sessions over three years (5,981 plans),
no look-ahead, stop assumed to be hit first on ambiguous days, no trading costs. The sample is a rising
market and today's survivors, so treat every figure as optimistic.

    pullback limit orders       3,740   median 5.3% below the market
      within 1.5 ATR of price     549   filled 53%   TP1 before stop 40%   average +0.08R
      further than 1.5 ATR      3,191   filled 10%   (cancelled: the stock rose without dipping)
    breakout buy-stops            119   filled 59%   TP1 before stop 44%   average +0.40R (70 trades)
    all filled trades             706   TP1 before stop 41.5%; average win 1.6R, average loss 1.0R
    "wait: downtrend" calls     1,936   stock up 6.1% on average 60 sessions later (all stocks: 5.3%)
"""

ACTIONABLE_MAX_ATR = 1.5      # a pullback limit further than this below the market is a level to watch, not an order

SAMPLE = "Tested on 87 stocks over three years (5,981 plans, never looking ahead)"
NEAR_PULLBACK = [
    f"{SAMPLE}: buy orders this close to the market were filled about half the time.",
    "When filled, the first target was reached before the stop about 4 times in 10. Winners were larger than "
    "losers, so the average result was slightly positive (about +0.1 times the amount risked, before costs).",
    "That is a thin edge from a rising market. The plan's real job is to define the trade and cap the loss, "
    "not to predict the next move.",
]
BREAKOUT = [
    f"{SAMPLE}: breakout orders like this were triggered about 6 times in 10 and averaged about +0.4 times the "
    "amount risked when triggered. That rests on only 70 trades, so it is weak evidence.",
    "The plan's real job is to define the trade and cap the loss, not to predict the next move.",
]
MARKET = [
    f"{SAMPLE}: across all filled trades the first target came before the stop about 4 times in 10, for a "
    "slightly positive average result. The plan's real job is to cap the loss, not to predict the next move.",
]
FAR_PULLBACK = (f"{SAMPLE}: buy orders placed this far below the market were filled only about 1 time in 10 — "
                "usually the stock simply rose without dipping. So this is a level to watch, not an order to place.")
DOWNTREND = ("In the same test, stocks in a downtrend went on to rise about as often as any others over the next "
             "three months. The reason to wait is that there is no sound place for a stop, not a forecast of a fall.")
