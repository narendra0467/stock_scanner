// Portfolio page: what you own, what is really inside it, how a bad year would hit it, and what a fund manager would flag.
import { DASH, clamp, currencySymbol, dateText, h, isNum, pct, price, tag, text } from "./util.js";

const MARK = { fail: ["✕", "s-weak", "Problem"], warn: ["!", "s-mixed", "Watch"], info: ["i", "s-none", "Good to know"] };
const symButton = (sym, go) => h("button", { type: "button", class: "linklike", title: `Open the full check of ${sym}`, on: { click: () => go(sym) } }, h("b", { class: "num", text: sym }));
const today = () => new Date().toLocaleDateString("en-CA");          // YYYY-MM-DD in local time

/** Whole money: C$24,310 / -$1,205 / +C$310 when signed. */
export function cash(v, ccy, signed = false) {
  if (!isNum(v)) return DASH;
  const body = currencySymbol(ccy) + Math.round(Math.abs(v)).toLocaleString("en-US");
  return (v < 0 ? "-" : signed && Math.round(v) > 0 ? "+" : "") + body;
}
const toneOf = (v) => (isNum(v) ? (v >= 0 ? "s-strong" : "s-weak") : "");

/** "+ Portfolio" button for report pages: opens the portfolio form with the ticker filled in. */
export function portfolioButton(symbol) {
  return h("a", { class: "btn small", href: `#/portfolio?add=${encodeURIComponent(symbol)}`, title: `Record a purchase of ${symbol} in your portfolio`,
    style: { display: "inline-grid", "place-items": "center", "text-decoration": "none" }, text: "+ Portfolio" });
}

async function send(url, method, payload) {
  try {
    const r = await fetch(url, { method, headers: { "Content-Type": "application/json" }, body: payload ? JSON.stringify(payload) : undefined });
    const out = await r.json().catch(() => null);
    return r.ok ? { ok: true, body: out } : { ok: false, message: out?.message || `That did not work (HTTP ${r.status}).` };
  } catch {
    return { ok: false, message: "The scanner is not reachable. Is it still running?" };
  }
}

// ------------------------------------------------------------------------------------------ add-a-trade form
function tradeForm({ prefill, onSaved }) {
  const msg = h("div", { "aria-live": "polite" });
  const sym = h("input", { type: "text", name: "symbol", placeholder: "e.g. AAPL, RY.TO, VFV.TO", autocapitalize: "characters", spellcheck: "false", required: true, maxlength: "20" });
  const side = h("select", { name: "side" }, h("option", { value: "buy", text: "Bought" }), h("option", { value: "sell", text: "Sold" }));
  const shares = h("input", { type: "number", name: "shares", min: "0", step: "any", inputmode: "decimal", required: true, placeholder: "10" });
  const unit = h("i", { text: "" });
  const priceIn = h("input", { type: "number", name: "price", min: "0", step: "any", inputmode: "decimal", required: true, placeholder: "per share" });
  const dateIn = h("input", { type: "date", name: "date", value: today(), max: today(), required: true });
  const note = h("input", { type: "text", name: "note", maxlength: "240", placeholder: "Optional — e.g. “cloud sales growing 30%”" });
  const hint = h("div", { class: "small muted" });
  let looked = "";
  async function lookup() {
    const q = sym.value.trim().toUpperCase();
    if (!q || q === looked) return;
    looked = q;
    hint.textContent = "Looking it up…";
    let r = null;
    try { const resp = await fetch(`/api/quote?${new URLSearchParams({ symbol: q })}`); r = resp.ok ? await resp.json() : null; } catch { r = null; }
    if (sym.value.trim().toUpperCase() !== q) return;
    if (!r) { hint.replaceChildren(h("span", { class: "s-weak", style: { color: "var(--ci)" }, text: `Yahoo Finance has no quote for ${q}. Canadian listings end in .TO (RY.TO).` })); unit.textContent = ""; return; }
    unit.textContent = r.currency;
    if (!priceIn.value && isNum(r.price)) priceIn.value = String(Math.round(r.price * 100) / 100);
    hint.replaceChildren(...[h("b", { text: r.name }), ` · ${r.kind_label || "Stock"} · now ${price(r.price, r.currency)}`,
      r.kind === "leveraged" ? h("div", { class: "notice s-weak", style: { "margin-top": "6px" }, text: `${r.kind_label}: it resets every day and is built for day-trading. Held for months it can lose money even when what it follows goes up.` }) : null].filter(Boolean));
  }
  sym.addEventListener("change", lookup);
  sym.addEventListener("blur", lookup);
  const field = (label, input, small) => h("label", { class: "field" }, h("span", { text: label }), input, small ? h("small", { class: "muted", text: small }) : null);
  const form = h("form", { class: "stack", on: { submit: async (e) => {
    e.preventDefault();
    const payload = { symbol: sym.value.trim(), side: side.value, shares: Number(shares.value), price: Number(priceIn.value), date: dateIn.value, note: note.value.trim() };
    msg.replaceChildren(h("span", { class: "muted", text: "Saving…" }));
    const out = await send("/api/portfolio/trades", "POST", payload);
    if (!out.ok) { msg.replaceChildren(h("div", { class: "notice s-weak", text: out.message })); return; }
    msg.replaceChildren(h("div", { class: "notice s-strong", text: `Saved: ${payload.side === "buy" ? "bought" : "sold"} ${payload.shares} ${payload.symbol.toUpperCase()}.` }));
    sym.value = ""; shares.value = ""; priceIn.value = ""; note.value = ""; hint.textContent = ""; unit.textContent = ""; looked = "";
    onSaved();
  } } },
  h("div", { class: "filters" },
    field("Ticker", sym), field("Bought or sold", side), field("Shares", shares),
    h("label", { class: "field" }, h("span", { text: "Price per share" }), h("div", { class: "unit" }, priceIn, unit), h("small", { class: "muted", text: "In the currency it trades in" })),
    field("Date", dateIn), field("Why (your note)", note, "Write down the reason. It is shown back to you if the price drops.")),
  hint, h("div", { class: "row" }, h("button", { type: "submit", class: "btn primary", text: "Add trade" })), msg);
  if (prefill) { sym.value = prefill; setTimeout(lookup, 0); }
  return form;
}

// ------------------------------------------------------------------------------------------ sections
function tiles(v) {
  const ccy = v.base;
  const tile = (label, value, sub, cls = "") => h("div", { class: `ptile ${cls}` }, h("span", { class: "l", text: label }), h("b", { class: "v num", text: value }), sub ? h("span", { class: "s", text: sub }) : null);
  const idx = v.index;
  return h("div", { class: "ptiles" },
    tile("Worth today", cash(v.value, ccy), `cost ${cash(v.cost, ccy)}`),
    tile("Last trading day", cash(v.day_change, ccy, true), pct(v.day_change_pct, 2, true), toneOf(v.day_change)),
    tile("Gain on what you hold", cash(v.gain, ccy, true), pct(v.gain_pct, 1, true), toneOf(v.gain)),
    isNum(v.realized) ? tile("Gain on what you sold", cash(v.realized, ccy, true), "after selling", toneOf(v.realized)) : null,
    idx && isNum(idx.difference) ? tile("Versus the S&P 500", cash(idx.difference, ccy, true), "same money, same days", toneOf(idx.difference)) : null);
}

function alertsSection(v, go) {
  return h("section", { class: "card stack" }, h("h2", { text: "What a fund manager would flag" }),
    h("ul", { class: "checks" }, (v.alerts || []).map((a) => { const [mark, cls, word] = MARK[a.level] || MARK.info;
      return h("li", { class: cls }, h("span", { class: "mark", "aria-hidden": "true", text: mark }),
        h("div", null, h("span", { class: "sr-only", text: `${word}: ` }), h("b", { text: a.title }), a.detail ? h("div", { class: "muted", text: a.detail }) : null,
          a.symbol ? h("div", { style: { "margin-top": "4px" } }, h("button", { type: "button", class: "linklike small", text: `Open ${a.symbol} →`, on: { click: () => go(a.symbol) } })) : null)); })));
}

function weightBar(value, marker = null) {
  const b = h("div", { class: "bar s-none" }, h("i", { style: { width: `${clamp((value || 0) * 100, 0, 100)}%`, background: "var(--accent)" } }));
  if (isNum(marker)) b.append(h("u", { style: { left: `${clamp(marker * 100, 0, 100)}%` }, title: `S&P 500: ${pct(marker, 0)}` }));
  return b;
}

function holdingsSection(v, go) {
  const ccy = v.base;
  const rows = v.positions || [];
  return h("section", { class: "card stack" }, h("h2", { text: "What you own" }),
    h("div", { class: "tablewrap" }, h("table", null,
      h("thead", null, h("tr", null, ["Holding", "Shares", "Avg cost", "Price", "Day", `Value (${ccy})`, "Share of your money", "Gain", "Results"]
        .map((x, i) => h("th", { scope: "col", class: [1, 2, 3, 4, 5, 7].includes(i) ? "n" : "", text: x })))),
      h("tbody", null, rows.map((p) => h("tr", null,
        h("td", null, symButton(p.symbol, go), " ", p.kind === "leveraged" ? tag(p.kind_label || "Leveraged ETF", "s-weak", true) : p.kind === "etf" ? tag("ETF") : null,
          h("span", { class: "why", text: p.error ? p.error : [p.name, p.sector].filter(Boolean).join(" · ") }),
          p.swing ? h("span", { class: `why swingline ${p.swing.action === "sell" ? "s-mixed" : ""}`, text: p.swing.text }) : null,
          (p.notes || []).length ? h("span", { class: "why", style: { "font-style": "italic" }, text: p.notes[p.notes.length - 1] }) : null),
        h("td", { class: "n", text: isNum(p.shares) ? p.shares.toLocaleString("en-US", { maximumFractionDigits: 4 }) : DASH }),
        h("td", { class: "n", text: price(p.avg_cost, p.currency) }),
        h("td", { class: "n", text: price(p.price, p.currency) }),
        h("td", { class: `n ${toneOf(p.change_pct)}`, style: { color: "var(--ci, inherit)" }, text: pct(p.change_pct, 2, true) }),
        h("td", { class: "n", text: cash(p.value_base, ccy) }),
        h("td", { style: { "min-width": "120px" } }, h("div", { class: "row", style: { gap: "8px", "flex-wrap": "nowrap" } }, h("span", { class: "num", style: { "min-width": "44px" }, text: pct(p.weight, 1) }), weightBar(p.weight))),
        h("td", { class: `n ${toneOf(p.gain_pct)}`, style: { color: "var(--ci, inherit)" } }, pct(p.gain_pct, 1, true), h("span", { class: "why", text: cash(p.gain_base, ccy, true) })),
        h("td", null, p.earnings_date ? h("span", { class: "num", text: dateText(p.earnings_date) }) : h("span", { class: "muted", text: p.kind === "stock" ? DASH : "n/a" }))))))),
    (v.currencies || []).length > 1 ? h("p", { class: "small muted", text: `By currency: ${v.currencies.map((c) => `${c.currency} ${pct(c.weight, 0)}`).join(" · ")}${isNum(v.usd_cad) ? ` · 1 USD = ${v.usd_cad.toFixed(4)} CAD` : ""}` }) : null);
}

function exposureSection(v, go) {
  const sectors = (v.sectors || []).filter((r) => r.weight >= 0.0005);
  const companies = v.companies || [];
  const top = Math.max(...sectors.map((r) => Math.max(r.weight, r.benchmark || 0)), 0.0001);
  return h("section", { class: "card stack" }, h("h2", { text: "What you really own — looking inside your funds" }),
    h("p", { class: "muted", text: "Your funds are opened up, so a company you hold directly and through a fund is counted once, at its full size. Industries are compared with the S&P 500 (the thin line)." }),
    h("div", { class: "grid-2" },
      h("div", null, h("h3", { class: "sub", text: "By industry" }),
        h("div", { class: "tablewrap" }, h("table", { class: "weights" }, h("tbody", null, sectors.map((r) => h("tr", null,
          h("td", null, h("b", { text: r.name }), h("span", { class: "why", text: r.sources.slice(0, 6).join(", ") + (r.sources.length > 6 ? "…" : "") })),
          h("td", { class: "wbar" }, weightBar(r.weight / top, isNum(r.benchmark) ? r.benchmark / top : null)),
          h("td", { class: "n" }, h("b", { class: "num", text: pct(r.weight, 0) }), isNum(r.benchmark) ? h("span", { class: "why", text: `S&P ${pct(r.benchmark, 0)}` }) : null))))))),
      h("div", null, h("h3", { class: "sub", text: "Largest companies" }),
        h("div", { class: "tablewrap" }, h("table", { class: "weights" }, h("tbody", null, companies.map((r) => h("tr", null,
          h("td", null, h("b", { text: r.name }), h("span", { class: "why", text: r.direct > 0 && r.via_funds > 0 ? `${pct(r.direct, 1)} directly + ${pct(r.via_funds, 1)} in your funds` : r.direct > 0 ? "owned directly" : `inside ${r.sources.join(", ")}` })),
          h("td", { class: "n" }, h("b", { class: "num", text: pct(r.weight, 1) }), r.direct > 0 && r.via_funds > 0 ? h("span", { class: "why" }, tag("Twice", "s-mixed")) : null)))))),
        isNum(v.look_through_share) ? h("p", { class: "small muted", style: { "margin-top": "6px" }, text: `These name the companies behind ${pct(v.look_through_share, 0)} of your money; the rest is spread across the smaller holdings of your funds.` }) : null)));
}

function scenarioSection(v) {
  const ccy = v.base;
  const rows = v.scenarios || [];
  if (!rows.length) return null;
  return h("section", { class: "card stack" }, h("h2", { text: "If a bad year came again" }),
    h("p", { class: "muted", text: "Your holdings as they are today, put through three real market falls. This is the money you would have to sit through without selling." }),
    h("div", { class: "tablewrap" }, h("table", null,
      h("thead", null, h("tr", null, ["Market fall", "Your holdings", `On today's ${ccy} value`, "S&P 500", "TSX"].map((x, i) => h("th", { scope: "col", class: i ? "n" : "", text: x })))),
      h("tbody", null, rows.map((sc) => h("tr", null,
        h("td", null, h("b", { text: sc.name }), h("span", { class: "why", text: sc.period }), (sc.stand_ins || []).length ? h("span", { class: "why", text: `Stand-ins: ${sc.stand_ins.join(", ")} (too young)` }) : null),
        h("td", { class: `n ${toneOf(sc.portfolio)}`, style: { color: "var(--ci, inherit)", "font-weight": "700" }, text: pct(sc.portfolio, 0, true) }),
        h("td", { class: "n", text: cash(sc.loss_base, ccy, true) }),
        h("td", { class: "n", text: pct(sc.sp500, 0, true) }), h("td", { class: "n", text: pct(sc.tsx, 0, true) })))))),
    h("p", { class: "small muted", text: "Each holding's own fall in its own currency. Holdings that did not trade yet use the S&P 500's fall (times the multiple for a leveraged fund). A deeper fall than the S&P 500 usually means too much in one industry or one company." }));
}

function tradesSection(v, reload, go) {
  const trades = v.trades || [];
  const closed = v.closed || [];
  const msg = h("div", { "aria-live": "polite" });
  return h("section", { class: "card stack" }, h("h2", { text: `Your trades (${trades.length})` }),
    closed.length ? h("p", { class: "small" }, h("b", { text: "Sold completely: " }), closed.map((p, i) => [i ? ", " : "", `${p.symbol} ${cash(p.realized_base, v.base, true)}`])) : null,
    h("details", null, h("summary", { class: "linklike", text: "Show every trade" }),
      h("div", { class: "tablewrap", style: { "margin-top": "8px" } }, h("table", null,
        h("thead", null, h("tr", null, ["Date", "Ticker", "", "Shares", "Price", "Note", ""].map((x, i) => h("th", { scope: "col", class: i === 3 || i === 4 ? "n" : "", text: x })))),
        h("tbody", null, trades.map((t) => h("tr", null,
          h("td", { class: "num", text: t.date }), h("td", null, symButton(t.symbol, go)),
          h("td", null, tag(t.side === "buy" ? "Bought" : "Sold", t.side === "buy" ? "plain" : "s-mixed")),
          h("td", { class: "n", text: t.shares.toLocaleString("en-US", { maximumFractionDigits: 4 }) }),
          h("td", { class: "n", text: t.price.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 4 }) }),
          h("td", { class: "small", text: t.note || "" }),
          h("td", { class: "n" }, h("button", { type: "button", class: "btn small", text: "Delete", title: "Delete this trade", on: { click: async () => {
            if (!confirm(`Delete this trade: ${t.side === "buy" ? "bought" : "sold"} ${t.shares} ${t.symbol} on ${t.date}?`)) return;
            const out = await send(`/api/portfolio/trades/${encodeURIComponent(t.id)}`, "DELETE");
            if (!out.ok) msg.replaceChildren(h("div", { class: "notice s-weak", text: out.message })); else reload();
          } } }))))))), msg));
}

// ------------------------------------------------------------------------------------------ page
export function portfolioView({ go, prefill }) {
  const host = h("div", { class: "stack" });
  const body = h("div", { class: "stack" });
  const baseBtns = ["CAD", "USD"].map((c) => h("button", { type: "button", class: "btn small", "aria-pressed": "false", text: c, title: `Show totals in ${c}`, on: { click: async () => {
    const out = await send("/api/portfolio/base", "POST", { base: c });
    if (out.ok) load();
  } } }));
  async function load() {
    body.replaceChildren(h("p", { class: "muted", text: "Loading prices and looking inside your funds…" }));
    let v = null;
    try { const r = await fetch("/api/portfolio"); v = r.ok ? await r.json() : null; } catch { v = null; }
    if (!location.hash.startsWith("#/portfolio")) return;
    if (!v) { body.replaceChildren(h("div", { class: "notice s-weak", text: "The portfolio could not be loaded. Is the scanner still running?" })); return; }
    baseBtns.forEach((b) => b.setAttribute("aria-pressed", String(b.textContent === v.base)));
    const parts = [];
    (v.errors || []).forEach((e) => parts.push(h("div", { class: "notice s-weak", text: e })));
    if (!(v.positions || []).length && !(v.trades || []).length) {
      parts.push(h("div", { class: "notice s-none", text: (v.notes || [])[0] || "Add your first trade above." }));
      body.replaceChildren(...parts.filter(Boolean));
      return;
    }
    if ((v.positions || []).length) {
      parts.push(h("section", { class: "card stack" }, tiles(v), v.index ? h("p", { class: "small", text: v.index.text }) : null));
      parts.push(alertsSection(v, go), holdingsSection(v, go), exposureSection(v, go), scenarioSection(v));
    }
    parts.push(tradesSection(v, load, go));
    parts.push(h("footer", { class: "foot" }, (v.notes || []).map((n) => h("div", { text: n })),
      h("div", { text: "A record for your own use, not financial advice. Prices from Yahoo Finance can be late or wrong; your broker's statement is the official record." })));
    body.replaceChildren(...parts.filter(Boolean));
  }
  host.append(h("section", { class: "card stack" }, h("h2", { text: "Portfolio" }),
    h("div", { class: "spread" }, h("h1", { class: "page-h", text: "What you own" }), h("div", { class: "row", role: "group", "aria-label": "Show totals in" }, h("span", { class: "small muted", text: "Totals in" }), ...baseBtns)),
    h("p", { text: "Record what you buy and sell. The page keeps your holdings up to date and checks the whole portfolio the way a fund manager would: how much rides on one company or one industry, what your funds really hold, how a bad year would hit you, and whether you are doing better than just owning the S&P 500." }),
    tradeForm({ prefill, onSaved: load })), body);
  load();
  return [host];
}
