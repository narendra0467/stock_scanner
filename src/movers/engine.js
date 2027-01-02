import { GROUPS, FUNDS } from './universe.js';

const dayMs = 86400000;
const mean = values => values.reduce((sum, value) => sum + value, 0) / values.length;
const change = (a, b) => 100 * (b - a) / a;
export const marketDate = ms => new Date(ms).toLocaleDateString('sv-SE', { timeZone: 'America/New_York' });

// Use SPY's sessions for every comparison. A missing quote must never silently
// shift a stock to a different window. Only Today includes an unfinished bar.
export function windows(spy, now = Date.now()) {
  const dates = spy.bars.map(bar => bar[0]);
  const latest = dates.at(-1);
  const { start, end } = spy.regular ?? {};
  const intraday = now >= start && now < end && latest === marketDate(start);
  const closed = intraday ? dates.slice(0, -1) : dates;
  const last = closed.at(-1);
  if (closed.length < 6) throw new Error('Too few SPY closes for the weekly comparison.');
  const cutoff = new Date(Date.parse(last) - 30 * dayMs).toISOString().slice(0, 10);
  const month = closed.filter(date => date <= cutoff).at(-1);
  if (!month) throw new Error('Missing SPY history for the monthly comparison.');
  return {
    month: { from: month, to: last },
    week: { from: closed.at(-6), to: last },
    day: { from: dates.at(-2), to: latest, intraday },
  };
}

export function measure(stock, periods) {
  const closes = new Map(stock.bars.map(([date, , , , close]) => [date, close]));
  const moves = {};
  for (const [key, period] of Object.entries(periods)) {
    const from = closes.get(period.from);
    const to = closes.get(period.to);
    if (from > 0 && to > 0) moves[key] = { from, to, pct: change(from, to) };
  }
  return { ...stock, moves };
}

export function trend(month, week, spy) {
  if (![month, week, spy.month?.pct, spy.week?.pct].every(Number.isFinite)) return 'Unrated';
  if (month > spy.month.pct && week <= -2) return 'Cooling off';
  if (month > spy.month.pct && week > spy.week.pct) return 'Still running';
  if (month < 0 && week >= 1 && week > spy.week.pct) return 'Turning up';
  return 'Mixed';
}

// Compare each member's daily returns to the equal-weight return of the
// other members. Use matched sessions only and suppress small samples.
export function outliers(symbols, stocks, sessions) {
  if (symbols.length < 3) return [];
  const dates = sessions.slice(-31);
  const prices = symbols.map(symbol => new Map(stocks[symbol].bars.map(b => [b[0], b[4]])));
  const rows = dates.slice(1).map((to, i) =>
    prices.map(map => change(map.get(dates[i]), map.get(to)))
  ).filter(row => row.every(Number.isFinite));
  if (rows.length < 15) return [];
  return symbols.filter((_, i) => {
    const xs = rows.map(row => row[i]);
    const ys = rows.map(row => mean(row.filter((_, j) => i !== j)));
    const mx = mean(xs), my = mean(ys);
    let xx = 0, yy = 0, xy = 0;
    for (let j = 0; j < rows.length; j++) {
      const x = xs[j] - mx, y = ys[j] - my;
      xx += x * x;
      yy += y * y;
      xy += x * y;
    }
    return xx * yy > 0 && xy / Math.sqrt(xx * yy) < 0.2;
  });
}

export function rankings(stocks, index, periods) {
  const benchmark = stocks.SPY.moves;
  const sessions = stocks.SPY.bars.map(b => b[0]).filter(date => date <= periods.week.to);
  const groups = Object.entries(GROUPS).map(([name, symbols]) => {
    const available = symbols.filter(symbol => stocks[symbol]);
    return { name, symbols, unusual: outliers(available, stocks, sessions) };
  });
  const sectors = Object.entries(FUNDS).map(([name, fund]) => ({
    name, fund, symbols: Object.keys(index).filter(symbol => index[symbol].sector === name),
  }));
  const result = {};
  const groupMove = (symbols, key) => {
    const values = symbols.map(s => stocks[s]?.moves[key]?.pct).filter(Number.isFinite);
    return values.length ? mean(values) : null;
  };
  for (const [key, period] of Object.entries(periods)) {
    const rank = lists => lists.map(({ symbols, ...info }) => {
      const pct = symbol => stocks[symbol]?.moves[key]?.pct;
      const members = symbols.filter(s => Number.isFinite(pct(s))).sort((a, b) => pct(b) - pct(a));
      const missing = symbols.filter(s => !members.includes(s));
      const tag = info.fund ? null : trend(groupMove(symbols, 'month'), groupMove(symbols, 'week'), benchmark);
      return {
        ...info, members, missing, tag,
        up: members.filter(s => pct(s) > 0).length,
        pct: info.fund ? pct(info.fund) ?? null : groupMove(symbols, key),
      };
    }).sort((a, b) => (b.pct ?? -Infinity) - (a.pct ?? -Infinity));
    result[key] = { ...period, groups: rank(groups), sectors: rank(sectors), spy: benchmark[key].pct };
  }
  return result;
}

export function digest(period, key) {
  const format = pct => (pct > 0 ? '+' : '') + pct.toFixed(2) + '%';
  const ranked = period.groups.filter(group => group.pct !== null);
  if (ranked.length < 3) return 'Too few groups have prices for a preview.';
  const weakest = ranked.at(-1);
  const cooling = ranked.filter(g => g.tag === 'Cooling off').map(g => g.name);
  return [
    'Biggest Movers · ' + ({ day: 'Latest session', week: '5 trading days', month: '30 calendar days' })[key],
    period.from + ' → ' + period.to + ' · SPY ' + format(period.spy),
    '',
    ...ranked.slice(0, 3).map((g, i) => (i + 1) + '. ' + g.name + ' ' + format(g.pct) + ' · ' + g.members.slice(0, 3).join(', ')),
    '',
    'Cooling off — ' + (cooling.join(', ') || 'None'),
    'Weakest — ' + weakest.name + ' ' + format(weakest.pct),
    '',
    'Yahoo Finance · Delayed prices. A big move is not a buy signal.',
    'Strong sectors can cool off fast. For education only, not investment advice.',
  ].join('\n');
}
