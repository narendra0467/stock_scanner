// Swings page: US momentum stocks through 2x funds — today's dip setups, the tested exit plans, a tester for
// your own plan, and paper trades. Every figure comes from the server; this file only lays it out.
import { DASH, dateText, h, isNum, pct, price, tag, text } from "./util.js";

const VERDICT = { works: ["Had an edge", "s-strong"], weak: ["Barely", "s-mixed"], fails: ["Lost money", "s-weak"] };
const PLAN_KEY = "nrscan.swingplan";
const FIRST_ROWS = 25;
const symButton = (sym, go) => h("button", { type: "button", class: "linklike", title: `Run the full check on ${sym}`, on: { click: () => go(sym) } }, h("b", { class: "num", text: sym }));
const store = {
  get() { try { const v = JSON.parse(localStorage.getItem(PLAN_KEY)); return v && typeof v === "object" ? v : null; } catch { return null; } },
  set(v) { try { localStorage.setItem(PLAN_KEY, JSON.stringify(v)); } catch { /* storage unavailable */ } },
};
const planQuery = (p) => new URLSearchParams({ target: String(p.target || 0), stop: String(p.stop || 0), days: String(p.days || 10), bounce: String(!!p.bounce) });
const tone = (v) => (isNum(v) ? (v > 0 ? "s-strong" : v < 0 ? "s-weak" : "") : "");
const signed = (v, d = 1) => h("span", { class: tone(v), style: { color: "var(--ci, inherit)" }, text: pct(v, d, true) });
const count = (n) => (isNum(n) ? n.toLocaleString("en-US") : DASH);

function table(head, numeric, rows) {
  return h("div", { class: "tablewrap" }, h("table", { class: "swings" },
    h("thead", null, h("tr", null, head.map((x, i) => h("th", { scope: "col", class: numeric.includes(i) ? "n" : "", text: x })))),
    h("tbody", null, rows)));
}

// ------------------------------------------------------------------------------------------ today's setups
function setupBlock(r, go) {
  const f = r.fund;
  return h("div", { class: "setup" },
    h("div", { class: "row" }, symButton(r.symbol, go), h("span", { class: "muted", text: `${text(r.name)} · ${price(r.price, "USD")}` }),
      f ? tag(`2x fund: ${f.symbol}`, "s-good") : tag("No 2x fund", "plain"),
      f && f.thin ? tag("Thinly traded", "s-mixed", true) : null,
      r.earnings_soon ? tag(`Reports results ${dateText(r.earnings_date)}`, "s-weak", true) : null),
    h("p", { text: r.text }),
    h("div", { class: "row small muted" },
      h("span", { text: `Six-month gain ${pct(r.gain_6m, 0, true)}` }),
      h("span", { text: `Last three days ${pct(r.fall_3d, 1, true)}` }),
      isNum(r.day_range) ? h("span", { text: `A normal day ${f ? `for ${f.symbol}` : "at 2x"}: about ${pct(r.day_range, 1)} between high and low` }) : null,
      f && isNum(f.price) ? h("span", { text: `${f.symbol} closed at ${price(f.price, "USD")}` }) : null));
}

function setupsSection(r, go) {
  const setups = r.setups || [];
  return h("section", { class: "card stack" }, h("h2", { text: "Dip setups" }),
    h("p", { class: "lead", text: r.headline }),
    h("p", { class: "small", text: "A dip setup is a momentum stock that has just fallen sharply for two or three days while still in its uptrend. It is the only entry that had an edge in the test below. The buy would be at the next morning's open." }),
    setups.length ? setups.map((s) => setupBlock(s, go))
      : h("p", { class: "muted", text: "None today. Dip setups come in bunches, mostly on days when the whole market falls." }));
}

// ------------------------------------------------------------------------------------------ the test
function evidenceSection(r) {
  const rows = (r.evidence || []).map((e) => {
    const s = e.stats || {}, v = VERDICT[e.verdict];
    return h("tr", null, h("td", null, h("b", { text: e.title })),
      h("td", null, v ? tag(v[0], v[1], true) : DASH),
      h("td", { class: "n", text: count(s.trades) }), h("td", { class: "n", text: pct(s.win_rate, 0) }),
      h("td", { class: "n" }, signed(s.avg, 2)), h("td", { class: "n" }, signed(s.late_avg, 2)),
      h("td", { class: "n", text: e.plan.stop ? pct(s.stopped, 0) : "no stop" }),
      h("td", { class: "n", text: pct(s.worst, 0, true) }), h("td", { class: "n" }, signed(s.any_day_avg, 2)));
  });
  const accounts = (r.evidence || []).filter((e) => e.account && e.account.text);
  const ranges = (r.rows || []).map((x) => x.day_range).filter(isNum).sort((a, b) => a - b);
  const typical = ranges.length ? ranges[Math.floor(ranges.length / 2)] : null;
  return h("section", { class: "card stack" }, h("h2", { text: "First: does any of this work?" }),
    r.bottom_line ? h("div", { class: "notice s-mixed" }, h("b", { text: "The short answer" }), r.bottom_line) : null,
    h("p", { class: "small", text: `Each plan on every past setup in ${r.universe_text} since ${String(r.history_from).slice(0, 4)}, traded as a 2x position after costs. "Any momentum day" is the same exit plan entered on a day picked at random: a plan only has an edge if it beats that.` }),
    table(["Plan", "Verdict", "Past trades", "Made money", "Average a trade", "Since 2017", "Stop was hit", "Worst trade", "Any momentum day"], [2, 3, 4, 5, 6, 7, 8], rows),
    accounts.map((e) => h("div", { class: `notice ${e.verdict === "fails" || e.id === "dip_quick" ? "s-weak" : "s-none"}` }, h("b", { text: `In a real account: ${e.title.toLowerCase()}` }), e.account.text)),
    isNum(typical) ? h("p", { class: "small muted", text: `Why tight stops fail here: for today's momentum stocks, a 2x position typically moves ${pct(typical, 1)} between its high and low in one ordinary day, so a 3–5% stop is hit by normal movement before the trade has had time to work.` }) : null);
}

// ------------------------------------------------------------------------------------------ your own plan
function statsRow(label, s, plan) {
  if (!s) return null;
  return h("tr", null, h("td", null, h("b", { text: label })), h("td", { class: "n", text: count(s.trades) }),
    h("td", { class: "n", text: pct(s.win_rate, 0) }), h("td", { class: "n" }, signed(s.avg, 2)),
    h("td", { class: "n", text: pct(s.avg_win, 1, true) }), h("td", { class: "n", text: pct(s.avg_loss, 1, true) }),
    h("td", { class: "n", text: plan && plan.stop ? pct(s.stopped, 0) : "no stop" }),
    h("td", { class: "n", text: pct(s.worst, 0, true) }), h("td", { class: "n" }, signed(s.late_avg, 2)));
}

function planResult(t) {
  const v = VERDICT[t.verdict] || ["", "s-none"];
  const rows = [statsRow("Your plan, every momentum stock's dips", t.market, t.plan),
    statsRow("The tested plan, the same dips", t.tested, t.tested_plan),
    t.symbol ? statsRow(`Your plan, ${t.symbol}'s dips only`, t.symbol_stats, t.plan) : null,
    t.symbol ? statsRow(`The tested plan, ${t.symbol}'s dips only`, t.symbol_tested, t.tested_plan) : null,
    statsRow("Your plan, buying new 20-day highs instead", t.breakout, t.plan)];
  return h("div", { class: "stack" },
    h("div", { class: `notice ${v[1]}` }, h("b", { text: `Your plan: ${t.plan.label}` }), t.text),
    (t.notes || []).map((n) => h("div", { class: "notice s-none", text: n })),
    table(["", "Past trades", "Made money", "Average a trade", "A winner", "A loser", "Stop was hit", "Worst trade", "Since 2017"], [1, 2, 3, 4, 5, 6, 7, 8], rows),
    t.account && t.account.text ? h("div", { class: "notice s-none" }, h("b", { text: "Your plan in a real account" }), t.account.text) : null);
}

function testerSection(r, onPlan) {
  const saved = store.get() || { target: 10, stop: 5, days: 10, bounce: false };
  const field = (label, input, hint) => h("label", { class: "field" }, h("span", { text: label }), input, hint ? h("small", { class: "muted", text: hint }) : null);
  const target = h("input", { type: "number", min: "0", max: "500", step: "0.5", inputmode: "decimal", value: saved.target || "", placeholder: "none" });
  const stop = h("input", { type: "number", min: "0", max: "95", step: "0.5", inputmode: "decimal", value: saved.stop || "", placeholder: "none" });
  const days = h("input", { type: "number", min: "1", max: "60", step: "1", inputmode: "numeric", value: saved.days || 10 });
  const bounce = h("input", { type: "checkbox", checked: !!saved.bounce });
  const symbol = h("input", { type: "text", maxlength: "12", placeholder: "optional, e.g. NVDA", autocapitalize: "characters", spellcheck: "false" });
  const out = h("div", { "aria-live": "polite" });
  const read = () => ({ target: Math.max(0, Number(target.value) || 0), stop: Math.max(0, Number(stop.value) || 0), days: Math.round(Math.min(60, Math.max(1, Number(days.value) || 10))), bounce: bounce.checked });
  let run = 0;
  async function test() {
    const plan = read(), mine = ++run;
    store.set(plan);
    out.replaceChildren(h("p", { class: "muted", text: "Testing your plan on every past dip…" }));
    const q = planQuery(plan);
    if (symbol.value.trim()) q.set("symbol", symbol.value.trim().toUpperCase());
    let body = null, failed = "";
    try { const resp = await fetch(`/api/swings/plan?${q}`); body = await resp.json(); if (!resp.ok) { failed = body.message || "The plan could not be tested."; body = null; } } catch { failed = "The scanner is not reachable."; }
    if (mine !== run) return;
    if (!body) { out.replaceChildren(h("div", { class: "notice s-weak", text: failed })); return; }
    out.replaceChildren(planResult(body));
    onPlan(plan);
  }
  const preset = (label, p) => h("button", { type: "button", class: "chip", text: label, on: { click: () => { target.value = p.target || ""; stop.value = p.stop || ""; days.value = p.days; bounce.checked = p.bounce; test(); } } });
  return h("section", { class: "card stack" }, h("h2", { text: "Test your own exit plan" }),
    h("p", { class: "small", text: "Pick the profit target and stop-loss you would use on a 2x position. The page shows how that exact plan did on every past dip, beside the tested plan, and then grades the paper trades below with it too." }),
    h("form", { class: "stack", on: { submit: (e) => { e.preventDefault(); test(); } } },
      h("div", { class: "swingform" }, field("Take profit at +%", target, "Blank for no target"), field("Stop-loss at −%", stop, "Blank for no stop"),
        field("Sell after (trading days)", days, "10 in the tested plan"), field("One stock only", symbol, "Blank for all of them")),
      h("div", { class: "row" }, h("label", { class: "check" }, bounce, " Also sell on the first bounce (the first close above the 5-day average)"),
        h("button", { type: "submit", class: "btn primary", text: "Test this plan" }))),
    h("div", { class: "row presets" }, h("span", { class: "small muted", text: "Try:" }),
      preset("+10% / −5%", { target: 10, stop: 5, days: 10, bounce: false }), preset("+5% / −3%, 5 days", { target: 5, stop: 3, days: 5, bounce: false }),
      preset("+20% / −10%, 20 days", { target: 20, stop: 10, days: 20, bounce: false }), preset("The tested plan", { target: 0, stop: 20, days: 10, bounce: true })),
    out);
}

// ------------------------------------------------------------------------------------------ the list
function listSection(r, go) {
  const all = r.rows || [];
  const host = h("div");
  let onlyFunds = false, showAll = false;
  const draw = () => {
    const rows = all.filter((x) => !onlyFunds || x.fund);
    const shown = showAll ? rows : rows.slice(0, FIRST_ROWS);
    host.replaceChildren(...[rows.length ? table(["Stock", "Six-month gain", "2x fund", "A normal day at 2x", "Today"], [1, 3], shown.map((x) => h("tr", null,
      h("td", null, symButton(x.symbol, go), h("span", { class: "why", text: [x.name, x.sector].filter(Boolean).join(" · ") })),
      h("td", { class: "n", text: pct(x.gain_6m, 0, true) }),
      h("td", null, x.fund ? [h("b", { class: "num", text: x.fund.symbol }), x.fund.thin ? [" ", tag("thin", "s-mixed")] : null, h("span", { class: "why", text: x.fund.name + ((x.other_funds || []).length ? ` · also ${x.other_funds.join(", ")}` : "") })] : h("span", { class: "muted", text: "none" })),
      h("td", { class: "n", text: isNum(x.day_range) ? `${pct(x.day_range, 1)} high to low` : DASH }),
      h("td", null, x.dip ? tag("Dip today", "s-good", true) : h("span", { class: "muted", text: "In its uptrend" })))))
      : h("p", { class: "muted", text: "None today." }),
      !showAll && rows.length > FIRST_ROWS ? h("button", { type: "button", class: "btn", style: { "margin-top": "8px" }, text: `Show all ${rows.length}`, on: { click: () => { showAll = true; draw(); } } }) : null].filter(Boolean));
  };
  const toggle = h("button", { type: "button", class: "chip", "aria-pressed": "false", text: `Only the ${r.with_fund} with a 2x fund`, on: { click: () => { onlyFunds = !onlyFunds; toggle.setAttribute("aria-pressed", String(onlyFunds)); draw(); } } });
  draw();
  return h("section", { class: "card stack" }, h("h2", { text: "Momentum stocks today" }),
    h("p", { class: "small", text: `${r.text} Strongest first. "Thin" marks a fund traded so little that buying and selling it costs more than the test assumed.` }),
    h("div", { class: "row presets" }, toggle), host);
}

// ------------------------------------------------------------------------------------------ paper trades
const WHY = { bounce: "bounced", stop: "safety stop", target: "target", "day limit": "day limit" };

function recordSection(go) {
  const body = h("div", { class: "stack" }, h("p", { class: "muted", text: "Grading the paper trades…" }));
  let run = 0;
  async function load(plan) {
    const mine = ++run;
    const q = plan ? planQuery(plan) : new URLSearchParams();
    if (plan) q.set("mine", "true");
    let rec = null;
    try { const resp = await fetch(`/api/swings/record?${q}`); rec = resp.ok ? await resp.json() : null; } catch { rec = null; }
    if (mine !== run) return;
    if (!rec) { body.replaceChildren(h("div", { class: "notice s-weak", text: "The paper trades could not be loaded." })); return; }
    const calls = rec.recent || [], yours = !!rec.yours_label;
    const status = (c) => (c.status === "closed" ? tag(c.win ? "Made money" : "Lost", c.win ? "s-strong" : "s-weak", true)
      : c.status === "open" ? h("span", { class: "muted", text: c.reason ? c.reason : `open, day ${c.days ?? 1}` }) : h("span", { class: "muted", text: "buys at the next open" }));
    body.replaceChildren(...[
      h("div", { class: "notice s-none" }, h("b", { text: text(rec.headline) })),
      yours && rec.yours_closed ? h("div", { class: "notice s-none" }, h("b", { text: `Your plan on the same trades (${rec.yours_label})` }),
        `${rec.yours_wins} of ${rec.yours_closed} closed trades made money; ${pct(rec.yours_avg, 1, true)} a trade on average.`) : null,
      calls.length ? table(["Decided", "Stock → fund", "Bought", "Sold", "Why", "Result", "S&P 500, same days", yours ? "Your plan" : null, ""].filter((x) => x !== null),
        yours ? [5, 6, 7] : [5, 6], calls.map((c) => h("tr", null, h("td", { class: "num", text: c.date }),
          h("td", null, symButton(c.symbol, go), " → ", h("b", { class: "num", text: c.fund }), h("span", { class: "why", text: c.name })),
          h("td", null, c.entry_date ? [h("span", { class: "num", text: c.entry_date }), h("span", { class: "why", text: price(c.entry_price, "USD") })] : DASH),
          h("td", null, c.exit_date ? [h("span", { class: "num", text: c.exit_date }), h("span", { class: "why", text: price(c.exit_price, "USD") })] : DASH),
          h("td", { class: "small", text: c.status === "closed" ? WHY[c.reason] || text(c.reason) : DASH }),
          h("td", { class: "n" }, signed(c.ret, 1)), h("td", { class: "n" }, signed(c.index_ret, 1)),
          yours ? h("td", { class: "n" }, signed(c.yours_ret, 1), c.yours_status === "closed" && c.yours_reason ? h("span", { class: "why", text: WHY[c.yours_reason] || c.yours_reason }) : null) : null,
          h("td", null, status(c))))) : null].filter(Boolean));
  }
  load(store.get());
  const section = h("section", { class: "card stack" }, h("h2", { text: "Paper trades" }),
    h("p", { class: "small", text: "Every dip setup that has a 2x fund is written down on the day, bought on paper at the next open and closed by the tested plan, using the fund's real prices. Nothing is bought. This is the record to judge the method by before using money: wait for at least 30 closed trades." }),
    body);
  return { section, reload: load };
}

/** The whole swings page for a finished scan. */
export function swingsView(r, { go, rerun }) {
  const record = recordSection(go);
  return [
    h("section", { class: "card stack" }, h("h2", { text: "Quick swings" }),
      h("h1", { class: "page-h", text: "US momentum stocks through 2x funds" }),
      h("p", { text: "A 2x fund moves twice a stock's move each day, up and down. This page finds the strong US stocks that have one, flags the one setup that has had an edge, and tests any profit target and stop-loss before you use it." }),
      h("div", { class: "row small muted" }, h("span", { text: `Signals from the close of ${dateText(r.session)} · scanned ${new Date(r.as_of).toLocaleString()}` }),
        h("button", { type: "button", class: "btn small", text: "Run again", on: { click: rerun } }))),
    setupsSection(r, go),
    evidenceSection(r),
    testerSection(r, (plan) => record.reload(plan)),
    listSection(r, go),
    record.section,
    h("footer", { class: "foot" }, (r.notes || []).map((n) => h("div", { text: n })), (r.errors || []).map((e) => h("div", { text: `Note: ${e}` }))),
  ];
}
