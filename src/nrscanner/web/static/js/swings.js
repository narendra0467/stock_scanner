// Swings page: quick swings through 2x funds. Top to bottom: the plan in three steps, what to do at the next
// open, trades in progress, where the momentum is, and whether any of it makes money. The research (every
// tested plan, a tester for your own, the full lists) sits folded underneath. Every figure comes from the
// server; this file only lays it out.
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

// ------------------------------------------------------------------------------------------ the plan
const day = (v) => { const d = new Date(`${v}T12:00:00`); return v && !Number.isNaN(d.getTime()) ? d.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" }) : DASH; };
const usd = (v) => price(v, "USD");
const fold = (title, hint, ...body) => h("details", { class: "fold" }, h("summary", null, h("b", { text: title }), hint ? h("span", { class: "muted", text: hint }) : null), h("div", { class: "body stack" }, body));
const usable = (r) => r.fund && !r.fund.thin;

function planCard(r, rerun) {
  const plan = r.tested_plan || { stop: 0.2, days: 10 };
  const step = (n, title, words) => h("div", { class: "step" }, h("span", { class: "n", text: `Step ${n}` }), h("b", { text: title }), h("span", { text: words }));
  return h("section", { class: "card stack" },
    h("h1", { class: "page-h", text: "Quick swings with 2x funds" }),
    h("p", { class: "lead", text: "A 2x fund moves twice as much as its stock each day, up and down. The plan is to ride stocks that are already strong, for a few days at a time." }),
    h("div", { class: "steps three" },
      step(1, "Pick a strong stock", "One of the best gainers of the last six months that is still rising, and that has a 2x fund you can trade."),
      step(2, "Buy its 2x fund after a dip", "When the stock falls for two or three days, buy the fund at the next morning's open. Use a small amount: a tenth of your swing money at most."),
      step(3, "Sell on the bounce", `Sell the morning after the stock closes back above its 5-day average, usually within a week. Sell anyway after ${plan.days} trading days, or at once if the fund is ${pct(plan.stop, 0)} below what you paid.`)),
    h("div", { class: "row small muted" }, h("span", { text: `Decided on the close of ${dateText(r.session)} · checked ${new Date(r.as_of).toLocaleString()}` }),
      h("button", { type: "button", class: "btn small", text: "Check again", on: { click: rerun } })));
}

// ------------------------------------------------------------------------------------------ today
function ticket(row, r, go) {
  const f = row.fund, plan = r.tested_plan || { stop: 0.2, days: 10 };
  const stopAt = isNum(f.price) ? f.price * (1 - plan.stop) : null;
  return h("div", { class: "ticket" },
    h("div", { class: "row" }, h("b", { class: "ticket-h", text: `Buy ${f.symbol}` }), h("span", { class: "muted" }, "the 2x fund of ", symButton(row.symbol, go), ` ${text(row.name)}`),
      row.earnings_soon ? tag(`Reports results ${dateText(row.earnings_date)}`, "s-weak", true) : null),
    h("ol", { class: "todo" },
      h("li", null, h("b", { text: `Buy ${f.symbol} at the open on ${day(r.buy_on)}.` }), ` It last closed at ${usd(f.price)}. Put in no more than a tenth of your swing money.`),
      h("li", null, h("b", { text: `Set a stop-loss ${pct(plan.stop, 0)} below the price you paid.` }), isNum(stopAt) ? ` That is about ${usd(stopAt)} if you pay ${usd(f.price)}.` : ""),
      h("li", null, h("b", { text: `Sell the morning after ${row.symbol} closes above its 5-day average.` }), ` Today that average is ${usd(row.bounce_level)}; it moves a little each day and this page keeps track of it.`),
      h("li", null, h("b", { text: `Still holding on ${day(row.sell_by)}? Sell before that day's close.` }), ` That is the ${plan.days}th trading day, and the plan does not hold longer.`)),
    h("p", { class: "small muted", text: `Why this one: ${row.symbol} is up ${pct(row.gain_6m, 0)} in six months and fell ${pct(Math.abs(row.fall_3d || 0), 1)} in the last three days.`
      + (isNum(row.day_range) ? ` On a normal day ${f.symbol} moves about ${pct(row.day_range, 0)} between its high and low.` : "") }),
    row.earnings_soon ? h("div", { class: "notice s-weak" }, h("b", { text: "Careful: results are due while you would be holding." }), ` A results day can move ${f.symbol} far past the stop-loss overnight, and that was not part of the test. Skipping this one is the safe choice.`) : null,
    row.tested === false ? h("p", { class: "small muted", text: `${row.symbol} is not one of ${r.universe_text} the plan was tested on. The same rules are applied to it.` }) : null);
}

function todayCard(r, go) {
  const setups = r.setups || [], buys = setups.filter(usable), others = setups.filter((x) => !usable(x));
  const strong = (r.board || []).filter((x) => x.status === "strong").length;
  return h("section", { class: `card stack today ${buys.length ? "s-good" : ""}` }, h("h2", { text: `What to do at the open on ${day(r.buy_on)}` }),
    h("p", { class: "answer-line", text: r.headline }),
    buys.length ? buys.map((x) => ticket(x, r, go))
      : h("p", { text: strong ? `No strong stock with a 2x fund has dipped. Most days are like this, and doing nothing is part of the plan. ${strong} strong stock${strong === 1 ? " is" : "s are"} being watched below; a buy appears here after one of them falls for two or three days.`
        : "No stock with a 2x fund is strong enough right now, so there is nothing to wait for either. Check again after the next close." }),
    others.length ? h("p", { class: "small muted", text: `${others.length === 1 ? "One strong stock" : `${others.length} strong stocks`} dipped but ${others.length === 1 ? "has" : "have"} no 2x fund that trades enough to use: ${others.map((x) => x.symbol).join(", ")}.` }) : null);
}

// ------------------------------------------------------------------------------------------ trades in progress
function progressCard(r, go) {
  const body = h("div", { class: "stack" }, h("p", { class: "muted", text: "Loading the trades…" }));
  const plan = r.tested_plan || { stop: 0.2, days: 10 };
  const level = Object.fromEntries((r.board || []).map((x) => [x.symbol, x.bounce_level]));
  const line = (c) => {
    const sell = c.status === "open" && String(c.reason || "").startsWith("bounced");
    const what = c.status === "waiting" ? tag("Buys at the next open", "plain") : sell ? tag("Sell at the next open", "s-weak", true) : tag(`Hold · day ${c.days ?? 1} of ${plan.days}`, "s-good", true);
    const why = c.status === "waiting" ? "The buy signal came after the last close."
      : sell ? `${c.symbol} closed back above its 5-day average: that is the bounce.`
      : `Sell the morning after ${c.symbol} closes above ${isNum(level[c.symbol]) ? usd(level[c.symbol]) : "its 5-day average"}. Stop-loss at ${usd(c.entry_price * (1 - plan.stop))}.`;
    return h("div", { class: "setup" }, h("div", { class: "row" }, h("b", { class: "num", text: c.fund }), h("span", { class: "muted" }, "2x ", symButton(c.symbol, go)), what,
      c.status === "open" ? h("span", { class: "small" }, `Bought ${day(c.entry_date)} at ${usd(c.entry_price)} · so far `, signed(c.ret, 1)) : null),
      h("p", { class: "small", text: why }));
  };
  (async () => {
    let rec = null;
    try { const resp = await fetch("/api/swings/record"); rec = resp.ok ? await resp.json() : null; } catch { rec = null; }
    if (!rec) { body.replaceChildren(h("p", { class: "muted", text: "The trades could not be loaded." })); return; }
    const live = (rec.recent || []).filter((c) => c.status !== "closed");
    const done = (rec.recent || []).filter((c) => c.status === "closed").slice(0, 5);
    body.replaceChildren(...[
      live.length ? live.map(line) : h("p", { text: rec.calls ? "No trade is open right now." : "No trades yet. The first one appears here after the next buy signal." }),
      done.length ? h("div", { class: "stack" }, h("b", { class: "small", text: "Last finished trades" }),
        h("div", { class: "row small" }, done.map((c) => h("span", { class: "result" }, h("b", { class: "num", text: c.fund }), " ", signed(c.ret, 1), h("span", { class: "muted", text: ` in ${c.days ?? "?"} day${c.days === 1 ? "" : "s"}` }))))) : null,
      rec.closed ? h("p", { class: "small muted", text: rec.headline }) : null].flat().filter(Boolean));
  })();
  return h("section", { class: "card stack" }, h("h2", { text: "Trades in progress" }),
    h("p", { class: "small", text: "Practice trades: every buy signal is written down on the day and followed with the fund's real prices, so you can watch the plan work or fail before any money is involved. Nothing is bought for you." }),
    body);
}

// ------------------------------------------------------------------------------------------ where the momentum is
const TODO = { buy: ["Buy at the next open", "s-good"], strong: ["Strong: wait for a dip", "s-mixed"] };

function boardCard(r, go) {
  const board = r.board || [];
  const play = board.filter((x) => x.status === "buy" || x.status === "strong");
  const rising = board.filter((x) => x.status === "uptrend"), weak = board.filter((x) => x.status === "weak");
  const names = (list) => h("div", { class: "row namelist" }, list.map((x) => h("span", { class: "pair" }, symButton(x.symbol, go), h("span", { class: "muted num", text: ` → ${x.fund.symbol}` }))));
  const thinCount = Math.max(0, (r.funds_listed || 0) - board.length);
  return h("section", { class: "card stack" }, h("h2", { text: "Where the momentum is" }),
    h("p", { class: "lead", text: board.length ? `${play.length} of the ${board.length} stocks with a tradable 2x fund ${play.length === 1 ? "is" : "are"} strong today.` : "No 2x funds could be listed today." }),
    board.length && play.length * 10 < board.length ? h("p", { class: "small", text: "Momentum is thin right now: most of these stocks have fallen below their recent averages, so there is little to swing. That changes; this list is rebuilt after every close." }) : null,
    play.length ? table(["Stock", "2x fund", "Six-month gain", "Last three days", "What to do"], [2, 3], play.map((x) => h("tr", null,
      h("td", null, symButton(x.symbol, go), h("span", { class: "why", text: [x.name !== x.symbol ? x.name : null, x.sector].filter(Boolean).join(" · ") })),
      h("td", null, h("b", { class: "num", text: x.fund.symbol }), h("span", { class: "why", text: `last close ${usd(x.fund.price)}` })),
      h("td", { class: "n", text: pct(x.gain_6m, 0, true) }), h("td", { class: "n" }, signed(x.fall_3d, 1)),
      h("td", null, tag(TODO[x.status][0], TODO[x.status][1], true))))) : null,
    rising.length ? fold(`${rising.length} rising, but not among the strongest`, "not part of the plan", names(rising)) : null,
    weak.length ? fold(`${weak.length} not in an uptrend`, "leave these alone for now", names(weak)) : null,
    h("p", { class: "small muted", text: `"Strong" means among the top fifth of ${r.universe_text} by six-month gain and still above its rising 50-day average. Only 2x funds that trade more than $2 million a day are listed`
      + (thinCount ? `; ${thinCount} more stocks have a 2x fund that trades too little to get in and out of cheaply.` : ".") }));
}

// ------------------------------------------------------------------------------------------ does it make money
function proofCard(r) {
  const tested = (r.evidence || []).find((e) => e.id === "dip_tested");
  const s = tested && tested.stats, acct = tested && tested.account;
  const ranges = (r.rows || []).map((x) => x.day_range).filter(isNum).sort((a, b) => a - b);
  const typical = ranges.length ? ranges[Math.floor(ranges.length / 2)] : null;
  const behind = acct && isNum(acct.high) && isNum(acct.index_per_year) && acct.high < acct.index_per_year;
  return h("section", { class: "card stack" }, h("h2", { text: "Does this make money?" }),
    s && s.trades ? h("ul", { class: "points" },
      h("li", null, h("b", { text: `${pct(s.win_rate, 0)} of past trades made money.` }), ` That is ${count(s.trades)} trades of this plan since ${String(r.history_from).slice(0, 4)}, counted as 2x positions after costs.`),
      h("li", null, h("b", { text: `A typical winner made ${pct(s.avg_win, 1, true)}; a typical loser lost ${pct(Math.abs(s.avg_loss || 0), 1)}.` }), ` Averaged over every trade that is ${pct(s.avg, 1, true)} a trade. The worst single trade lost ${pct(Math.abs(s.worst || 0), 0)}.`),
      acct && acct.text ? h("li", null, h("b", { text: behind ? "It has not beaten simply holding the S&P 500." : "Compared with simply holding the S&P 500:" }), ` ${acct.text}`) : null,
      h("li", null, h("b", { text: "Chasing new highs and tight stop-losses lost money in the same test." }), isNum(typical) ? ` A 2x fund normally moves about ${pct(typical, 0)} between its high and low in a single day, so a 3–5% stop is hit by ordinary movement.` : ""))
      : h("p", { class: "muted", text: "The test results are not available right now." }),
    h("div", { class: "notice s-mixed" }, h("b", { text: "What that means" }), "Treat quick swings as a small side bet, with money you could stand to see halved. It is not a way to beat the market."));
}

// ------------------------------------------------------------------------------------------ a dip, in full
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
      isNum(r.day_range) ? h("span", { text: `A normal day ${f ? `for ${f.symbol}` : "at 2x"}: about ${pct(r.day_range, 1)} between high and low` }) : null));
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
  return h("div", { class: "stack" },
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
  return h("div", { class: "stack" },
    h("p", { class: "small", text: "Pick the profit target and stop-loss you would use on a 2x position. The page shows how that exact plan did on every past dip, beside the tested plan, and then grades the practice trades with it too." }),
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
  return h("div", { class: "stack" },
    h("p", { class: "small", text: `${r.text} Strongest first. "Thin" marks a fund traded so little that buying and selling it costs more than the test assumed.` }),
    h("div", { class: "row presets" }, toggle), host);
}

// ------------------------------------------------------------------------------------------ every practice trade
const WHY = { bounce: "bounced", stop: "safety stop", target: "target", "day limit": "day limit" };

function recordSection(go) {
  const body = h("div", { class: "stack" }, h("p", { class: "muted", text: "Grading the practice trades…" }));
  let run = 0;
  async function load(plan) {
    const mine = ++run;
    const q = plan ? planQuery(plan) : new URLSearchParams();
    if (plan) q.set("mine", "true");
    let rec = null;
    try { const resp = await fetch(`/api/swings/record?${q}`); rec = resp.ok ? await resp.json() : null; } catch { rec = null; }
    if (mine !== run) return;
    if (!rec) { body.replaceChildren(h("div", { class: "notice s-weak", text: "The practice trades could not be loaded." })); return; }
    const calls = rec.recent || [], yours = !!rec.yours_label;
    const status = (c) => (c.status === "closed" ? tag(c.win ? "Made money" : "Lost", c.win ? "s-strong" : "s-weak", true)
      : c.status === "open" ? h("span", { class: "muted", text: c.reason ? c.reason : `open, day ${c.days ?? 1}` }) : h("span", { class: "muted", text: "buys at the next open" }));
    body.replaceChildren(...[
      h("div", { class: "notice s-none" }, h("b", { text: text(rec.headline) })),
      yours && rec.yours_closed ? h("div", { class: "notice s-none" }, h("b", { text: `Your plan on the same trades (${rec.yours_label})` }),
        `${rec.yours_wins} of ${rec.yours_closed} finished trades made money; ${pct(rec.yours_avg, 1, true)} a trade on average.`) : null,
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
  const section = h("div", { class: "stack" },
    h("p", { class: "small", text: "Every buy signal is written down on the day, bought on paper at the next open and closed by the plan, using the fund's real prices. This is the record to judge the method by before using money: wait for at least 30 finished trades." }),
    body);
  return { section, reload: load };
}

/** The whole swings page for a finished scan. */
export function swingsView(r, { go, rerun }) {
  const record = recordSection(go);
  const withoutFund = (r.setups || []).filter((x) => !usable(x));
  return [
    planCard(r, rerun),
    todayCard(r, go),
    progressCard(r, go),
    boardCard(r, go),
    proofCard(r),
    h("section", { class: "card stack" }, h("h2", { text: "More detail" }),
      h("p", { class: "small muted", text: "Everything behind the answers above. None of it is needed to follow the plan." }),
      fold("The full test, plan by plan", "six plans on every past trade", evidenceSection(r)),
      fold("Test your own profit target and stop-loss", "any exit plan, on the same past trades", testerSection(r, (plan) => record.reload(plan))),
      fold("Every practice trade", "bought, sold and the result", record.section),
      fold(`All ${(r.rows || []).length} strong stocks, with or without a 2x fund`, `${r.with_fund} have a 2x fund`, listSection(r, go)),
      withoutFund.length ? fold(`Dips today without a usable 2x fund (${withoutFund.length})`, "the same plan with the share itself moves half as much", withoutFund.map((x) => setupBlock(x, go))) : null,
      fold("How this was tested", "costs, assumptions and what was left out", h("ul", { class: "points small" }, (r.notes || []).map((n) => h("li", { text: n }))))),
    (r.errors || []).length ? h("footer", { class: "foot" }, r.errors.map((e) => h("div", { text: `Note: ${e}` }))) : null,
  ].filter(Boolean);
}
