// End-of-day US research defaults. Percent thresholds use percentage points.
export const config = {
  symbols: ('AAPL MSFT NVDA AMZN GOOGL META TSLA AVGO AMD NFLX CRM ADBE ORCL INTC QCOM ' +
    'COST WMT JPM V MA UNH LLY XOM CVX HD PG KO PEP DIS NKE SMCI PLTR TSM NBIS IREN HIMS CRDO OKLO').split(' '),
  funds: ['SPY', 'QQQ', 'SMH'],
  breakout: { lookback: 50, watch: 3, invalidate: 8, follow: 5 },
  rsi: { period: 14, radius: 5, minGap: 5, maxGap: 60, low: 40, high: 70, active: 10, horizon: 30, drop: 10 },
  fast: 8, slow: 21, long: 200, near: 5, approaching: 15,
  levelBand: 2, levelTouches: 2, pivotRadius: 5,
  earningsDays: 45, maxLag: 10, largeCap: 100e9,
  puts: { minDays: 14, maxDays: 45, interest: 0.04, minProbability: 0.95, maxTail: 0.05, minOI: 100, minPremium: 10 },
  historyYears: 10, dailyYears: 2, sampleFloor: 50, outcomeSessions: 20,
  insiderMinimum: 500000, insiderWindow: 14,
  scanHourET: 17, scanMinuteET: 15,
};
