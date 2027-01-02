import test from 'node:test';
import assert from 'node:assert/strict';
import { digest, measure, outliers, rankings, trend, windows } from '../src/movers/engine.js';
import { context, readChart } from '../src/movers/market.js';
import { DEFAULT_STOCKS, FUNDS, GROUPS, constituents, validSymbol } from '../src/movers/universe.js';

// Fixtures exercise the math in isolation. Production scans never load test data.
const bar = (date, price) => [date, price, price, price, price];
const dates = ['2026-11-27', '2026-11-30', '2026-12-01', '2026-12-21', '2026-12-22',
  '2026-12-23', '2026-12-24', '2026-12-28', '2026-12-29', '2026-12-30', '2026-12-31'];
const spy = {
  bars: dates.map((date, i) => bar(date, 100 + i)),
  regular: { start: Date.parse('2026-12-31T14:30Z'), end: Date.parse('2026-12-31T21:00Z') },
};
const periods = windows(spy, Date.parse('2027-01-01T20:00Z'));

test('periods use completed sessions through holidays and weekends', () => {
  assert.deepEqual(periods.day, { from: '2026-12-30', to: '2026-12-31', intraday: false });
  assert.deepEqual(periods.week, { from: '2026-12-23', to: '2026-12-31' });
  assert.deepEqual(periods.month, { from: '2026-12-01', to: '2026-12-31' });
  const monday = windows({ bars: spy.bars.slice(0, -3) });
  assert.deepEqual(monday.month, { from: '2026-11-27', to: '2026-12-28' });
});

test('intraday candle affects Today only, and becomes a close at the end of the session', () => {
  const open = windows(spy, spy.regular.start + 60000);
  assert.equal(open.day.intraday, true);
  assert.equal(open.day.to, '2026-12-31');
  assert.deepEqual(open.month, { from: '2026-11-30', to: '2026-12-30' });
  assert.deepEqual(open.week, { from: '2026-12-22', to: '2026-12-30' });
  assert.deepEqual(windows(spy, spy.regular.end), periods);
  assert.throws(() => windows({ bars: spy.bars.slice(-6) }), /monthly/);
});

test('a missing base date is unavailable and never shifts to a different session', () => {
  const stock = measure({ bars: [bar('2026-11-30', 30), bar('2026-12-30', 50), bar('2026-12-31', 55)] }, periods);
  assert.deepEqual(stock.moves, { day: { from: 50, to: 55, pct: 10 } });
});

test('chart parser uses split-adjusted OHLC, ignores dividend adjustments and rejects missing quotes', () => {
  const payload = { chart: { result: [{
    meta: { symbol: 'BRK-B', currency: 'USD' },
    timestamp: [1798727400, 1798730000],
    indicators: {
      quote: [{ open:[99,null], high:[103,null], low:[98,null], close:[101,null] }],
      adjclose: [{ adjclose:[91,null] }],
    },
  }] } };
  assert.deepEqual(readChart('BRK.B', payload).bars, [['2026-12-31',99,103,98,101]]);
  assert.throws(() => readChart('XYZ', payload));
  payload.chart.result[0].indicators.quote[0].close[0] = null;
  assert.throws(() => readChart('BRK.B', payload));
  assert.ok(!validSymbol('../SPY') && !validSymbol('SPY?range=5d'));
});

test('SPY comparisons include threshold boundaries and favor cooling when signals overlap', () => {
  const benchmark = { month:{ pct:2 }, week:{ pct:0 } };
  assert.equal(trend(3, 0.1, benchmark), 'Still running');
  assert.equal(trend(3, -2, benchmark), 'Cooling off');
  assert.equal(trend(-2, 1, benchmark), 'Turning up');
  assert.equal(trend(-2, 0.99, benchmark), 'Mixed');
  assert.equal(trend(2, 1, benchmark), 'Mixed');
  assert.equal(trend(3, -2, { ...benchmark, week:{ pct:-3 } }), 'Cooling off');
  assert.equal(trend(null, 3, benchmark), 'Unrated');
});

test('groups are equal weighted, sectors follow their ETF, and breadth only counts matching members', () => {
  const sample = pct => measure({ bars: dates.map((d,i) => bar(d, i === dates.length - 1 ? 100 + pct : 100)) }, periods);
  const stocks = { SPY:sample(1), MU:sample(9), STX:sample(-1), WDC:sample(4), SNDK:sample(0), XLK:sample(7) };
  const index = { MU:{sector:'Information Technology'}, STX:{sector:'Information Technology'} };
  const result = rankings(stocks, index, periods).day;
  assert.equal(result.groups.length, 22);
  assert.equal(result.sectors.length, 11);
  assert.deepEqual(result.groups[0].members, ['MU','WDC','SNDK','STX']);
  assert.equal(result.groups[0].pct, 3);
  assert.equal(result.groups[0].up, 2);
  assert.equal(result.sectors[0].pct, 7);
  assert.equal(result.sectors[0].up, 1);
  assert.equal(result.sectors[0].members.length, 2);
  assert.equal(result.groups[1].pct, null);
  assert.equal(result.spy, 1);
});

test('weak matches compare each member to its peers and require 15 shared returns', () => {
  const sessions = Array.from({ length:31 }, (_, i) => String(i));
  const stock = weight => ({ bars:sessions.map((d,i) => bar(d, 100 + (i % 2) * weight)) });
  const stocks = { A:stock(1), B:stock(1), C:stock(1), D:stock(-1) };
  assert.deepEqual(outliers(Object.keys(stocks), stocks, sessions), ['D']);
  assert.deepEqual(outliers(Object.keys(stocks), stocks, sessions.slice(0, 15)), []);
});

test('coverage requires the right date, company, and a safe link', () => {
  const story = { title:'Micron raises guidance', link:'https://example.org/story', relatedTickers:['MU'],
    providerPublishTime:Date.parse('2026-12-31T15:00Z') / 1000 };
  const group = { members:['MU'] }, stocks = { MU: { name:'Micron Technology' } };
  const invalid = [{...story, title:'Unrelated earnings'}, {...story, providerPublishTime:1}, {...story, link:'javascript:alert(1)'}];
  assert.match(context(group, periods.day, invalid, stocks).summary, /No clear reason/);
  const result = context(group, periods.day, [...invalid,story,story], stocks);
  assert.equal(result.links.length, 1);
  assert.match(result.summary, /higher forecast/);
});

test('index parser handles commas, keeps share classes and fails closed on incomplete data', () => {
  const rows = Array.from({ length:503 }, (_, i) =>
    `${i ? 'A'+i : 'BRK.B'},"Name, Inc.",${Object.keys(FUNDS)[i%11]},More`);
  const header = 'Symbol,Security,GICS Sector,Other\n';
  assert.equal(constituents(header + rows.join('\n'))['BRK.B'].name, 'Name, Inc.');
  assert.throws(() => constituents(header + rows[0]), /incomplete/);
  assert.equal(Object.keys(GROUPS).length, 22);
  assert.equal(DEFAULT_STOCKS.length, 7);
});

test('each digest shows its dates, three leaders per top group, cooling and weakest', () => {
  const groups = [5,4,3,-4].map((pct,i) => ({
    name:'Group ' + (i+1), pct, members:['A','B','C','D'], tag:i === 2 ? 'Cooling off' : 'Mixed',
  }));
  for (const key of ['day','week','month']) {
    const text = digest({ ...periods[key], spy:1, groups }, key);
    assert.ok(text.includes(periods[key].from));
    assert.equal(text.match(/A, B, C/g).length, 3);
    assert.match(text, /Cooling off — Group 3/);
    assert.match(text, /Weakest — Group 4 -4.00%/);
  }
});
