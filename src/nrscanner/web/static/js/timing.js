// Timing (price cycle + seasonal windows), ownership, market scans, screener and watchlists.
// Pure builders where possible: they return DOM nodes; app.js routes and places them.
import { DASH, clamp, compact, dateText, h, hideTip, isNum, money, num, pct, price, s, safeUrl, scoreClass, showTip, tag, text, toneClass } from "./util.js";

const PHASES = [["trough", "Trough", -112.5, -67.5], ["early_rise", "Early rise", -67.5, -22.5], ["mid", "Mid-cycle", -22.5, 22.5],
  ["late", "Late-cycle", 22.5, 67.5], ["peak", "Peak", 67.5, 112.5], ["falling", "Falling", 112.5, 247.5]];
const STATUS_TAG = { open: ["Open now", "s-good"], next: ["Opens next month", "s-good"], ending: ["Ends this month", "s-mixed"], later: [null, "plain"] };
const STRENGTH_TAG = { strong: "s-strong", moderate: "s-good", weak: "s-mixed" };
const VERDICT_CLASS = { works: "s-strong", weak: "s-mixed", fails: "s-weak" };
const linkBtn = (href, label) => (safeUrl(href) ? h("a", { class: "btn small", href, target: "_blank", rel: "noopener noreferrer", style: { display: "inline-grid", "place-items": "center", "text-decoration": "none" }, text: label }) : null);
const symButton = (sym, go, title) => h("button", { type: "button", class: "linklike", title: title || `Analyse ${sym}`, on: { click: () => go(sym) } }, h("b", { class: "num", text: sym }));

// ------------------------------------------------------------------------------------------ watchlist button
let listCache = null;
async function lists(force = false) {
  if (!listCache || force) listCache = fetch("/api/lists").then((r) => (r.ok ? r.json() : [])).catch(() => []);
  return listCache;
}
function activeList(all) {
  let name = null;
  try { name = localStorage.getItem("nrscan.list"); } catch { name = null; }
  return all.find((l) => l.name === name) || all[0];
}

/** "Add to watchlist" — adds to the list you used last; becomes "In <list>" with a link once added. */
export function watchButton(symbol, { short = false } = {}) {
  const btn = h("button", { type: "button", class: "btn small", text: short ? "☆ Watch" : "☆ Add to watchlist" });
  const paint = (all) => {
    const list = activeList(all || []);
    const inList = list && list.symbols.includes(symbol.toUpperCase());
    btn.textContent = short ? (inList ? "★ Watching" : "☆ Watch") : inList ? `★ In ${list.name}` : `☆ Add to ${list ? list.name : "watchlist"}`;
    btn.title = inList ? "Open your watchlists" : `Add ${symbol} to ${list ? list.name : "your watchlist"}`;
    btn.dataset.in = inList ? "1" : "";
  };
  lists().then(paint);
  btn.addEventListener("click", async () => {
    const all = await lists();
    const list = activeList(all);
    if (btn.dataset.in) { location.hash = "#/lists"; return; }
    if (!list) return;
    const r = await fetch(`/api/lists/${encodeURIComponent(list.name)}/symbols`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ symbol }) });
    if (r.ok) { listCache = Promise.resolve(await r.json()); paint(await listCache); }
  });
  return btn;
}

// ------------------------------------------------------------------------------------------ cycle wheel
function polar(cx, cy, r, deg) { const a = (deg * Math.PI) / 180; return [cx + r * Math.cos(a), cy - r * Math.sin(a)]; }

/** The swing as a circle: low point at the bottom, high point at the top; the dot moves anticlockwise. */
export function cycleWheel(cycle, size = 210) {
  const cx = 110, cy = 104, R = 70, Z = 2.6;          // room around the circle for the phase names
  const svg = s("svg", { viewBox: "-34 0 288 210", width: Math.round(size * 1.3), height: size, role: "img",
    "aria-label": `Price cycle: ${cycle.phase_label}. Low point at the bottom, high point at the top.` });
  PHASES.forEach(([id, label, from, to]) => {
    const [x1, y1] = polar(cx, cy, R, from), [x2, y2] = polar(cx, cy, R, to);
    const on = cycle.phase === id;
    svg.append(s("path", { d: `M ${cx} ${cy} L ${x1} ${y1} A ${R} ${R} 0 ${to - from > 180 ? 1 : 0} 0 ${x2} ${y2} Z`,
      fill: on ? "var(--accent-soft)" : "var(--surface-2)", stroke: "var(--line-strong)", "stroke-width": 1 }));
    const mid = (from + to) / 2, [lx, ly] = polar(cx, cy, R + 10, mid);
    svg.append(s("text", { x: lx, y: ly + 3, "text-anchor": Math.abs(Math.cos((mid * Math.PI) / 180)) < 0.3 ? "middle" : Math.cos((mid * Math.PI) / 180) > 0 ? "start" : "end",
      "font-size": 10, "font-weight": on ? 700 : 400, fill: on ? "var(--ink)" : "var(--muted)" }, label));
  });
  svg.append(s("circle", { cx, cy, r: (R * 0.5) / Z, fill: "var(--surface)", stroke: "var(--line-strong)", "stroke-dasharray": "3 3" }));
  // direction of travel
  const [ax, ay] = polar(cx, cy, R - 10, -20), [bx, by] = polar(cx, cy, R - 10, 20);
  svg.append(s("path", { d: `M ${ax} ${ay} A ${R - 10} ${R - 10} 0 0 0 ${bx} ${by}`, fill: "none", stroke: "var(--axis)", "stroke-width": 1.5, "marker-end": "url(#arrow)" }),
    s("defs", null, s("marker", { id: "arrow", viewBox: "0 0 10 10", refX: 6, refY: 5, markerWidth: 6, markerHeight: 6, orient: "auto-start-reverse" },
      s("path", { d: "M 0 0 L 10 5 L 0 10 z", fill: "var(--axis)" }))));
  if (isNum(cycle.level) && isNum(cycle.direction)) {
    const scale = R / Z, dx = clamp(cycle.direction, -Z, Z) * scale, dy = clamp(cycle.level, -Z, Z) * scale;
    const len = Math.hypot(dx, dy), k = len > R - 6 ? (R - 6) / len : 1;
    svg.append(s("circle", { cx: cx + dx * k, cy: cy - dy * k, r: 7, fill: "var(--accent)", stroke: "var(--surface)", "stroke-width": 2.5 }));
  }
  return h("div", { class: "wheel" }, svg);
}

/** Ten years of "how high in its usual swing" — the bands mark unusually high and unusually low. */
function swingLine(series) {
  const pts = (series || []).filter((p) => isNum(p.level));
  if (pts.length < 12) return null;
  const W = 600, H = 120, Z = 3, step = W / (pts.length - 1), y = (v) => H / 2 - (clamp(v, -Z, Z) / Z) * (H / 2 - 4);
  const line = pts.map((p, i) => `${(i * step).toFixed(1)},${y(p.level).toFixed(1)}`).join(" ");
  const last = pts[pts.length - 1];
  return h("div", { class: "spark" },
    s("svg", { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", role: "img", "aria-label": "How high the price has been in its usual swing, last ten years" },
      s("rect", { x: 0, y: 0, width: W, height: y(1), fill: "var(--warn-soft)" }),
      s("rect", { x: 0, y: y(-1), width: W, height: H - y(-1), fill: "var(--accent-soft)" }),
      s("line", { x1: 0, x2: W, y1: y(0), y2: y(0), stroke: "var(--axis)", "stroke-dasharray": "4 4" }),
      s("polyline", { points: line, fill: "none", stroke: "var(--accent)", "stroke-width": 2, "vector-effect": "non-scaling-stroke" }),
      s("circle", { cx: W, cy: y(last.level), r: 4, fill: "var(--accent)" })),
    h("div", { class: "spread small muted" }, h("span", { text: pts[0].date }), h("span", { text: "Top band: unusually high · bottom band: unusually low" }), h("span", { text: "Now" })));
}

function yearDots(history) {
  if (!(history || []).length) return null;
  return h("div", { class: "yeardots", role: "img", "aria-label": history.map((y) => `${y.year} ${pct(y.ret, 1, true)}`).join(", ") },
    history.map((y) => h("span", { class: y.ret > 0 ? "up" : "down", on: { mousemove: (e) => showTip(e, `${y.year}: ${pct(y.ret, 1, true)}`), mouseleave: hideTip } })));
}

function monthBars(months) {
  const data = (months || []).filter((m) => isNum(m.avg));
  if (data.length < 12) return null;
  const W = 360, H = 110, top = 8, bottom = 16, inner = H - top - bottom;
  const max = Math.max(0.005, ...data.map((m) => Math.abs(m.avg))), mid = top + inner / 2, y = (v) => mid - (v / max) * (inner / 2);
  const step = W / 12, bw = step * 0.6;
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `Average return by calendar month: ${data.map((m) => `${m.label} ${pct(m.avg, 1, true)}`).join(", ")}` });
  svg.append(s("line", { class: "base", x1: 0, x2: W, y1: mid, y2: mid }));
  data.forEach((m, i) => {
    const tip = `${m.label}: average ${pct(m.avg, 1, true)}, rose in ${pct(m.hit_rate, 0)} of ${m.years} years`;
    const handlers = { mousemove: (e) => showTip(e, tip), mouseleave: hideTip };
    svg.append(s("rect", { class: "hit", x: i * step, y: 0, width: step, height: H - bottom, on: handlers }),
      s("rect", { class: `b ${m.avg < 0 ? "neg" : ""}`, x: i * step + (step - bw) / 2, y: Math.min(y(m.avg), mid), width: bw, height: Math.max(Math.abs(y(m.avg) - mid), 1.5), rx: 2, on: handlers }),
      s("text", { class: "xl", x: i * step + step / 2, y: H - 3, "text-anchor": "middle", text: m.label[0] }));
  });
  return h("div", { class: "mini" }, h("h4", null, "Average month", h("span", { text: "hover for each month" })), svg);
}

function windowBlock(w) {
  const [statusWord, statusCls] = STATUS_TAG[w.status] || STATUS_TAG.later;
  return h("div", { class: "window" },
    h("div", { class: "row", style: { gap: "8px" } }, h("b", { class: "wlabel", text: w.label }), tag(statusWord || w.status_text, statusCls, true),
      tag(w.strength_label, STRENGTH_TAG[w.strength] || "plain")),
    h("div", { class: "small muted", text: w.status_text }),
    h("p", { text: w.text }),
    yearDots(w.history));
}

/** The timing card for a stock report. */
export function timingCard(t, { compactView = false } = {}) {
  if (!t) return null;
  const c = t.cycle || {}, se = t.seasonal || {};
  const verdictCls = VERDICT_CLASS[t.method_verdict] || "s-none";
  const cyclePart = c.available ? h("div", { class: "stack", style: { gap: "10px" } },
    h("h3", { class: "sub", style: { margin: 0 }, text: "Its price cycle" }),
    h("div", { class: "cycle-head" }, cycleWheel(c, compactView ? 170 : 200),
      h("div", { class: "stack", style: { gap: "8px" } },
        h("div", { class: "row", style: { gap: "8px" } }, tag(c.phase_label, "plain", true), tag(c.confidence_label, c.confidence === "high" ? "s-strong" : c.confidence === "medium" ? "s-good" : "s-mixed")),
        h("b", { text: c.headline }), h("div", { class: "small", text: c.text }), h("div", { class: "small muted", text: c.edge_text }))),
    compactView ? null : swingLine(c.series)) : h("div", null, h("h3", { class: "sub", text: "Its price cycle" }), h("p", { class: "muted", text: `Not measured: ${text(c.reason)}.` }));
  const seasonPart = h("div", { class: "stack", style: { gap: "10px" } },
    h("h3", { class: "sub", style: { margin: 0 }, text: "Its seasonal windows" }),
    se.available ? h("p", { class: "small", text: se.headline }) : h("p", { class: "muted", text: `Not tested: ${text(se.reason)}.` }),
    (se.windows || []).map(windowBlock),
    se.available ? h("p", { class: "small muted", text: `${se.tested} windows of 1–4 months tried over ${se.years} years (${se.first_year}–${se.last_year}). A window is shown only if it passed every test.` }) : null,
    compactView ? null : monthBars(se.months));
  return h("section", { class: "card stack timing" },
    h("div", { class: "spread" }, h("h2", { style: { margin: 0 }, text: "Timing — is now a good moment?" }), h("a", { href: "#/scans", class: "small", text: "Market-wide timing scan →" })),
    h("p", { class: "lead", text: text(t.summary) }),
    t.method_test ? h("div", { class: `notice ${verdictCls}` }, h("b", { text: "Does timing like this work? " }), t.method_test) : null,
    h("div", { class: "grid-2" }, cyclePart, seasonPart),
    h("details", null, h("summary", { class: "linklike", text: "How these are measured" }),
      h("ul", { class: "bullets small", style: { "margin-top": "8px" } },
        h("li", { text: "Price cycle: each month the price is compared with its 3-year average, on the stock's own scale, together with which way that gap moved over the last three months. That places it on the circle. Only prices known at the time are used, so the past can be replayed honestly." }),
        h("li", { text: "Seasonal windows: every run of 1 to 4 calendar months is tested over up to 30 years. A window must have risen in 70% of years or more, clearly more often than the stock's other windows, in both the earlier and later years. The luck test is strict: on made-up random prices only about 1 stock in 20 shows a window." }),
        (t.notes || []).map((n) => h("li", { text: n })))));
}

// ------------------------------------------------------------------------------------------ ownership
const KIND_CLASS = { buy: "s-strong", sell: "s-mixed", award: "plain", exercise: "plain", gift: "plain", other: "plain" };
const SIGNAL_CLASS = { cluster_buying: "s-strong", buying: "s-good", mixed: "s-good", selling: "s-none", quiet: "plain", unknown: "plain" };

export function ownershipCard(o) {
  if (!o) return null;
  const ccy = o.currency;
  const fact = (label, value) => h("div", { class: "fact" }, h("dt", { text: label }), h("dd", { text: value }));
  const market = (o.trades || []).filter((t) => t.kind === "buy" || t.kind === "sell");
  const other = (o.trades || []).filter((t) => !(t.kind === "buy" || t.kind === "sell"));
  const tradeTable = (rows) => h("div", { class: "tablewrap" }, h("table", null,
    h("thead", null, h("tr", null, ["Date", "Who", "What", "Shares", "Value"].map((x, i) => h("th", { scope: "col", class: i >= 3 ? "n" : "", text: x })))),
    h("tbody", null, rows.map((t) => h("tr", null, h("td", { class: "num", text: dateText(t.date) }),
      h("td", null, text(t.insider), h("span", { class: "why", text: t.position })), h("td", null, tag(t.kind_label, KIND_CLASS[t.kind] || "plain")),
      h("td", { class: "n", text: isNum(t.shares) ? t.shares.toLocaleString("en-US") : DASH }), h("td", { class: "n", text: money(t.value, ccy) }))))));
  return h("section", { class: "card stack" },
    h("div", { class: "spread" }, h("h2", { style: { margin: 0 }, text: "Who is buying — insiders and funds" }), tag(o.signal_label, SIGNAL_CLASS[o.signal] || "plain", true)),
    h("p", { class: "lead", text: text(o.headline) }),
    o.text ? h("p", { class: "small", text: o.text }) : null,
    h("dl", { class: "facts" },
      fact("Insiders own", pct(o.insiders_pct, 1)), fact("Funds own", pct(o.institutions_pct, 0)),
      fact("Number of funds", isNum(o.institutions_count) ? o.institutions_count.toLocaleString("en-US") : DASH),
      fact("Insiders who bought (1 yr)", `${o.buyers}${isNum(o.bought_value) ? ` · ${money(o.bought_value, ccy)}` : ""}`),
      fact("Insiders who sold (1 yr)", `${o.sellers}${isNum(o.sold_value) ? ` · ${money(o.sold_value, ccy)}` : ""}`)),
    market.length ? h("details", null, h("summary", { class: "linklike", text: `Open-market trades in the last year (${market.length})` }), tradeTable(market)) : null,
    other.length ? h("details", null, h("summary", { class: "linklike", text: `Grants, option exercises and gifts (${other.length}) — not market decisions` }), tradeTable(other)) : null,
    (o.holders || []).length ? h("div", { class: "stack", style: { gap: "8px" } }, h("h3", { class: "sub", style: { margin: 0 }, text: "Largest fund holders" }),
      h("div", { class: "tablewrap" }, h("table", null,
        h("thead", null, h("tr", null, ["Fund", "Owns", "Change last quarter", "Reported"].map((x, i) => h("th", { scope: "col", class: i ? "n" : "", text: x })))),
        h("tbody", null, o.holders.map((f) => h("tr", null, h("td", { text: f.name }), h("td", { class: "n", text: pct(f.pct_held, 2) }),
          h("td", { class: `n ${isNum(f.change) ? (f.change > 0.02 ? "s-strong" : f.change < -0.02 ? "s-weak" : "") : ""}`, style: { color: "var(--ci, inherit)" }, text: pct(f.change, 1, true) }),
          h("td", { class: "n", text: dateText(f.date) })))))),
      o.holders_text ? h("p", { class: "small muted", text: o.holders_text }) : null) : null,
    h("div", { class: "row" }, linkBtn(o.insiders_url, "Insider trades on Yahoo ↗"), linkBtn(o.holders_url, "Holders on Yahoo ↗"), linkBtn(o.filings_url, "Form 4 filings at the SEC ↗")),
    (o.notes || []).length ? h("ul", { class: "bullets small" }, o.notes.map((n) => h("li", { text: n }))) : null);
}

// ------------------------------------------------------------------------------------------ market scans page
function evidenceSection(r) {
  const se = r.seasonal_evidence || {};
  return h("section", { class: "card stack" }, h("h2", { text: "First: does any of this work?" }),
    h("p", { text: "Before you use these lists, here is how the same signals did in the past, on these same companies, without peeking ahead. Each signal is compared with the typical stock over the same months, so a rising or falling market does not flatter it." }),
    h("div", { class: `notice ${VERDICT_CLASS[r.cycle_verdict] || "s-none"}` }, h("b", { text: "Price cycle" }), text(r.cycle_evidence_text)),
    (r.cycle_evidence || []).length ? h("div", { class: "tablewrap" }, h("table", null,
      h("thead", null, h("tr", null, ["When a stock entered…", "Times", "Higher 6 months later", "Beat the typical stock", "Typical difference"].map((x, i) => h("th", { scope: "col", class: i ? "n" : "", text: x })))),
      h("tbody", null, r.cycle_evidence.map((e) => h("tr", null, h("td", { text: e.label }), h("td", { class: "n", text: e.events.toLocaleString("en-US") }),
        h("td", { class: "n", text: pct(e.up_rate, 0) }), h("td", { class: "n", text: pct(e.beat_rate, 0) }), h("td", { class: "n", text: pct(e.median_excess, 1, true) })))))) : null,
    h("div", { class: `notice ${VERDICT_CLASS[se.verdict] || "s-none"}` }, h("b", { text: "Seasonal windows" }), text(se.text)),
    (se.by_year || []).length ? h("details", null, h("summary", { class: "linklike", text: "Year by year" }),
      h("div", { class: "tablewrap", style: { "margin-top": "8px" } }, h("table", null,
        h("thead", null, h("tr", null, ["Year", "Windows chosen", "They rose", "Average", "Typical stock, same months, rose", "Average"].map((x, i) => h("th", { scope: "col", class: i ? "n" : "", text: x })))),
        h("tbody", null, se.by_year.map((y) => h("tr", null, h("td", { class: "num", text: String(y.year) }), h("td", { class: "n", text: String(y.picked) }),
          h("td", { class: "n", text: pct(y.picked_hit_rate, 0) }), h("td", { class: "n", text: pct(y.picked_avg, 1, true) }),
          h("td", { class: "n", text: pct(y.all_hit_rate, 0) }), h("td", { class: "n", text: pct(y.all_avg, 1, true) }))))))) : null,
    h("p", { class: "small muted", text: "A coin toss would beat the typical stock 50% of the time. The tests use today's large companies, which all survived — their past looks better than a random stock's did at the time." }));
}

function phaseStrip(counts) {
  const order = [["trough", "Trough"], ["early_rise", "Early rise"], ["mid", "Mid-cycle"], ["late", "Late-cycle"], ["peak", "Peak"], ["falling", "Falling"], ["unclear", "No clear swing"]];
  const total = order.reduce((a, [id]) => a + (counts?.[id] || 0), 0);
  if (!total) return null;
  return h("div", { class: "stack", style: { gap: "6px" } },
    h("div", { class: "phasestrip", role: "img", "aria-label": order.map(([id, label]) => `${label} ${counts[id] || 0}`).join(", ") },
      order.map(([id, label], i) => h("span", { style: { flex: `${counts[id] || 0} 0 0`, background: `var(--phase-${i})` }, title: `${label}: ${counts[id] || 0}` }))),
    h("div", { class: "row small" }, order.map(([id, label], i) => h("span", { class: "muted" }, h("i", { class: "swatch", style: { background: `var(--phase-${i})` } }), `${label} `, h("b", { style: { color: "var(--ink)" }, text: String(counts[id] || 0) })))));
}

const FIRST_ROWS = 25;

function pickTable(picks, { go, kind, all = false }) {
  if (!picks.length) return h("p", { class: "muted", text: "None today." });
  if (!all && picks.length > FIRST_ROWS + 5) {
    const host = h("div", { class: "stack", style: { gap: "8px" } });
    const more = h("button", { type: "button", class: "btn", text: `Show all ${picks.length}`, on: { click: () => { host.replaceChildren(pickTable(picks, { go, kind, all: true })); } } });
    host.append(pickTable(picks.slice(0, FIRST_ROWS), { go, kind }), more);
    return host;
  }
  const head = kind === "cycle" ? ["Company", "Sector", "Phase", "Confidence", "Past entries", "Typical 6-month result", "vs 3-year average", ""]
    : ["Company", "Window", "Rose", "Any window", "S&P 500 same window", "Worst year", "Strength", ""];
  const numeric = kind === "cycle" ? [4, 5, 6] : [2, 3, 4, 5];
  return h("div", { class: "tablewrap" }, h("table", null,
    h("thead", null, h("tr", null, head.map((x, i) => h("th", { scope: "col", class: numeric.includes(i) ? "n" : "", text: x })))),
    h("tbody", null, picks.map((p) => {
      const company = h("td", null, symButton(p.symbol, go), h("span", { class: "why", text: `${text(p.name)} · ${price(p.price, p.currency)}` }));
      if (kind === "cycle") {
        return h("tr", null, company, h("td", { class: "small", text: p.sector }), h("td", null, tag(p.phase_label, "plain")), h("td", { class: "small", text: text(p.confidence) }),
          h("td", { class: "n", text: p.episodes ? `up ${p.episodes_up} of ${p.episodes}` : DASH }), h("td", { class: "n", text: pct(p.median_forward, 1, true) }),
          h("td", { class: "n", text: pct(p.vs_average, 0, true) }), h("td", { class: "n" }, watchButton(p.symbol, { short: true })));
      }
      const w = p.window || {};
      return h("tr", null, company, h("td", null, h("b", { text: w.label }), h("span", { class: "why", text: w.status_text })),
        h("td", { class: "n", text: `${w.hits} of ${w.years} yrs` }), h("td", { class: "n", text: pct(w.base_rate, 0) }),
        h("td", { class: "n", text: isNum(w.market_hit_rate) ? `rose ${pct(w.market_hit_rate, 0)} · stock ahead ${w.beat_market}/${w.market_years} yrs` : DASH }),
        h("td", { class: "n", text: `${pct(w.worst, 0, true)} (${w.worst_year})` }), h("td", null, tag(w.strength, STRENGTH_TAG[w.strength] || "plain")),
        h("td", { class: "n" }, watchButton(p.symbol, { short: true })));
    }))));
}

function bySector(picks, render) {
  const groups = new Map();
  picks.forEach((p) => { const key = p.sector || "Other"; if (!groups.has(key)) groups.set(key, []); groups.get(key).push(p); });
  return [...groups.entries()].sort((a, b) => b[1].length - a[1].length).map(([sector, items]) =>
    h("details", { class: "sector", open: groups.size <= 3 }, h("summary", null, h("b", { text: sector }), h("span", { class: "muted", text: ` · ${items.length}` })), render(items)));
}

/** The whole scans page for a finished scan. */
export function scansView(r, { go, rerun }) {
  return [
    h("section", { class: "card stack" }, h("h2", { text: "Timing scans" }),
      h("h1", { class: "page-h", text: "When, not which: cycles and seasons across the market" }),
      h("p", { text: `Every ${r.universe_text} — ${r.analysed.toLocaleString("en-US")} in all — measured for where it sits in its own price swing and for calendar windows in which it has usually risen. ${r.month_label}.` }),
      h("div", { class: "row small muted" }, h("span", { text: `Scanned ${dateText(r.as_of)} ${new Date(r.as_of).toLocaleTimeString()}` }), h("button", { type: "button", class: "btn small", text: "Run again", on: { click: rerun } }))),
    evidenceSection(r),
    h("section", { class: "card stack" }, h("h2", { text: "Where the market is in its swing" }),
      h("p", { class: "small", text: "Each large company placed on its own price cycle today. Many falling at once is what a broad sell-off looks like." }),
      phaseStrip(r.phase_counts)),
    h("section", { class: "card stack" }, h("h2", { text: "Near the low point of their swing" }),
      h("p", { class: "lead", text: r.cycle_headline }), h("p", { class: "small", text: r.cycle_text }),
      h("div", { class: `notice ${VERDICT_CLASS[r.cycle_verdict] || "s-none"}`, text: r.cycle_verdict === "fails" ? "Remember the test above: buying at the low point of the swing has not beaten the typical stock. Use this list to find beaten-down companies worth checking, then open each one for the full check." : "Open a company to run the full check before acting on its timing." }),
      pickTable(r.cycle_picks || [], { go, kind: "cycle" })),
    h("section", { class: "card stack" }, h("h2", { text: `Seasonal windows opening in ${r.next_month_label}` }),
      h("p", { class: "lead", text: r.seasonal_headline }), h("p", { class: "small", text: r.seasonal_text }),
      ...bySector(r.seasonal_next || [], (items) => pickTable(items, { go, kind: "season" }))),
    (r.seasonal_open || []).length ? h("section", { class: "card stack" }, h("h2", { text: "Seasonal windows open now" }),
      h("p", { class: "small", text: "Already under way: part of the window has passed." }),
      ...bySector(r.seasonal_open, (items) => pickTable(items, { go, kind: "season" }))) : null,
    h("footer", { class: "foot" }, (r.notes || []).map((n) => h("div", { text: n })), (r.errors || []).map((e) => h("div", { text: `Note: ${e}` })),
      h("div", { text: "Picks are written down on the day and graded when they close — see the timing calls on the track record page." })),
  ];
}

// ------------------------------------------------------------------------------------------ screener
const SCREEN_KEY = "nrscan.screener";
const saved = () => { try { return JSON.parse(localStorage.getItem(SCREEN_KEY) || "null"); } catch { return null; } };
const save = (state) => { try { localStorage.setItem(SCREEN_KEY, JSON.stringify(state)); } catch { /* storage unavailable */ } };

const SCREEN_VERSION = 3;          // version 3: sorted by clicking a column heading (score, highest first, to start)

// Sortable columns: ``first`` is the direction of the first click; empty values always go last.
const COLUMNS = [
  { id: "company", label: "Company", first: "asc", value: (r) => r.symbol },
  { id: "score", label: "Score", first: "desc", value: (r) => (isNum(r.fscore?.score) ? r.fscore.score : null) },
  { id: "price", label: "Price", first: "desc", value: (r) => r.price },
  { id: "cap", label: "Market value", first: "desc", value: (r) => r.market_cap },
  { id: "pe", label: "P/E", first: "asc", value: (r) => (isNum(r.trailing_pe) && r.trailing_pe > 0 ? r.trailing_pe : null) },
  { id: "fpe", label: "Forward P/E", first: "asc", value: (r) => (isNum(r.forward_pe) && r.forward_pe > 0 ? r.forward_pe : null) },
  { id: "yield", label: "Dividend", first: "desc", value: (r) => r.dividend_yield },
  { id: "change", label: "1-year change", first: "desc", value: (r) => r.change_52w },
];
const COLUMN = Object.fromEntries(COLUMNS.map((c) => [c.id, c]));

function sortRows(rows, colId, dir) {
  const col = COLUMN[colId] || COLUMN.score;
  const sign = dir === "asc" ? 1 : -1;
  const empty = (v) => v === null || v === undefined || (typeof v === "number" && !Number.isFinite(v));
  return [...rows].sort((a, b) => {
    const x = col.value(a), y = col.value(b);
    if (empty(x) || empty(y)) return empty(x) === empty(y) ? (b.market_cap || 0) - (a.market_cap || 0) : empty(x) ? 1 : -1;
    const order = typeof x === "string" ? x.localeCompare(y) : x - y;
    return order ? sign * order : (b.market_cap || 0) - (a.market_cap || 0);
  });
}

function sortWords(colId, dir) {
  if (colId === "company") return dir === "asc" ? "by ticker, A to Z" : "by ticker, Z to A";
  const label = { pe: "P/E", fpe: "forward P/E" }[colId] || (COLUMN[colId] || COLUMN.score).label.toLowerCase();
  if (colId === "pe" || colId === "fpe") return `by ${label}, ${dir === "asc" ? "cheapest first" : "most expensive first"}`;
  return `by ${label}, ${dir === "asc" ? "lowest first" : "highest first"}`;
}

function scoreCell(r, waiting) {
  const f = r.fscore;
  if (f && isNum(f.score)) {
    return h("td", { class: `n ${scoreClass(f.score)}`, title: [f.template, f.strength, f.weakness].filter(Boolean).join(" · ") },
      h("b", { class: "num", style: { color: "var(--ci)", "font-size": "15px" }, text: String(Math.round(f.score)) }),
      h("span", { class: "why", text: `${f.grade}${f.passed ? " · above 70" : ""}` }));
  }
  if (f && f.error) return h("td", { class: "n", title: f.error }, h("span", { class: "muted", text: "n/a" }));
  return h("td", { class: "n" }, h("span", { class: "muted small", text: waiting ? "scoring…" : DASH }));
}

export function screenerView(spec, { go }) {
  const stored = saved();
  const fresh = { col: "score", dir: "desc" };
  const state = Object.assign({ region: "us", sector: "", values: { ...(spec.presets[0]?.values || {}) }, preset: spec.presets[0]?.id }, fresh,
    stored && stored.v === SCREEN_VERSION ? stored : stored ? { ...stored, ...fresh } : {}, { v: SCREEN_VERSION });
  if (!COLUMN[state.col]) Object.assign(state, fresh);
  const inputs = {};
  const results = h("div", { class: "stack" });
  const presetChips = h("div", { class: "chips presets", style: { "justify-content": "flex-start" } });
  const select = (label, options, value, onChange) => h("label", { class: "field" }, h("span", { text: label }),
    h("select", { on: { change: (e) => onChange(e.target.value) } }, options.map(([v, t]) => { const o = h("option", { value: v, text: t }); if (v === value) o.selected = true; return o; })));
  const filters = h("div", { class: "filters" }, spec.filters.map((f) => {
    const input = h("input", { type: "number", step: "any", inputmode: "decimal", value: state.values[f.id] ?? "", placeholder: "any", "aria-label": f.label });
    inputs[f.id] = input;
    return h("label", { class: "field", title: f.hint }, h("span", { text: f.label }), h("div", { class: "unit" }, input, h("i", { text: f.unit === "B" ? "billion" : f.unit })), h("small", { class: "muted", text: f.hint }));
  }));
  const read = () => { state.values = {}; Object.entries(inputs).forEach(([id, el]) => { if (el.value !== "") state.values[id] = Number(el.value); }); };
  const paintPresets = () => { presetChips.replaceChildren(...spec.presets.map((p) => h("button", { type: "button", class: "chip", "aria-pressed": String(state.preset === p.id), title: p.text,
    on: { click: () => { state.preset = p.id; state.values = { ...p.values }; Object.assign(state, fresh); Object.entries(inputs).forEach(([id, el]) => { el.value = state.values[id] ?? ""; }); paintPresets(); run(0); } } }, p.name))); };
  let rows = [], last = null, runId = 0, pending = 0;

  const header = (col) => {
    const active = state.col === col.id;
    return h("th", { scope: "col", class: `sortable ${col.id === "company" ? "" : "n"}`, "aria-sort": active ? (state.dir === "asc" ? "ascending" : "descending") : "none" },
      h("button", { type: "button", class: "sorter", title: active ? "Click to flip the order" : `Sort by ${col.label.toLowerCase()}`,
        on: { click: () => { if (active) state.dir = state.dir === "asc" ? "desc" : "asc"; else { state.col = col.id; state.dir = col.first; } save(state); paint(); } } },
      h("span", { text: col.label }), h("span", { class: "arrow", "aria-hidden": "true", text: active ? (state.dir === "asc" ? "▲" : "▼") : "↕" })));
  };

  function paint() {
    const body = last;
    if (!body) return;
    const shown = sortRows(rows, state.col, state.dir);
    const scored = rows.filter((r) => r.fscore).length;
    const more = isNum(body.total) && rows.length < body.total;
    const status = !rows.length ? null : pending > 0
      ? h("div", { class: "notice s-none", "aria-live": "polite" }, h("b", { text: `Scoring ${scored} of ${rows.length} companies… ` }),
        state.col === "score" ? "The list re-sorts as scores come in. The first time takes a few seconds a company; scores are then kept for six hours." : "Scores fill in as they are worked out.")
      : h("div", { class: "notice s-strong" }, h("b", { text: `Sorted ${sortWords(state.col, state.dir)}. ` }), "Click any column heading to sort by it; click it again to flip the order.");
    results.replaceChildren(...[h("p", { class: "lead", text: body.description }), status,
      more ? h("p", { class: "small muted", text: `These are the ${rows.length.toLocaleString("en-US")} largest of the ${body.total.toLocaleString("en-US")} matching companies, and sorting covers these. Narrow the filters (a sector, a smaller size) or load more to include the others.` }) : null,
      rows.length ? h("div", { class: "tablewrap" }, h("table", { class: "screen" },
        h("thead", null, h("tr", null, h("th", { scope: "col", class: "num", text: "#" }), ...COLUMNS.map(header), h("th", { scope: "col" }))),
        h("tbody", null, shown.map((r, i) => h("tr", null,
          h("td", { class: "num muted", text: String(i + 1) }),
          h("td", null, symButton(r.symbol, go, `Run the full check on ${r.symbol}`), h("span", { class: "why", text: r.name })),
          scoreCell(r, pending > 0),
          h("td", { class: "n", text: price(r.price, r.currency) }), h("td", { class: "n", text: money(r.market_cap, r.currency) }),
          h("td", { class: "n", text: isNum(r.trailing_pe) && r.trailing_pe > 0 ? num(r.trailing_pe, 1) : DASH }), h("td", { class: "n", text: isNum(r.forward_pe) && r.forward_pe > 0 ? num(r.forward_pe, 1) : DASH }),
          h("td", { class: "n", text: pct(r.dividend_yield, 1) }), h("td", { class: `n ${isNum(r.change_52w) ? (r.change_52w >= 0 ? "s-strong" : "s-weak") : ""}`, style: { color: "var(--ci, inherit)" }, text: pct(r.change_52w, 0, true) }),
          h("td", { class: "n" }, watchButton(r.symbol, { short: true }))))))) : h("p", { class: "muted", text: "No companies match. Loosen a filter." }),
      more ? h("button", { type: "button", class: "btn", text: `Load the next ${Math.min(100, body.total - rows.length)} (and score them)`, on: { click: () => run(rows.length) } }) : null,
      h("p", { class: "small muted", text: "Figures are Yahoo Finance's, for the last twelve months; a dash means none (a loss-making company has no P/E). The score is the same fundamentals score as the full check (the business, its balance sheet and cash, and its price against its industry); hover a score for its best and worst point. A screen only narrows the field — click a company for the full check, its trust rating and a trade plan." })].filter(Boolean));
  }

  async function scoreRows(id) {
    const wanted = rows.filter((r) => !r.fscore).map((r) => r.symbol);
    if (!wanted.length) { pending = 0; paint(); return; }
    let out = null;
    try {
      const r = await fetch("/api/screener/scores", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ symbols: wanted }) });
      out = r.ok ? await r.json() : null;
    } catch { out = null; }
    if (id !== runId || location.hash !== "#/screener") return;
    if (!out) { pending = 0; paint(); return; }
    let changed = false;
    rows.forEach((r) => { const f = out.scores?.[r.symbol]; if (f && !r.fscore) { r.fscore = f; changed = true; } });
    const before = pending;
    pending = out.pending || 0;
    if (changed || pending !== before) paint();
    if (pending > 0) setTimeout(() => scoreRows(id), 2000);
  }

  async function run(offset) {
    read(); save(state);
    const id = ++runId;
    if (offset === 0) { rows = []; last = null; pending = 0; results.replaceChildren(h("p", { class: "muted", text: "Searching…" })); }
    const params = new URLSearchParams({ region: state.region, sort: "score", offset: String(offset) });
    if (state.sector) params.set("sector", state.sector);
    Object.entries(state.values).forEach(([k, v]) => params.set(k, String(v)));
    let body = null;
    try { const r = await fetch(`/api/screener?${params}`); body = await r.json(); } catch { body = { error: "The scanner is not reachable." }; }
    if (id !== runId) return;
    if (body.error || body.message) { results.replaceChildren(h("div", { class: "notice s-weak", text: body.error || body.message })); return; }
    const known = new Set(rows.map((r) => r.symbol));
    rows = rows.concat((body.rows || []).filter((r) => !known.has(r.symbol)));
    last = body;
    pending = rows.some((r) => !r.fscore) ? 1 : 0;
    paint();
    scoreRows(id);
  }
  paintPresets();
  const form = h("form", { class: "card stack", on: { submit: (e) => { e.preventDefault(); state.preset = null; paintPresets(); run(0); } } },
    h("h2", { text: "Screener" }), h("h1", { class: "page-h", text: "Find companies by their numbers" }),
    h("p", { text: "Filter every US or Canadian company by what it earns, how fast it grows, what it costs and what it pays. Start from a ready-made screen or set your own filters, then click any column heading to sort." }),
    presetChips,
    h("div", { class: "row" }, select("Market", [["us", "United States"], ["ca", "Canada"]], state.region, (v) => { state.region = v; }),
      select("Sector", [["", "All sectors"], ...spec.sectors.map((x) => [x, x])], state.sector, (v) => { state.sector = v; })),
    filters,
    h("div", { class: "row" }, h("button", { type: "submit", class: "btn primary", text: "Search" }),
      h("button", { type: "button", class: "btn", text: "Clear filters", on: { click: () => { Object.values(inputs).forEach((el) => { el.value = ""; }); state.preset = null; paintPresets(); } } })));
  run(0);
  return [form, h("section", { class: "card stack" }, results)];
}

// ------------------------------------------------------------------------------------------ watchlists
export function listsView({ go }) {
  const host = h("div", { class: "stack" });
  const listTabs = h("div", { class: "tabs", role: "tablist", "aria-label": "Watchlists" });
  const body = h("div", { class: "stack" });
  let all = [], current = null;
  const remember = (name) => { try { localStorage.setItem("nrscan.list", name); } catch { /* ignore */ } };
  async function refresh(force) {
    all = await lists(force);
    current = (current && all.find((l) => l.name === current.name)) || activeList(all);
    listTabs.replaceChildren(...all.map((l) => h("button", { type: "button", class: "tab", role: "tab", "aria-selected": String(l.name === current?.name),
      on: { click: () => { current = l; remember(l.name); refresh(false); } } }, h("span", { text: l.name }), h("span", { class: "num muted", text: String(l.symbols.length) }))));
    await paint();
  }
  async function call(url, method, payload) {
    const r = await fetch(url, { method, headers: { "Content-Type": "application/json" }, body: payload ? JSON.stringify(payload) : undefined });
    const out = await r.json().catch(() => null);
    if (!r.ok) { alert(out?.message || "That did not work."); return false; }
    listCache = Promise.resolve(out);
    return true;
  }
  async function paint() {
    if (!current) { body.replaceChildren(h("p", { class: "muted", text: "No lists." })); return; }
    const addInput = h("input", { type: "text", placeholder: "Add a ticker — e.g. AAPL, RY.TO, VFV.TO", "aria-label": "Ticker to add", autocapitalize: "characters", spellcheck: "false" });
    const addForm = h("form", { class: "row", on: { submit: async (e) => { e.preventDefault(); const sym = addInput.value.trim(); if (!sym) return; if (await call(`/api/lists/${encodeURIComponent(current.name)}/symbols`, "POST", { symbol: sym })) refresh(false); } } },
      addInput, h("button", { type: "submit", class: "btn primary", text: "Add" }),
      h("button", { type: "button", class: "btn small", text: "Delete this list", on: { click: async () => { if (confirm(`Delete the list “${current.name}”?`) && await call(`/api/lists/${encodeURIComponent(current.name)}`, "DELETE")) { current = null; refresh(false); } } } }));
    if (!current.symbols.length) { body.replaceChildren(addForm, h("p", { class: "muted", text: "This list is empty. Add tickers here, or use “☆ Add to watchlist” on any report, scan or screen." })); return; }
    body.replaceChildren(addForm, h("p", { class: "muted", text: `Loading ${current.symbols.length} tickers…` }));
    let view = null;
    try { const r = await fetch(`/api/lists/${encodeURIComponent(current.name)}/view`); view = r.ok ? await r.json() : null; } catch { view = null; }
    if (!view) { body.replaceChildren(addForm, h("div", { class: "notice s-weak", text: "The list could not be loaded." })); return; }
    body.replaceChildren(addForm,
      (view.alerts || []).length ? h("div", { class: "notice s-good" }, h("b", { text: "Worth a look today" }), h("ul", { class: "bullets" }, view.alerts.map((a) => h("li", { text: a })))) : null,
      h("div", { class: "tablewrap" }, h("table", null,
        h("thead", null, h("tr", null, ["Company", "Price", "Today", "Price cycle", "Next seasonal window", "Insiders", ""].map((x, i) => h("th", { scope: "col", class: i === 1 || i === 2 ? "n" : "", text: x })))),
        h("tbody", null, view.rows.map((r) => {
          const w = r.window;
          const [statusWord, statusCls] = w ? STATUS_TAG[w.status] || STATUS_TAG.later : [null, "plain"];
          return h("tr", null,
            h("td", null, symButton(r.symbol, go), r.kind_label && r.kind_label !== "ETF" ? tag(r.kind_label, "s-weak", true) : null, h("span", { class: "why", text: r.error ? r.error : `${text(r.name)}${r.kind === "etf" ? " · ETF" : ""}` })),
            h("td", { class: "n", text: price(r.price, r.currency) }),
            h("td", { class: `n ${isNum(r.change_pct) ? (r.change_pct >= 0 ? "s-strong" : "s-weak") : ""}`, style: { color: "var(--ci, inherit)" }, text: pct(r.change_pct, 2, true) }),
            h("td", null, r.phase_label ? tag(r.phase_label, "plain", true) : h("span", { class: "muted", text: DASH }), r.confidence ? h("span", { class: "why", text: `${r.confidence} confidence` }) : null),
            h("td", null, w ? h("div", null, h("b", { text: w.label }), " ", statusWord ? tag(statusWord, statusCls) : null, h("span", { class: "why", text: `rose ${w.hits} of ${w.years} yrs · ${w.status_text}` })) : h("span", { class: "muted", text: "None passed" })),
            h("td", null, r.insider_label ? tag(r.insider_label, r.insider_signal === "cluster_buying" ? "s-strong" : r.insider_signal === "buying" ? "s-good" : "plain") : h("span", { class: "muted", text: r.kind === "etf" ? "n/a" : DASH })),
            h("td", { class: "n" }, h("button", { type: "button", class: "btn small", title: `Remove ${r.symbol}`, text: "Remove", on: { click: async () => { if (await call(`/api/lists/${encodeURIComponent(current.name)}/symbols/${encodeURIComponent(r.symbol)}`, "DELETE")) refresh(false); } } })));
        })))),
      h("p", { class: "small muted", text: "Cycle and seasonal readings are background, not buy signals — see the test on the Scans page. Insider buying means an officer or director bought shares on the open market in the last six months." }));
  }
  const newName = h("input", { type: "text", placeholder: "New list name", "aria-label": "New list name", maxlength: "40" });
  host.append(h("section", { class: "card stack" }, h("h2", { text: "Watchlists" }), h("h1", { class: "page-h", text: "Your lists" }),
    h("p", { text: "Keep the companies and funds you follow in one place, with where each one is in its price swing, its next seasonal window and whether insiders have been buying." }),
    h("div", { class: "spread" }, listTabs,
      h("form", { class: "row", on: { submit: async (e) => { e.preventDefault(); const name = newName.value.trim(); if (name && await call("/api/lists", "POST", { name })) { remember(name); newName.value = ""; current = null; refresh(false); } } } },
        newName, h("button", { type: "submit", class: "btn small", text: "New list" }))),
    body));
  refresh(true);
  return [host];
}

// ------------------------------------------------------------------------------------------ timing record (track page)
export function timingRecordSection(rec, { go }) {
  if (!rec) return null;
  const calls = rec.recent || [];
  return h("section", { class: "card stack" }, h("h2", { text: "Timing calls" }),
    h("p", { text: "Every pick the market timing scan publishes is written down on the day: seasonal windows in their first month, and companies at the low point of their swing. A seasonal call is right if the share is higher when its window closes; a cycle call is right if the share beats its market over the next six months." }),
    h("div", { class: "notice s-none" }, h("b", { text: text(rec.headline) })),
    calls.length ? h("div", { class: "tablewrap" }, h("table", null,
      h("thead", null, h("tr", null, ["Date", "Company", "Call", "Price then", "Graded on", "Share since", "Market since", "Right?"].map((x, i) => h("th", { scope: "col", class: i >= 3 && i !== 4 ? "n" : "", text: x })))),
      h("tbody", null, calls.map((c) => h("tr", null, h("td", { class: "num", text: c.date }),
        h("td", null, symButton(c.symbol, go), h("span", { class: "why", text: c.name })),
        h("td", null, text(c.claim), h("span", { class: "why", text: c.kind === "seasonal" ? "seasonal" : "price cycle" })),
        h("td", { class: "n", text: price(c.price, c.currency) }), h("td", { class: "num", text: c.ends }),
        h("td", { class: "n", text: pct(c.stock_return, 1, true) }), h("td", { class: "n", text: pct(c.market_return, 1, true) }),
        h("td", null, c.graded ? tag(c.hit ? "Yes" : "No", c.hit ? "s-strong" : "s-weak", true) : h("span", { class: "muted", text: "open" }))))))) : null);
}
