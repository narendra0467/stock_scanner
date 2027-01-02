import { readFile, writeFile } from 'node:fs/promises';
import { gzip } from 'node:zlib';
import { promisify } from 'node:util';
import { history, snapshot, topNews } from './market.js';
import { measure } from './engine.js';
import { validSymbol } from './universe.js';

const compress = promisify(gzip);
const ttl = 15 * 60 * 1000;
let cache;

function refresh() {
  const entry = { progress: { done: 0, total: 0 }, news: new Map(), extra: new Map() };
  entry.ready = snapshot({ progress(done, total) { entry.progress = { done, total }; } })
    .then(async data => {
      entry.json = JSON.stringify(data);
      entry.compressed = await compress(entry.json);
      entry.data = data;
      entry.expires = data.fetched + ttl;
    })
    .catch(error => {
      console.warn('Movers scan failed:', error.message);
      entry.error = 'Could not verify prices or the S&P 500 list. No rankings are available. Please retry shortly.';
      entry.expires = Date.now() + 30000;
    });
  return entry;
}

function reply(res, status, value) {
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
  res.end(JSON.stringify(value));
}

// This optional file is private to the owner's local instance. Hosted visitors
// save preferences in their browser and never see the owner's address.
const preferences = new URL('../../.movers-alerts.json', import.meta.url);
async function alerts(req, res) {
  const local = !process.env.RENDER && !req.headers.forwarded && !req.headers['x-forwarded-for']
    && ['127.0.0.1', '::1', '::ffff:127.0.0.1'].includes(req.socket.remoteAddress)
    && /^(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$/.test(req.headers.host)
    && req.headers['sec-fetch-site'] === 'same-origin' && req.headers['x-movers'] === 'preferences';
  if (!local) return reply(res, 200, { local: false });
  if (req.method === 'GET') {
    try {
      const { email, day, week, month } = JSON.parse(await readFile(preferences, 'utf8'));
      return reply(res, 200, { local: true, email, day, week, month });
    } catch (error) {
      if (error.code === 'ENOENT') return reply(res, 200, { local: true });
      throw error;
    }
  }
  if (req.method !== 'POST' || req.headers.origin !== 'http://' + req.headers.host) {
    return reply(res, 403, { error: 'Local requests only.' });
  }
  let body = '';
  for await (const chunk of req) {
    body += chunk;
    if (body.length > 1024) return reply(res, 413, { error: 'Request too large.' });
  }
  let settings;
  try { settings = JSON.parse(body); } catch { /* rejected below */ }
  const { email, day, week, month } = settings ?? {};
  if (typeof email !== 'string' || email.length > 254 || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)
    || ![day, week, month].every(value => typeof value === 'boolean')) {
    return reply(res, 400, { error: 'Check your email and frequency.' });
  }
  await writeFile(preferences, JSON.stringify({ email, day, week, month }), { mode: 0o600 });
  reply(res, 200, { local: true });
}

export async function moversApi(req, res, url) {
  const route = url.pathname;
  if (route === '/api/movers/alerts') return alerts(req, res);
  if (req.method !== 'GET') return reply(res, 405, { error: 'GET only.' });
  if (route === '/api/movers') {
    if (!cache || cache.expires <= Date.now()) cache = refresh();
    const current = cache;
    if (!current.data && !current.error) {
      await Promise.race([current.ready, new Promise(resolve => setTimeout(resolve, 900))]);
    }
    if (current.error) return reply(res, 503, { error: current.error });
    if (!current.data) return reply(res, 202, current.progress);
    const zipped = /\bgzip\b/.test(req.headers['accept-encoding'] || '');
    res.writeHead(200, {
      'Content-Type': 'application/json', 'Cache-Control': 'no-store', Vary: 'Accept-Encoding',
      ...(zipped ? { 'Content-Encoding': 'gzip' } : {}),
    });
    return res.end(zipped ? current.compressed : current.json);
  }

  const current = cache;
  if (!current?.data || url.searchParams.get('scan') !== String(current.data.fetched)) {
    return reply(res, 409, { error: 'Prices have refreshed. Reload the tab to use the new dates.' });
  }
  const { periods, stocks } = current.data;
  if (route === '/api/movers/news') {
    const key = url.searchParams.get('period');
    if (!Object.hasOwn(periods, key)) return reply(res, 400, { error: 'Unknown period.' });
    if (!current.news.has(key)) current.news.set(key, topNews(periods[key], stocks));
    return reply(res, 200, await current.news.get(key));
  }
  if (route === '/api/movers/stock') {
    const symbol = url.searchParams.get('symbol') || '';
    if (!validSymbol(symbol)) return reply(res, 400, { error: 'Enter a valid US ticker.' });
    if (stocks[symbol]) return reply(res, 200, stocks[symbol]);
    if (!current.extra.has(symbol)) {
      if (current.extra.size >= 150) return reply(res, 429, { error: 'Extra ticker limit reached. Please try later.' });
      current.extra.set(symbol, history(symbol).then(stock => measure(stock, periods)).catch(() => null));
    }
    const stock = await current.extra.get(symbol);
    if (!stock) return reply(res, 404, { error: 'No US dollar prices found for ' + symbol + '.' });
    return reply(res, 200, stock);
  }
  reply(res, 404, { error: 'Unknown movers endpoint.' });
}
