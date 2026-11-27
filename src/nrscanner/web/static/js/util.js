// DOM + formatting helpers. Every string from the API reaches the page through textContent — never innerHTML.

export const DASH = "—";
export const isNum = (v) => typeof v === "number" && Number.isFinite(v);

/** Create an element. attrs: class, text, on:{event: fn}, dataset:{}, style:{}, plus plain attributes. */
export function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  applyAttrs(el, attrs);
  appendKids(el, kids);
  return el;
}

const SVG_NS = "http://www.w3.org/2000/svg";
export function s(tag, attrs, ...kids) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "text") el.textContent = String(v);
    else if (k === "on") for (const [ev, fn] of Object.entries(v)) el.addEventListener(ev, fn);
    else el.setAttribute(k, String(v));
  }
  appendKids(el, kids);
  return el;
}

function applyAttrs(el, attrs) {
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = String(v);
    else if (k === "on") for (const [ev, fn] of Object.entries(v)) el.addEventListener(ev, fn);
    else if (k === "dataset") Object.assign(el.dataset, v);
    else if (k === "style") for (const [p, val] of Object.entries(v)) el.style.setProperty(p, String(val));
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, String(v));
  }
}

function appendKids(el, kids) {
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
}

export const clear = (el) => { while (el.firstChild) el.removeChild(el.firstChild); return el; };
export const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

// ---------------------------------------------------------------- formatting
const SYMBOLS = { USD: "$", CAD: "C$", EUR: "€", GBP: "£", JPY: "¥", TWD: "NT$", KRW: "₩", CNY: "CN¥", AUD: "A$", HKD: "HK$" };
export const currencySymbol = (c) => (c ? SYMBOLS[String(c).toUpperCase()] ?? `${String(c).toUpperCase()} ` : "$");

export function price(v, currency) {
  if (!isNum(v)) return DASH;
  const a = Math.abs(v);
  const d = a >= 1 ? 2 : a >= 0.1 ? 3 : 4;
  return (v < 0 ? "-" : "") + currencySymbol(currency) + a.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
}

export function compact(v, d = 1) {
  if (!isNum(v)) return DASH;
  const a = Math.abs(v), sign = v < 0 ? "-" : "";
  for (const [t, sfx] of [[1e12, "T"], [1e9, "B"], [1e6, "M"], [1e3, "K"]]) {
    if (a >= t) return sign + (a / t).toFixed(d) + sfx;
  }
  return sign + (a >= 100 || Number.isInteger(a) ? a.toFixed(0) : a.toFixed(2));
}

export const money = (v, currency, d = 1) => (isNum(v) ? (v < 0 ? "-" : "") + currencySymbol(currency) + compact(Math.abs(v), d) : DASH);

export function pct(v, d = 1, signed = false) {
  if (!isNum(v)) return DASH;
  const x = v * 100;
  const body = Math.abs(x).toLocaleString("en-US", { minimumFractionDigits: Math.abs(x) >= 1000 ? 0 : d, maximumFractionDigits: Math.abs(x) >= 1000 ? 0 : d });
  const zero = Number(body.replace(/,/g, "")) === 0;          // -0.04% rounds to 0.0%, shown without a sign
  const sign = zero ? "" : x < 0 ? "-" : signed && x > 0 ? "+" : "";
  return sign + body + "%";
}

export const num = (v, d = 1) => (isNum(v) ? v.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d }) : DASH);
export const score = (v) => (isNum(v) ? String(Math.round(v)) : DASH);
export const text = (v) => (v === null || v === undefined || v === "" ? DASH : String(v));

export function dateText(v) {
  if (!v) return DASH;
  const d = new Date(String(v).length === 10 ? `${v}T12:00:00` : v);
  return Number.isNaN(d.getTime()) ? String(v) : d.toLocaleDateString("en-CA", { year: "numeric", month: "short", day: "numeric" });
}

/** Score -> status class. One function for every score on the page; the gate decides "good". */
export function scoreClass(v, gate = 70) {
  if (!isNum(v)) return "s-none";
  if (v >= 80) return "s-strong";
  if (v > gate) return "s-good";
  if (v >= 50) return "s-mixed";
  return "s-weak";
}
export const toneClass = (tone) => ({ positive: "s-strong", negative: "s-weak", neutral: "s-mixed" }[tone] || "s-none");
export const severityClass = (sev) => ({ critical: "s-weak", warning: "s-mixed", info: "s-none" }[sev] || "s-none");

export function safeUrl(u) {
  try {
    const url = new URL(String(u));
    return url.protocol === "http:" || url.protocol === "https:" ? url.href : null;
  } catch { return null; }
}

// ---------------------------------------------------------------- small shared components
/** Circular score gauge with the gate marked on the ring. */
export function ring(value, { size = 56, gate = null, big = false, caption = null, label = "Score" } = {}) {
  const r = 42, c = 2 * Math.PI * r;
  const v = isNum(value) ? clamp(value, 0, 100) : null;
  const wrap = h("div", { class: `ring ${big ? "big" : ""} ${scoreClass(value, gate ?? 70)}`, style: { "--size": `${size}px` }, role: "img",
    "aria-label": `${label}: ${v === null ? "not available" : `${Math.round(v)} out of 100`}${gate !== null ? `, gate at ${gate}` : ""}` });
  const svg = s("svg", { viewBox: "0 0 100 100", "aria-hidden": "true" },
    s("circle", { cx: 50, cy: 50, r, fill: "none", stroke: "var(--surface-3)", "stroke-width": big ? 7 : 9 }),
    v !== null && s("circle", { cx: 50, cy: 50, r, fill: "none", stroke: "var(--c)", "stroke-width": big ? 7 : 9, "stroke-linecap": "round",
      "stroke-dasharray": `${(v / 100) * c} ${c}`, transform: "rotate(-90 50 50)" }));
  if (gate !== null) {
    const a = (gate / 100) * 2 * Math.PI - Math.PI / 2;
    svg.append(s("line", { x1: 50 + Math.cos(a) * 34, y1: 50 + Math.sin(a) * 34, x2: 50 + Math.cos(a) * 50, y2: 50 + Math.sin(a) * 50,
      stroke: "var(--ink)", "stroke-width": 2.5, "stroke-linecap": "round" }));
  }
  wrap.append(svg, h("div", { class: "val", text: v === null ? DASH : big ? v.toFixed(1) : Math.round(v) }));
  if (caption) wrap.append(h("div", { class: "cap", text: caption }));
  return wrap;
}

/** Horizontal 0-100 bar, optional marker (e.g. the gate). */
export function bar(value, { gate = 70, marker = null } = {}) {
  const b = h("div", { class: `bar ${scoreClass(value, gate)}` });
  if (isNum(value)) b.append(h("i", { style: { width: `${clamp(value, 0, 100)}%` } }));
  if (isNum(marker)) b.append(h("u", { style: { left: `${clamp(marker, 0, 100)}%` } }));
  return b;
}

export const tag = (label, cls = "plain", withDot = false) => h("span", { class: `tag ${cls}` }, withDot && h("i", { class: "dot" }), label);

const tip = () => document.getElementById("tooltip");
export function showTip(evt, content) {
  const t = tip();
  if (!t) return;
  t.textContent = content;
  t.hidden = false;
  const pad = 12, w = t.offsetWidth, hgt = t.offsetHeight;
  t.style.left = `${clamp(evt.clientX + pad, 4, window.innerWidth - w - 4)}px`;
  t.style.top = `${clamp(evt.clientY - hgt - pad, 4, window.innerHeight - hgt - 4)}px`;
}
export const hideTip = () => { const t = tip(); if (t) t.hidden = true; };
