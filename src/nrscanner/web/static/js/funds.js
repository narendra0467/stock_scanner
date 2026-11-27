// ETF report and the market-mood (fear & greed) meter. Pure builders: they return DOM nodes; app.js places them.
import { DASH, clamp, dateText, h, isNum, money, pct, price, s, safeUrl, tag, text, toneClass } from "./util.js";

// ------------------------------------------------------------------------------------------ mood meter
const BANDS = [[0, 25, "Extreme fear", "var(--bad)"], [25, 45, "Fear", "var(--series-2)"], [45, 56, "Neutral", "var(--axis)"],
  [56, 76, "Greed", "var(--ok)"], [76, 100, "Extreme greed", "var(--good)"]];
const moodClass = (label) => ({ "Extreme fear": "s-weak", Fear: "s-weak", Neutral: "s-none", Greed: "s-strong", "Extreme greed": "s-strong" }[label] || "s-none");

function polar(cx, cy, r, value) {
  const a = Math.PI - (clamp(value, 0, 100) / 100) * Math.PI;
  return [cx + r * Math.cos(a), cy - r * Math.sin(a)];
}

/** Half-circle gauge: five coloured bands, a needle at the score, the number and the mood underneath. */
export function moodGauge(mood, { width = 260 } = {}) {
  const value = isNum(mood?.score) ? mood.score : null;
  const cx = 100, cy = 100, r = 78;
  const svg = s("svg", { viewBox: "0 0 200 146", width, height: Math.round(width * 0.73), "aria-hidden": "true" });
  BANDS.forEach(([from, to, , color]) => {
    const [x1, y1] = polar(cx, cy, r, from + 0.6), [x2, y2] = polar(cx, cy, r, to - 0.6);
    svg.append(s("path", { d: `M ${x1} ${y1} A ${r} ${r} 0 0 1 ${x2} ${y2}`, fill: "none", stroke: color, "stroke-width": 16,
      opacity: value !== null && value >= from && value < (to === 100 ? 101 : to) ? 1 : 0.38 }));
  });
  [["Fear", cx - r], ["Greed", cx + r]].forEach(([word, x]) => {
    svg.append(s("text", { x, y: cy + 20, "text-anchor": "middle", "font-size": 10, fill: "var(--muted)" }, word));
  });
  if (value !== null) {
    const [nx, ny] = polar(cx, cy, r - 14, value);
    svg.append(s("line", { x1: cx, y1: cy, x2: nx, y2: ny, stroke: "var(--ink)", "stroke-width": 3.5, "stroke-linecap": "round" }),
      s("circle", { cx, cy, r: 6, fill: "var(--ink)" }));
  }
  svg.append(s("text", { x: cx, y: cy + 42, "text-anchor": "middle", "font-size": 24, "font-weight": 700, fill: "var(--ink)", "font-family": "var(--mono)" }, value === null ? DASH : String(Math.round(value))));
  return h("div", { class: "gauge", role: "img", "aria-label": value === null ? "Market mood not available" : `Market mood ${Math.round(value)} out of 100: ${mood.label}` }, svg);
}

function moodBar(score, label) {
  const b = h("div", { class: `bar ${moodClass(label)}` });
  if (isNum(score)) b.append(h("i", { style: { width: `${clamp(score, 0, 100)}%` } }));
  b.append(h("u", { style: { left: "50%" } }));
  return b;
}

function sparkline(points) {
  const values = (points || []).filter((p) => isNum(p.score));
  if (values.length < 3) return null;
  const w = 600, hgt = 90, step = w / (values.length - 1);
  const y = (v) => hgt - (clamp(v, 0, 100) / 100) * hgt;
  const line = values.map((p, i) => `${(i * step).toFixed(1)},${y(p.score).toFixed(1)}`).join(" ");
  return h("div", { class: "spark" },
    s("svg", { viewBox: `0 0 ${w} ${hgt}`, preserveAspectRatio: "none", role: "img", "aria-label": "Market mood over the last year" },
      s("rect", { x: 0, y: 0, width: w, height: y(75), fill: "var(--good-soft)" }),
      s("rect", { x: 0, y: y(25), width: w, height: hgt - y(25), fill: "var(--bad-soft)" }),
      s("line", { x1: 0, x2: w, y1: y(50), y2: y(50), stroke: "var(--axis)", "stroke-dasharray": "4 4" }),
      s("polyline", { points: line, fill: "none", stroke: "var(--accent)", "stroke-width": 2.2, "vector-effect": "non-scaling-stroke" })),
    h("div", { class: "spread small muted" }, h("span", { text: dateText(values[0].date) }), h("span", { text: "Greed above the green band, fear in the red band" }), h("span", { text: "Today" })));
}

/** The meter card. ``compact`` shows the gauge, the mood and what it means, with a link to the full page. */
export function moodCard(mood, { compact = false } = {}) {
  if (!mood || !isNum(mood.score)) {
    return h("section", { class: "card stack mood" }, h("h2", { text: "Market mood" }), h("p", { class: "muted", text: text(mood?.headline || "Measuring the market mood…") }));
  }
  const head = h("div", { class: "mood-head" }, moodGauge(mood, { width: compact ? 210 : 280 }),
    h("div", { class: "stack", style: { gap: "8px" } },
      h("div", { class: "row" }, tag(mood.label, moodClass(mood.label), true), mood.as_of ? h("span", { class: "small muted", text: `US market · ${dateText(mood.as_of)}` }) : null),
      h("p", { class: "lead", text: text(mood.headline) }),
      h("div", { class: `notice ${moodClass(mood.label)}`, text: text(mood.meaning) }),
      (mood.compare || []).length ? h("div", { class: "row small" }, mood.compare.map((c) => h("span", { class: "muted" }, `${c.label}: `, h("b", { style: { color: "var(--ink)" }, text: `${Math.round(c.score)} (${c.mood})` })))) : null));
  if (compact) {
    return h("section", { class: "card stack mood", "aria-label": "Market mood" },
      h("div", { class: "spread" }, h("h2", { class: "section-title", style: { margin: 0 }, text: "Market mood — fear & greed" }), h("a", { href: "#/mood", class: "small", text: "What is behind it →" })), head);
  }
  return h("section", { class: "card stack mood", "aria-label": "Market mood" },
    h("h2", { text: "Market mood — fear & greed" }), head,
    mood.vix_text ? h("div", { class: "notice s-none" }, h("b", { text: `VIX ${isNum(mood.vix) ? mood.vix.toFixed(1) : DASH} — the “fear index”` }), mood.vix_text) : null,
    h("h3", { class: "sub", text: "The seven readings behind it" }),
    h("div", { class: "rc" }, (mood.components || []).map((c) => h("div", { class: `rc-row mood-row ${moodClass(c.label)}` },
      h("div", null, h("div", { class: "q", text: c.name }), h("div", { class: "small muted", text: c.explanation })),
      h("div", { class: "stack", style: { gap: "6px" } }, h("div", { class: "row", style: { gap: "8px" } }, h("b", { class: "num", text: isNum(c.score) ? String(Math.round(c.score)) : DASH }), tag(text(c.label), moodClass(c.label))), moodBar(c.score, c.label)),
      h("div", { class: "a", text: text(c.reading) })))),
    h("h3", { class: "sub", text: "The last 12 months" }), sparkline(mood.history),
    h("ul", { class: "bullets small" }, (mood.notes || []).map((n) => h("li", { text: n }))));
}

// ------------------------------------------------------------------------------------------ ETF report
const CHECK = { pass: ["✓", "s-strong", "Good"], warn: ["!", "s-mixed", "Watch"], fail: ["✕", "s-weak", "Problem"], info: ["i", "s-none", "Good to know"] };

function weightRows(rows, { link = false, go = null, scale = null } = {}) {
  const top = scale || Math.max(...rows.map((r) => r.weight || 0), 0.0001);
  return h("div", { class: "tablewrap" }, h("table", { class: "weights" },
    h("tbody", null, rows.map((r) => h("tr", null,
      h("td", null,
        link && r.symbol && go ? h("button", { type: "button", class: "linklike", title: r.is_fund ? `Check ${r.symbol}` : `Scan ${r.symbol}`, on: { click: () => go(r.symbol) } }, h("b", { class: "num", text: r.symbol })) : r.symbol ? h("b", { class: "num", text: r.symbol }) : null,
        h("span", { class: link ? "why" : "", text: text(r.name) })),
      h("td", { class: "wbar" }, h("div", { class: "bar s-none" }, h("i", { style: { width: `${clamp(((r.weight || 0) / top) * 100, 0, 100)}%`, background: "var(--accent)" } }))),
      h("td", { class: "num n", text: pct(r.weight, 1) }),
      link ? h("td", { class: "n" }, safeUrl(r.url) ? h("a", { href: r.url, target: "_blank", rel: "noopener noreferrer", class: "small", text: "Yahoo ↗", title: `${r.name} on Yahoo Finance` }) : null) : null)))));
}

/** Everything below the top bar for an ETF. ``go`` scans a symbol; ``chart`` is a built chart block or null. */
export function etfView(r, { go, chart, mood }) {
  const ccy = r.currency;
  const up = isNum(r.change_pct) && r.change_pct >= 0;
  const yahoo = safeUrl(r.yahoo_url), holdingsUrl = safeUrl(r.holdings_url);
  const answer = h("section", { class: `card verdict answer ${toneClass(r.answer_tone)}`, "aria-labelledby": "etf-answer" },
    r.warning ? h("div", { class: "notice s-weak", role: "alert" }, h("b", { text: "Warning: " }), r.warning) : null,
    h("div", { class: "section-title", style: { margin: 0 }, text: "Is this a good fund to own?" }),
    h("h1", { id: "etf-answer", text: text(r.answer) }),
    h("p", { text: text(r.answer_reason) }),
    h("div", { class: "row small muted" }, h("b", { style: { color: "var(--ink)" }, text: `${text(r.name)} (${r.symbol})` }),
      h("span", { text: `${price(r.price, ccy)}${isNum(r.change_pct) ? ` ${up ? "▲" : "▼"} ${pct(Math.abs(r.change_pct), 2)}` : ""}` }),
      r.exchange ? h("span", { text: r.exchange }) : null, r.family ? h("span", { text: r.family }) : null),
    h("div", { class: "row" }, tag(text(r.fund_type_label)), r.category ? tag(r.category) : null,
      yahoo ? h("a", { class: "btn", href: yahoo, target: "_blank", rel: "noopener noreferrer", style: { display: "inline-grid", "place-items": "center", "text-decoration": "none" }, text: "Open on Yahoo Finance ↗" }) : null,
      holdingsUrl ? h("a", { class: "btn", href: holdingsUrl, target: "_blank", rel: "noopener noreferrer", style: { display: "inline-grid", "place-items": "center", "text-decoration": "none" }, text: "All holdings on Yahoo ↗" }) : null));

  const checks = h("section", { class: "card stack" }, h("h2", { text: "The checks an investor runs" }),
    h("ul", { class: "checks etf-checks" }, (r.checks || []).map((c) => { const [mark, cls, word] = CHECK[c.status] || CHECK.info;
      return h("li", { class: cls }, h("span", { class: "mark", "aria-hidden": "true", text: mark }),
        h("div", null, h("div", { class: "q", text: c.question }), h("span", { class: "sr-only", text: ` (${word})` }),
          h("b", { text: c.answer }), c.detail ? h("div", { class: "muted", text: c.detail }) : null)); })));

  const holdings = r.look_through?.length ? r.look_through : r.holdings || [];
  const holds = h("section", { class: "card stack" }, h("h2", { text: "What it holds" }),
    r.holdings_note ? h("div", { class: "notice s-none", text: r.holdings_note }) : null,
    r.look_through?.length && r.holdings?.length ? h("div", null, h("h3", { class: "sub", text: "The fund it owns" }), weightRows(r.holdings, { link: true, go })) : null,
    holdings.length ? h("div", null,
      h("h3", { class: "sub", text: r.look_through?.length ? `Largest companies inside ${r.look_through_of}` : r.fund_type === "portfolio" ? "The funds it owns" : "Largest holdings" }),
      weightRows(holdings, { link: true, go }),
      isNum(r.top10_weight) && r.fund_type !== "portfolio" ? h("p", { class: "small muted", style: { "margin-top": "6px" }, text: `Together the 10 largest are ${pct(r.top10_weight, 0)} of the fund. Click a symbol to analyse it.` }) : h("p", { class: "small muted", style: { "margin-top": "6px" }, text: "Click a symbol to analyse it." })) : null,
    h("div", { class: "grid-2" },
      (r.sectors || []).length ? h("div", null, h("h3", { class: "sub", text: "By industry" }), weightRows(r.sectors)) : null,
      (r.asset_classes || []).length ? h("div", null, h("h3", { class: "sub", text: "By type of investment" }), weightRows(r.asset_classes),
        (r.bond_ratings || []).length ? h("div", { style: { "margin-top": "12px" } }, h("h3", { class: "sub", text: "Bond credit ratings" }), weightRows(r.bond_ratings)) : null) : null));

  const facts = (label, value) => h("div", { class: "fact" }, h("dt", { text: label }), h("dd", { text: value }));
  const perf = h("section", { class: "card stack" }, h("h2", { text: "How it has done" }),
    h("dl", { class: "facts" },
      (r.returns || []).map((x) => facts(x.label, pct(x.value, 1, true))),
      facts("Yearly swings (volatility)", isNum(r.volatility) ? `±${pct(r.volatility, 0)}` : DASH),
      facts("52-week range", `${price(r.fifty_two_week_low, ccy)} – ${price(r.fifty_two_week_high, ccy)}`),
      facts("Cost a year", pct(r.expense_ratio, 2)), facts("Fund size", money(r.assets, ccy)), facts("Payout a year", pct(r.distribution_yield, 1)),
      facts("Started", r.inception ? dateText(r.inception) : DASH)),
    r.worst_drop_text ? h("div", { class: "notice s-none", text: r.worst_drop_text }) : null,
    h("p", { class: "small muted", text: "Returns include distributions, reinvested, before tax. Past returns show what the ride was like, not what comes next." }),
    chart ? chart.element : null);

  const timing = h("section", { class: "card stack" }, h("h2", { text: "Is now a good time to buy?" }),
    h("div", { class: "notice s-none", text: text(r.timing) }));

  return [answer, checks, holds, perf, timing, mood,
    (r.glossary || []).length ? h("section", { class: "card" }, h("details", null, h("summary", { class: "section-title", style: { cursor: "pointer", margin: 0 }, text: "Words used in this report" }),
      h("dl", { class: "glossary" }, r.glossary.flatMap((g) => [h("dt", { text: g.term }), h("dd", { text: g.meaning })])))) : null,
    h("footer", { class: "foot" }, (r.notes || []).map((n) => h("div", { text: n })), h("div", { text: text(r.disclaimer) }),
      r.description ? h("details", null, h("summary", { class: "linklike", text: "The fund's own description" }), h("p", { class: "small", text: r.description })) : null)];
}
