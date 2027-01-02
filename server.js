// Dashboard for stock reports, the personal scanner and Biggest Movers.
//   GET /                     -> dashboard page
//   GET /api/report?ticker=MU -> { facts, scored, narrative }
//   GET /api/html?ticker=MU   -> full rendered HTML report (self-contained doc)

import http from 'node:http';
import { readFile } from 'node:fs/promises';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

import { fetchFundamentals } from './src/data.js';
import { scoreStock } from './src/scoring.js';
import { buildNarrative } from './src/narrative.js';
import { renderHtml } from './src/report.js';
import { moversApi } from './src/movers/api.js';
import { scannerApi, schedule, privateRequest } from './src/scanner/api.js';

const __dirname = dirname(fileURLToPath(import.meta.url));
const PORT = process.env.PORT || 5050;

function dateStamp() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

function send(res, status, body, type = 'application/json') {
  res.writeHead(status, {
    'Content-Type': type,
    'Cache-Control': 'no-store',
    'Access-Control-Allow-Origin': '*',
  });
  res.end(body);
}

async function analyze(ticker) {
  const f = await fetchFundamentals(ticker);
  const scored = scoreStock(f);
  const narrative = buildNarrative(f, scored);
  return { f, scored, narrative };
}

const server = http.createServer(async (req, res) => {
  try {
    const url = new URL(req.url, `http://localhost:${PORT}`);
    const path = url.pathname;

    if (path === '/api/scanner' || path.startsWith('/api/scanner/')) return await scannerApi(req,res,url);
    if (path === '/admin' && !privateRequest(req)) return send(res,403,'Local access only','text/plain');
    if (['/scanner','/admin','/scanner.js','/scanner.css','/signalChart.js','/scanViews.js','/researchViews.js'].includes(path)) {
      const file = path.includes('.') ? path.slice(1) : 'scanner.html';
      const type = file.endsWith('js') ? 'text/javascript' : file.endsWith('css') ? 'text/css' : 'text/html';
      return send(res,200,await readFile(join(__dirname,'public',file),'utf8'),type+'; charset=utf-8');
    }

    if (path === '/api/movers' || path.startsWith('/api/movers/')) {
      return await moversApi(req, res, url);
    }
    if (['/movers.js', '/movers.css', '/candles.js'].includes(path)) {
      const body = await readFile(join(__dirname, 'public', path.slice(1)), 'utf8');
      return send(res, 200, body, path.endsWith('.css') ? 'text/css' : 'text/javascript');
    }

    if (path === '/' || path === '/index.html') {
      const html = await readFile(join(__dirname, 'public', 'index.html'), 'utf8');
      return send(res, 200, html, 'text/html; charset=utf-8');
    }

    if (path === '/api/report' || path === '/api/html') {
      const ticker = (url.searchParams.get('ticker') || '').trim();
      if (!ticker) return send(res, 400, JSON.stringify({ error: 'Missing ticker' }));
      try {
        const { f, scored, narrative } = await analyze(ticker);
        if (path === '/api/html') {
          return send(res, 200, renderHtml(f, scored, narrative, dateStamp()), 'text/html; charset=utf-8');
        }
        return send(res, 200, JSON.stringify({ facts: f, scored, narrative }));
      } catch (err) {
        return send(res, 502, JSON.stringify({ error: err.message }));
      }
    }

    send(res, 404, JSON.stringify({ error: 'Not found' }));
  } catch (err) {
    send(res, 500, JSON.stringify({ error: err.message }));
  }
});

server.listen(PORT, process.env.HOST, () => {
  schedule();
  console.log(`\n  📊 stock-scanner dashboard running:\n     http://localhost:${PORT}\n`);
  console.log('  Educational / informational only — not financial advice.');
  console.log('  Press Ctrl+C to stop.\n');
});
