import { candles, inspectChart } from './candles.js';

const el = id => document.getElementById('mv-' + id);
const labels = { month: 'This month', week: 'This week', day: 'Today' };
const periods = Object.keys(labels);
const esc = value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;');
const price = n => '$' + n.toFixed(2);
const pct = n => n == null ? '—' : (n > 0 ? '+' : '') + n.toFixed(2) + '%';
const tone = n => n > 0 ? 'pos' : n < 0 ? 'neg' : 'flat';
const move = n => `<b class="${tone(n)}">${pct(n)}</b>`;
const formatDate = day => new Date(day + 'T12:00:00Z').toLocaleDateString('en-US', { timeZone:'UTC', month:'short', day:'numeric', year:'numeric' });
const time = ms => new Date(ms).toLocaleTimeString('en-US', { timeZone:'America/New_York', hour:'numeric', minute:'2-digit' }) + ' ET';
const tickerPattern = /^[A-Z][A-Z0-9]{0,8}([.-][A-Z]{1,2})?$/;

function saved(key, fallback) {
  try { return JSON.parse(localStorage.getItem('movers.' + key)) ?? fallback; }
  catch { return fallback; }
}

function store(key, value) {
  try { localStorage.setItem('movers.' + key, JSON.stringify(value)); }
  catch { throw new Error('Browser storage is blocked. Enable it to save changes.'); }
}

async function request(path, options) {
  const response = await fetch('/api/movers' + path, options);
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || 'Request failed.');
  return body;
}

let data, watch = [], marketSymbols = [], news = {}, local = false, loading = false;
let key = 'month', universe = 'groups', direction = 'gains', scope = 'all';
let expanded = '', showAll = false, limit = 9;
const current = () => data.periods[key];
const returns = symbol => data.stocks[symbol]?.moves[key];
const symbolButton = s => `<button data-symbol="${s}">${s}</button>`;
const comparison = p => {
  const sameYear = p.from.slice(0,4) === p.to.slice(0,4);
  const start = sameYear ? formatDate(p.from).split(',')[0] : formatDate(p.from);
  return start + ' → ' + formatDate(p.to);
};

function setupSwitch(id, handler) {
  el(id).onclick = event => {
    const choice = event.target.closest('[data-value]');
    if (!choice) return;
    select(id, choice.dataset.value);
    handler(choice.dataset.value);
  };
}
function select(id, value) {
  for (const button of el(id).children) button.setAttribute('aria-pressed', button.dataset.value === value);
}

async function addSymbols(symbols, scan) {
  const queue = symbols.filter(s => !Object.hasOwn(scan.stocks, s));
  const unavailable = [];
  const worker = async () => {
    while (queue.length) {
      const s = queue.shift();
      try {
        scan.stocks[s] = await request(`/stock?symbol=${encodeURIComponent(s)}&scan=${scan.fetched}`);
      } catch { unavailable.push(s); }
    }
  };
  await Promise.all(Array.from({ length: 4 }, worker));
  return unavailable;
}

async function load() {
  if (loading) return;
  loading = true;
  el('loading').hidden = el('progress').hidden = false;
  el('results').hidden = el('retry').hidden = true;
  el('progress').removeAttribute('value');
  el('message').textContent = 'Gathering three months of daily prices…';
  el('copy').textContent = 'Waiting for verified prices…';
  try {
    let scan;
    do {
      scan = await request('');
      if (!scan.stocks) {
        if (scan.total) {
          el('progress').max = scan.total;
          el('progress').value = scan.done;
          el('message').textContent = `Checking price histories · ${scan.done} of ${scan.total}`;
        }
        await new Promise(resolve => setTimeout(resolve, 550));
      }
    } while (!scan.stocks);
    data = scan;
    news = {};
    marketSymbols = Object.keys(data.stocks).filter(s => s !== 'SPY' && !data.funds.includes(s));
    const stored = saved('watch', data.defaults);
    watch = Array.isArray(stored) ? stored.filter(s => typeof s === 'string' && tickerPattern.test(s)).slice(0, 50) : data.defaults;
    render();
    el('results').hidden = false;
    el('loading').hidden = true;
    await addSymbols(watch, data);
    if (scope === 'mine' || el('search').value) renderCards();
  } catch (error) {
    data = null;
    el('message').textContent = 'Scan unavailable. ' + error.message;
    el('progress').hidden = true;
    el('retry').hidden = false;
  } finally { loading = false; }
}

function render() {
  if (!data) return;
  const p = current();
  const intraday = p.intraday ? ' · through ' + time(data.stocks.SPY.quoteTime) : '';
  const windowLabel = { month:'30 calendar days', week:'5 trading days', day: p.intraday ? 'Latest price' : 'Latest session' };
  el('dates').textContent = `${windowLabel[key]} · ${comparison(p)}${intraday} · Delayed`;
  const missing = data.missing.filter(s => !returns(s));
  el('coverage').hidden = !missing.length;
  el('coverage').textContent = 'Partial results. Missing or unmatched prices excluded for ' + missing.join(', ') + '.';
  const groups = p.groups.filter(g => g.pct != null);
  const top = groups[0], weak = groups.at(-1), sector = p.sectors.find(s => s.pct != null);
  const leader = s => `<button data-symbol="${s}">${s} ${move(returns(s).pct)}</button>`;
  const metric = (label, row) => `<div><span class="mv-label">${label}</span>
      <span class="mv-pair">${esc(row?.name || 'Unavailable')} ${move(row?.pct)}</span></div>`;
  el('summary').innerHTML = top ? `
    <div>
      <h2>${esc(top.name)} leads ${labels[key].toLowerCase()}</h2>
      <div class="mv-benchmark"><span class="mv-value ${tone(top.pct)}">${pct(top.pct)}</span>
        <span>S&amp;P 500 · SPY ${move(p.spy)}</span></div>
      <div class="mv-leaders">${top.members.slice(0,3).map(leader).join('')}</div>
    </div>
    <div class="mv-extremes">${metric('Weakest group',weak)}${metric('Strongest sector',sector)}</div>`
    : 'No groups have comparable prices.';
  el('sources').innerHTML = `<a href="https://finance.yahoo.com/quote/SPY/history/" target="_blank" rel="noopener">Yahoo Finance</a>
    · Three months of split-adjusted daily prices in USD ·
    <a href="${esc(data.source)}" target="_blank" rel="noopener">S&amp;P 500 constituents</a> (${data.indexSize})<br>
    Latest prices ${formatDate(data.periods.day.to)} at ${time(data.stocks.SPY.quoteTime)} (SPY).
    Snapshots refresh every 15 minutes on request. This is not a live feed.`;
  renderRanks();
  renderCards();
  preview();
  loadNews();
}

async function loadNews() {
  const period = key, scan = data, target = news;
  if (target[period]) return;
  target[period] = {};
  try { target[period] = await request(`/news?period=${period}&scan=${scan.fetched}`); }
  catch (error) { target[period] = { error: error.message }; }
  if (key === period && data === scan) showNews();
}

function showNews() {
  const box = el('news');
  if (!box) return;
  const item = news[key]?.[expanded];
  if (!item) {
    box.textContent = news[key]?.error || 'Checking coverage for the leading stocks…';
    return;
  }
  box.innerHTML = `<b>In the news</b> · ${esc(item.summary)}` +
    item.links.map(link => `<a target="_blank" rel="noopener noreferrer" href="${esc(link.href)}">${esc(link.title)} ↗</a>
      <small>${esc(link.publisher || 'Yahoo Finance')} · ${formatDate(link.date)}</small>`).join('');
}

function details(row, index) {
  const p = current();
  const stocks = row.members.map(symbol => {
    const m = returns(symbol);
    const weak = row.unusual?.includes(symbol);
    return `<tr><td>${symbolButton(symbol)} <small class="mv-inline-name">${esc(data.stocks[symbol].name)}</small>
      ${weak ? '<small class="mv-weak">Weak match</small>' : ''}</td>
      <td>${price(m.from)}</td><td>${price(m.to)}</td><td>${move(m.pct)}</td></tr>`;
  });
  const first = row.members[0], last = row.members.at(-1);
  const context = row.fund
    ? `${symbolButton(row.fund)} ${move(row.pct)} · SPY ${move(p.spy)}`
    : first ? `${first} led at ${move(returns(first).pct)}. ${last} trailed at ${move(returns(last).pct)}.
      ${row.up} of ${row.members.length} stocks rose.` : 'No matching prices.';
  return `<div class="mv-drill">
    <table aria-label="${esc(row.name)} members"><thead><tr><th>Ticker</th>
      <th>Then</th><th>${p.intraday ? 'Latest' : 'Close'}</th><th>Move</th></tr></thead>
      <tbody>${stocks.join('')}</tbody></table>
    ${row.missing.length ? '<small>Missing prices · ' + row.missing.join(', ') + '</small>' : ''}
    <div class="mv-news">${context}</div>
    ${row.unusual?.length ? `<div class="mv-news mv-weak">${row.unusual.join(', ')} moved independently of the other members over the past 30 sessions. Review the group fit.</div>` : ''}
    ${!row.fund && index < 3 ? '<div class="mv-news" id="mv-news"></div>' : ''}
  </div>`;
}

function renderRanks() {
  const p = current(), rows = p[universe];
  const shown = showAll ? rows : rows.slice(0, 10);
  const positive = Math.max(0, ...rows.map(g => g.pct));
  const negative = Math.abs(Math.min(0, ...rows.map(g => g.pct)));
  const scale = 100 / (positive + negative || 1);
  const zero = negative * scale;
  el('method').innerHTML = (universe === 'sectors' ? 'Sector ETFs and S&amp;P 500 breadth' : 'Equal-weight returns') +
    ' · SPY ' + move(p.spy) + ' · Select a row to see its stocks.';
  el('ranks').innerHTML = shown.map((row, i) => {
    const open = expanded === row.name;
    const bar = (row.pct ?? 0) * scale;
    const label = row.fund || row.tag;
    const first = row.members[0];
    return `<div class="mv-rank"><button class="mv-row" data-row="${i}" aria-expanded="${open}">
      <span class="mv-rank-number">${String(i+1).padStart(2,'0')}</span>
      <span class="mv-rank-name">${esc(row.name)}
        <small>${first ? 'Led by ' + first + ' ' + pct(returns(first).pct) : 'No data'}${row.unusual?.length ? ' · Check fit' : ''}</small>
      </span>
      <span class="mv-tag ${label.split(' ')[0].toLowerCase()}">${label}</span>
      <span class="mv-track" style="--zero:${zero}%"><i class="${tone(row.pct)}" style="left:${zero + Math.min(0,bar)}%;width:${Math.abs(bar)}%"></i></span>
      <span class="mv-return">${move(row.pct)}</span>
      <span class="mv-breadth">${row.up} of ${row.members.length} up</span>
      <span class="mv-arrow" aria-hidden="true">⌄</span></button>
      ${open ? details(row, i) : ''}</div>`;
  }).join('');
  el('expand').textContent = showAll ? 'Show top 10' : `Show all ${rows.length} ${universe}`;
  el('expand').hidden = rows.length <= 10;
  showNews();
}

function renderCards() {
  const term = el('search').value.trim().toUpperCase();
  let symbols = scope === 'mine' ? watch : scope === 'index' ? marketSymbols.filter(s => data.stocks[s].sector)
    : term ? Object.keys(data.stocks) : marketSymbols;
  const missing = symbols.filter(s => !returns(s));
  symbols = symbols.filter(s => {
    const result = returns(s);
    if (!result) return false;
    if (term) return (s + ' ' + data.stocks[s].name).toUpperCase().includes(term);
    return scope !== 'all' || (direction === 'gains' ? result.pct > 0 : result.pct < 0);
  }).sort((a, b) => {
    if (term && (a === term || b === term)) return a === term ? -1 : 1;
    return (direction === 'drops' ? 1 : -1) * (returns(a).pct - returns(b).pct);
  });
  const visible = symbols.slice(0, limit);
  el('count').textContent = (symbols.length ? `Showing ${visible.length} of ${symbols.length} · ${comparison(current())} · Shading marks the selected period.`
    : 'No matches. Press Enter to look up a US ticker or use Edit list to add one.') +
    (scope === 'mine' && missing.length ? ' Prices unavailable for ' + missing.join(', ') + '.' : '');
  el('cards').innerHTML = visible.map(s => {
    const m = returns(s), stock = data.stocks[s];
    const group = current().groups.find(g => g.members.includes(s));
    return `<button data-symbol="${s}" class="mv-card ${m.pct < 0 ? 'down' : ''}">
      <span class="mv-pair"><span class="mv-ticker">${s}</span><span aria-hidden="true">↗</span></span>
      <small class="mv-company">${esc(stock.name)}</small>
      ${candles(stock, current())}
      <span class="mv-price"><strong class="${tone(m.pct)}">${pct(m.pct)}</strong> ${price(m.from)} → ${price(m.to)}</span>
      <small class="mv-category">${esc(group?.name || stock.sector || (watch.includes(s) ? 'My stocks' : 'ETF'))}</small>
    </button>`;
  }).join('');
  el('next').hidden = symbols.length <= limit;
}

function openChart(symbol, selected = key) {
  const stock = data.stocks[symbol], p = data.periods[selected], m = stock.moves[selected];
  el('chart').innerHTML = `<h2 id="mv-detail-title">${symbol} · ${esc(stock.name)}</h2>
    <div class="mv-all-moves">${periods.map(k => `<button data-period="${k}" aria-pressed="${k === selected}" ${stock.moves[k] ? '' : 'disabled'}>
      ${labels[k]} ${move(stock.moves[k]?.pct)}</button>`).join('')}</div>
    <p class="mv-note">${comparison(p)} · ${price(m.from)} → ${price(m.to)}${p.intraday ? ' · ' + time(stock.quoteTime) : ''}</p>
    ${candles(stock, p, true)}
    <div id="mv-values"></div>
    <a href="https://finance.yahoo.com/quote/${symbol.replace('.', '-')}/history/" target="_blank" rel="noopener noreferrer">Verify prices on Yahoo Finance ↗</a>`;
  if (!el('detail').open) el('detail').showModal();
  inspectChart(el('chart').querySelector('svg'), el('values'), stock);
  for (const button of el('chart').querySelectorAll('button')) button.onclick = () => openChart(symbol, button.dataset.period);
}

function preview() {
  if (data) el('copy').textContent = data.previews[el('frequency').value];
}
const headers = { 'X-Movers':'preferences', 'Content-Type':'application/json' };
async function preferences() {
  let values = saved('preferences', {});
  try {
    const settings = await request('/alerts', { headers });
    local = settings.local;
    if (local && settings.email) values = settings;
  } catch { el('saved').textContent = 'Using browser storage for preferences.'; }
  el('email').value = values.email || '';
  for (const k of periods) el(k).checked = !!values[k];
  el('frequency').value = ['day','week','month'].find(k => values[k]) || 'day';
  preview();
}

el('settings').onsubmit = async event => {
  event.preventDefault();
  const values = { email:el('email').value.trim() };
  for (const k of periods) values[k] = el(k).checked;
  try {
    if (local) await request('/alerts', { method:'POST', headers, body:JSON.stringify(values) });
    else store('preferences', values);
    el('saved').textContent = local ? 'Preferences saved on this computer.' : 'Preferences saved in this browser.';
  } catch (error) { el('saved').textContent = error.message; }
};
el('frequency').onchange = preview;
for (const k of periods) el(k).onchange = () => {
  if (el(k).checked) el('frequency').value = k;
  preview();
};

setupSwitch('period', value => { key = value; limit = 9; render(); });
setupSwitch('universe', value => { universe = value; expanded = ''; showAll = false; renderRanks(); });
setupSwitch('filters', value => { direction = value; limit = 9; renderCards(); });
setupSwitch('scope', value => { scope = value; limit = 9; el('search').value = ''; renderCards(); });
el('search').oninput = () => { limit = 9; renderCards(); };
el('search').onkeydown = async event => {
  if (event.key !== 'Enter') return;
  const symbol = el('search').value.trim().toUpperCase();
  if (!tickerPattern.test(symbol)) return;
  const scan = data;
  el('count').textContent = 'Looking up ' + symbol + '…';
  await addSymbols([symbol], scan);
  if (scan !== data || el('search').value.trim().toUpperCase() !== symbol) return;
  if (!returns(symbol)) {
    el('count').textContent = 'No comparable US dollar prices for ' + symbol + '.';
    return;
  }
  renderCards();
  openChart(symbol);
};
el('next').onclick = () => { limit += 18; renderCards(); };
el('expand').onclick = () => { showAll = !showAll; expanded = ''; renderRanks(); };
el('ranks').onclick = event => {
  const button = event.target.closest('[data-row]');
  if (!button) return;
  const name = current()[universe][button.dataset.row].name;
  expanded = expanded === name ? '' : name;
  renderRanks();
  el('ranks').querySelector(`[data-row="${button.dataset.row}"]`).focus({ preventScroll:true });
};
el('results').addEventListener('click', event => {
  const button = event.target.closest('button[data-symbol]');
  if (button && returns(button.dataset.symbol)) openChart(button.dataset.symbol);
});

el('edit').onclick = () => {
  el('symbols').value = watch.join(', ');
  el('list-note').textContent = 'Save up to 50 US tickers in this browser.';
  el('editor').showModal();
};
el('cancel').onclick = () => el('editor').close();
el('list').onsubmit = async event => {
  event.preventDefault();
  const symbols = [...new Set(el('symbols').value.toUpperCase().split(/[,\s]+/).filter(Boolean))];
  if (!symbols.length || symbols.length > 50 || !symbols.every(s => tickerPattern.test(s))) {
    el('list-note').textContent = 'Enter 1–50 valid US tickers.';
    return;
  }
  const submit = el('list').querySelector('[type=submit]');
  submit.disabled = true;
  el('list-note').textContent = 'Checking symbols…';
  try {
    const missing = await addSymbols(symbols, data);
    if (!el('editor').open) return;
    if (missing.length) throw new Error('Could not verify prices for ' + missing.join(', ') + '. Check the ticker or try again.');
    store('watch', symbols);
    watch = symbols;
    el('editor').close();
    el('scope').querySelector('[data-value=mine]').click();
  } catch (error) { el('list-note').textContent = error.message; }
  finally { submit.disabled = false; }
};

el('retry').onclick = el('refresh').onclick = load;
let started = false;
function navigate() {
  const movers = location.hash === '#biggest-movers';
  document.getElementById('reports').hidden = movers;
  document.getElementById('biggest-movers').hidden = !movers;
  for (const tab of document.querySelectorAll('.scanner-nav a')) {
    if (!tab.hash) continue;
    if (tab.hash === (movers ? '#biggest-movers' : '#reports')) tab.setAttribute('aria-current','page');
    else tab.removeAttribute('aria-current');
  }
  document.title = 'Stock Scanner — ' + (movers ? 'Biggest Movers' : 'Fundamental Reports');
  if (movers && !started) { started = true; preferences(); load(); }
  else if (movers && data && Date.now() - data.fetched > 900000) load();
  window.scrollTo(0, 0);
}
window.addEventListener('hashchange', navigate);
navigate();
