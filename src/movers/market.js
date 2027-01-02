import { parseChart } from '../../longterm/data/yahoo.js';
import { fetchJson, fetchText } from '../../longterm/lib/http.js';
import { INDEX_URL, GROUPS, FUNDS, DEFAULT_STOCKS, constituents, validSymbol } from './universe.js';
import { digest, marketDate, measure, rankings, windows } from './engine.js';

const options = { timeoutMs: 9000, retries: 1, headers: { 'User-Agent': 'Mozilla/5.0 (StockScanner)' } };
const yahoo = 'https://query1.finance.yahoo.com';
const positive = n => Number.isFinite(n) && n > 0;

export function readChart(symbol, payload) {
  const { meta, bars } = parseChart(payload);
  if (meta.currency !== 'USD' || meta.symbol?.toUpperCase() !== symbol.replace('.', '-')) {
    throw new Error('No matching US dollar history for ' + symbol);
  }
  // Yahoo quote OHLC already reflects stock splits. The adjclose series
  // also adjusts for distributions and would give a different return.
  const byDate = new Map();
  for (const { date, open, high, low, close } of bars) {
    if (![open, high, low, close].every(positive) || high < low) continue;
    byDate.set(date, [date, ...[open, high, low, close].map(n => +n.toFixed(5))]);
  }
  const data = [...byDate.values()];
  if (!data.length) throw new Error('Missing daily prices for ' + symbol);
  const quoteTime = meta.regularMarketTime * 1000;
  const regular = meta.currentTradingPeriod?.regular;
  if (positive(quoteTime) && marketDate(quoteTime) === data.at(-1)[0] && positive(meta.regularMarketPrice)
      && quoteTime >= regular?.start * 1000 && quoteTime < regular?.end * 1000 && Date.now() < regular.end * 1000) {
    const last = data.at(-1);
    last[4] = meta.regularMarketPrice;
    last[2] = Math.max(last[2], last[4]);
    last[3] = Math.min(last[3], last[4]);
  }
  return {
    symbol, name: meta.longName || meta.shortName || symbol, bars: data, quoteTime,
    regular: regular && { start: regular.start * 1000, end: regular.end * 1000 },
  };
}

export async function history(symbol) {
  if (!validSymbol(symbol)) throw new Error('Invalid US ticker.');
  const url = yahoo + '/v8/finance/chart/' + symbol.replace('.', '-') + '?range=3mo&interval=1d';
  return readChart(symbol, await fetchJson(url, options));
}

async function parallel(items, limit, fn) {
  const queue = items.entries();
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, async () => {
    for (const [, item] of queue) await fn(item);
  }));
}

export async function snapshot({ groupsOnly = false, progress = () => {} } = {}) {
  const index = groupsOnly ? {} : constituents((await fetchText(INDEX_URL, options)).text);
  const symbols = [...new Set([
    ...Object.values(GROUPS).flat(),
    ...(groupsOnly ? [] : [...Object.values(FUNDS), ...DEFAULT_STOCKS, ...Object.keys(index)]),
  ])];
  const spy = await history('SPY');
  const periods = windows(spy);
  if (!positive(spy.quoteTime) || marketDate(spy.quoteTime) !== periods.day.to ||
      Date.now() - spy.quoteTime > 4 * 86400000) {
    throw new Error('The latest SPY price could not be confirmed. Try again later.');
  }
  const stocks = { SPY: measure(spy, periods) };
  let done = 0, failures = 0;
  progress(done, symbols.length);
  await parallel(symbols, 10, async symbol => {
    if (failures >= 25) return;
    try {
      const stock = await history(symbol);
      stocks[symbol] = measure({ ...stock, ...index[symbol] }, periods);
    } catch {
      failures++;
    } finally {
      progress(++done, symbols.length);
    }
  });
  if (failures >= 25 || Object.keys(periods).some(key => !symbols.some(s => stocks[s]?.moves[key]))) {
    throw new Error('Yahoo Finance did not return enough prices. Please retry later.');
  }
  const missing = symbols.filter(s => !stocks[s] || Object.keys(stocks[s].moves).length !== 3);
  const ranked = rankings(stocks, index, periods);
  const previews = {};
  for (const key of ['day', 'week', 'month']) {
    previews[key] = digest(ranked[key], key);
    if (ranked[key].groups.some(g => g.missing.length)) previews[key] += '\nPartial coverage. Some group members have no comparison.';
  }
  return {
    fetched: Date.now(), stocks, periods: ranked, missing, previews, indexSize: Object.keys(index).length,
    defaults: DEFAULT_STOCKS, funds: Object.values(FUNDS), source: INDEX_URL,
  };
}

const events = [
  [/\b(raises?|raised|lifts?|lifted|boosts?|boosted)\b.{0,28}\b(guidance|forecast|outlook)\b/i, 'a higher forecast'],
  [/\b(lowers?|lowered|cuts?|reduced|slashed)\b.{0,24}\b(guidance|forecast|outlook)\b/i, 'a lower forecast'],
  [/\b(wins?|won|lands?|secures?|awarded)\b.{0,70}\b(contracts?|orders?|deals?)\b/i, 'a contract win'],
  [/\b(losses (shrink|narrow)|narrower loss)\b/i, 'narrowing losses'],
  [/\b(billings|sales|revenue) (grow(s|ing)?|jump(s|ed)?|rise[sn]?|climb(s|ed)?|surge[sd]?)\b/i, 'sales or billings growth'],
  [/\b(launches|unveils|unveiled|launched)\b/i, 'a new launch'],
];

const topics = [
  [/\b(earnings|quarterly results|revenue beat)\b/i, 'earnings'],
  [/\b(upgrades?|downgrades?|price target|ratings? cut)\b/i, 'analyst outlooks'],
  [/\b(deal|contracts?|orders?|awards?|agreements?|partnerships?)\b/i, 'new business or deals'],
  [/\b(guidance|forecast|outlook)\b/i, 'financial forecasts'],
  [/\b(merger|acquisition|takeover|buyout|acquires?)\b/i, 'a potential acquisition'],
  [/\b(approval|regulator|FDA|antitrust)\b/i, 'regulatory developments'],
  [/\b(rate cuts?|federal reserve|interest rates?)\b/i, 'interest rates'],
  [/\b(demand|shortage|supply)\b/i, 'supply and demand'],
];

export function context(group, period, stories, stocks) {
  const links = [];
  for (const item of stories) {
    if (typeof item?.title !== 'string' || !/^https:\/\/[^/]+\//i.test(item.link) || !positive(item.providerPublishTime)) continue;
    const published = item.providerPublishTime * 1000;
    const date = marketDate(published);
    if (date < period.from || date > period.to || published > (stocks.SPY?.quoteTime ?? Date.now())
        || links.some(link => link.title === item.title)) continue;
    // Provider tags often include unrelated peers. Require a direct mention.
    const words = item.title.toUpperCase().split(/[^A-Z0-9]+/);
    const matches = group.members.filter(s => {
      const first = stocks[s].name.toUpperCase().split(/[^A-Z0-9]+/)[0];
      return item.relatedTickers?.includes(s) && (
        (s.length >= 3 && words.includes(s)) || item.title.includes('(' + s + ')') ||
        (first.length >= 4 && words.includes(first) && !['BANK', 'GENERAL', 'FIRST', 'UNITED', 'AMERICAN'].includes(first))
      );
    });
    if (!matches.length) continue;
    const event = item.title.includes('?') ? null : events.find(([pattern]) => pattern.test(item.title))?.[1];
    const topic = event || topics.find(([pattern]) => pattern.test(item.title))?.[1];
    const score = (event ? 8 : topic ? 3 : 0) + (group.members.slice(0, 3).includes(matches[0]) ? 2 : 0);
    links.push({ title: item.title, href: item.link, publisher: item.publisher, date, matches, topic, score });
  }
  links.sort((a, b) => b.score - a.score || b.date.localeCompare(a.date));
  const first = links[0];
  const second = links.find(link => link.matches[0] !== first.matches[0]) || links[1];
  const summary = first?.topic
    ? 'Reports on ' + first.matches[0] + ' highlighted ' + first.topic + '. ' +
      (second?.topic && second.matches[0] !== first.matches[0]
        ? 'Coverage of ' + second.matches[0] + ' also pointed to ' + second.topic + '.'
        : 'It’s unclear how much this affected the whole group.')
    : 'No clear reason for the group’s move was found in the available coverage.';
  return { summary, links: [first, second].filter(Boolean) };
}

export async function topNews(period, stocks) {
  const news = {};
  await parallel(period.groups.filter(g => g.pct !== null).slice(0, 3), 3, async group => {
    const results = await Promise.allSettled(group.members.slice(0, 3).map(async s => {
      const url = yahoo + '/v1/finance/search?q=' + s + '&quotesCount=0&newsCount=35';
      const payload = await fetchJson(url, { ...options, retries: 0 });
      return payload.news ?? [];
    }));
    const stories = results.flatMap(result => result.value || []);
    news[group.name] = context(group, period, stories, stocks);
    if (results.every(result => result.status === 'rejected')) {
      news[group.name].summary = 'News is unavailable. The reason for this move is unclear.';
    }
  });
  return news;
}
