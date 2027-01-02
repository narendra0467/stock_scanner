import { config as cfg } from './config.js';
import { rsi, atr } from '../../longterm/engine/indicators.js';

export const avg = xs => xs.reduce((total, x) => total + x, 0) / xs.length;
export const change = (from, to) => from > 0 && Number.isFinite(to) ? (to / from - 1) * 100 : null;
export const shift = (day, n) => new Date(Date.parse(day) + n * 86400000).toISOString().slice(0,10);
const closes = bars => bars.map(b => b.close);
const round = value => Number.isFinite(value) ? +value.toFixed(5) : null;

export function ema(values, period) {
  const result = Array(values.length).fill(null);
  if (values.length < period) return result;
  const k = 2 / (period + 1);
  result[period-1] = avg(values.slice(0, period));
  for (let i = period; i < values.length; i++) result[i] = result[i-1] + k * (values[i] - result[i-1]);
  return result;
}

export function weekly(bars) {
  const weeks = [];
  let key;
  for (const b of bars) {
    const monday = shift(b.date, -(new Date(b.date).getUTCDay() + 6) % 7);
    if (key !== monday) {
      weeks.push({ ...b });
      key = monday;
    } else {
      const w = weeks.at(-1);
      w.high = Math.max(w.high,b.high);
      w.low = Math.min(w.low,b.low);
      w.volume += b.volume;
      w.close = b.close;
      w.date = b.date;
    }
  }
  return weeks;
}

export function crosses(bars, fast, slow) {
  const events = [];
  let side;
  bars.forEach((b,i) => {
    if (fast[i] == null || slow[i] == null || fast[i] === slow[i]) return;
    const next = fast[i] > slow[i] ? 'above' : 'below';
    if (side && side !== next) events.push({ i, date:b.date, price:b.close, side:next });
    side = next;
  });
  return events;
}

// The breakout threshold freezes on Watch. A fresh high cannot move it away
// from the next close. Confirmations leave the active list after follow-through.
export function stages(bars, rules = cfg.breakout) {
  const history = [];
  let stage = 'Outside', level = null, triggered, entered = null;
  const enter = (i, next, reason) => {
    history.push({ date:bars[i].date, from:stage, stage:next, level, price:bars[i].close, reason, i });
    stage = next;
    entered = bars[i].date;
  };
  for (let i = rules.lookback - 1; i < bars.length; i++) {
    const close = bars[i].close;
    if (stage === 'Outside') {
      level = Math.max(...closes(bars.slice(i - rules.lookback + 1, i+1)));
      if (close >= level * (1 - rules.watch / 100)) enter(i, 'Watch', 'Near the closing high');
    } else if (stage === 'Watch') {
      if (close > level) {
        triggered = i;
        enter(i, 'Triggered', 'Closed above the watch level');
      } else if (close < level * (1 - rules.invalidate / 100)) enter(i, 'Outside', 'Watch level lost');
    } else if (i - triggered <= rules.follow && close < level) {
      enter(i, 'Outside', 'Breakout failed');
    } else if (stage === 'Triggered' && i === triggered + 1) {
      enter(i, close > level ? 'Confirmed' : 'Outside', close > level ? 'Second close above' : 'Did not hold above');
    } else if (i - triggered > rules.follow) enter(i, 'Outside', 'Follow-through complete');
  }
  return { stage, level, entered, distance:change(level, bars.at(-1)?.close), history };
}

function pivots(values, radius, high) {
  const points = [];
  for (let i = radius; i < values.length-radius; i++) {
    const x = values[i];
    if (x == null) continue;
    const neighbors = values.slice(i-radius,i+radius+1);
    if (neighbors.every((v,j) => v != null && (j === radius || (high ? v < x : v > x)))) points.push(i);
  }
  return points;
}

export function levels(bars) {
  const turns = [];
  const last = bars.at(-1);
  if (!last) return { support:[], resistance:[] };
  for (const side of ['high','low']) {
    for (const i of pivots(bars.map(b => b[side]), cfg.pivotRadius, side === 'high')) {
      if (bars[i].date >= shift(last.date,-365)) turns.push({ price:bars[i][side], date:bars[i].date });
    }
  }
  const groups = [];
  for (const turn of turns.sort((a,b) => a.price-b.price)) {
    const lastGroup = groups.at(-1);
    if (!lastGroup || turn.price > lastGroup[0].price * (1+cfg.levelBand/100)) groups.push([turn]);
    else if (!lastGroup.some(t => t.date === turn.date)) lastGroup.push(turn);
  }
  const zones = groups.filter(g => g.length >= cfg.levelTouches).map(g => ({
    price:avg(g.map(t => t.price)), touches:g.length, dates:g.map(t => t.date).sort(),
  }));
  return {
    support:zones.filter(z => z.price < last.close).reverse().slice(0,2),
    resistance:zones.filter(z => z.price > last.close).slice(0,2),
  };
}

function clean(values, i, j, from, to) {
  for (let t=i+1; t<j; t++) {
    if (values[t] > from + (to-from)*(t-i)/(j-i)) return false;
  }
  return true;
}

export function divergences(bars, strength, bearish, rules=cfg.rsi) {
  const { radius, minGap, maxGap, active, horizon } = rules;
  const prices = bars.map(b => bearish ? b.high : b.low);
  const points = pivots(bearish ? prices : strength, radius, bearish);
  const peak = i => {
    const values = strength.slice(i-radius,i+radius+1);
    if (values.some(v => v == null)) return -1;
    return i-radius+values.indexOf(Math.max(...values));
  };
  const events = [];
  for (let p=1; p<points.length; p++) {
    const i = points[p-1], j = points[p];
    if (j-i < minGap || j-i > maxGap) continue;
    const a = bearish ? peak(i) : i, b = bearish ? peak(j) : j;
    if (a < 0 || b <= a) continue;
    if (bearish) {
      if (prices[j] <= prices[i] || strength[a] <= rules.high || strength[b] >= strength[a]) continue;
      if (prices.slice(i+1,j).some(x => x > prices[i]) ||
          !clean(closes(bars),i,j,prices[i],prices[j]) || !clean(strength,a,b,strength[a],strength[b])) continue;
    } else if (prices[j] >= prices[i] || strength[a] >= rules.low || strength[b] <= strength[a]) continue;

    const confirmed = j+radius, start = bars[confirmed].close;
    let broken, bottom = confirmed;
    for (let k=j+1; k<bars.length; k++) {
      if (bearish ? bars[k].close > prices[j] : bars[k].close < prices[j]) { broken = k; break; }
      if (k > confirmed && k <= confirmed+horizon && bars[k].close < bars[bottom].close) bottom = k;
    }
    const failed = broken != null && (!bearish || (broken <= confirmed+horizon && bottom === confirmed));
    const state = failed ? 'Failed' : broken == null && bars.length-confirmed <= active ? 'Active' : 'Earlier';
    const pair = (x,y) => ({ date:bars[x].date, price:prices[x], rsiDate:bars[y].date, rsi:round(strength[y]) });
    events.push({
      first:pair(i,a), second:pair(j,b), date:bars[confirmed].date, state, price:start,
      since:change(start,bars.at(-1).close), invalidated:bars[broken]?.date,
      ...(bearish && { drop:change(start,bars[bottom].close), lowDate:bars[bottom].date,
        low:bars[bottom].close, complete:bars.length-1-confirmed >= horizon }),
    });
  }
  return events;
}

export function dropComparison(bars, signals) {
  const { horizon, drop } = cfg.rsi;
  const mature = signals.filter(s => s.complete);
  const samples = Math.max(0, bars.length-horizon);
  let hits=0;
  for (let i=0; i<samples; i++) {
    if (bars.slice(i+1,i+1+horizon).some(b => b.close <= bars[i].close*(1-drop/100))) hits++;
  }
  return { hits:mature.filter(s=>s.drop <= -drop+1e-8).length, total:mature.length, baseline:hits, samples };
}

export function replay(bars, events) {
  const outcomes = events.filter(e => e.stage === 'Confirmed' && bars[e.i + cfg.outcomeSessions])
    .map(e => ({ date:e.date, return:change(e.price,bars[e.i+cfg.outcomeSessions].close) }));
  const stats = rows => ({
    count:rows.length, wins:rows.filter(x=>x.return>0).length,
    average:rows.length ? avg(rows.map(x=>x.return)) : null,
  });
  const half = Math.floor(bars.length/2);
  return { ...stats(outcomes), testing:outcomes.length<cfg.sampleFloor, outcomes,
    older:stats(outcomes.filter(x => x.date < bars[half].date)),
    newer:stats(outcomes.filter(x => x.date >= bars[half].date)) };
}

export function analyze(symbol, name, history, weekClosed=true) {
  const last = history.at(-1);
  if (!last) throw new Error('Missing prices');
  const bars = history.filter(b => b.date >= shift(last.date,-365*cfg.dailyYears));
  const weeks = weekly(history);
  const daily = stages(history), weeklyStage = stages(weekClosed ? weeks : weeks.slice(0,-1));
  const prices = closes(bars), longPrices = closes(weeks);
  const fast = ema(prices,cfg.fast), slow = ema(prices,cfg.slow), strength = rsi(prices,cfg.rsi.period);
  const long = ema(longPrices,cfg.long), longEvents = crosses(weeks,longPrices,long);
  const lastTouch = weeks.findLast((w,i) => long[i]!=null && w.low <= long[i] && w.high >= long[i]);
  const gap = change(long.at(-1),last.close);
  const previousGap = change(long.at(-5),longPrices.at(-5));
  const bull = divergences(bars,strength,false), bear = divergences(bars,strength,true);
  const stats = replay(history,daily.history);
  const shortEvents = crosses(bars,fast,slow);
  const draw = (b,i) => [b.date,b.open,b.high,b.low,b.close,round(long[i])];
  const weekBars = weeks.map(draw);
  // Daily overlays see a weekly close only once that session has occurred.
  let w=-1;
  const series = bars.map((b,i) => {
    while (weeks[w+1]?.date <= b.date) w++;
    return [b.date,b.open,b.high,b.low,b.close,round(fast[i]),round(slow[i]),round(strength[i]),round(long[w])];
  });
  const volumes = bars.slice(-20).map(b=>b.volume);
  const volatility = atr(bars,14).at(-1);
  return {
    symbol, name, date:last.date, price:last.close, dailyChange:change(prices.at(-2),last.close),
    volume:avg(volumes), relativeVolume:avg(volumes)>0 ? last.volume/avg(volumes) : null,
    atr:volatility, drawdown:change(Math.max(...prices.slice(-252)),last.close),
    series, weekBars, weekClosed, shortEvents, longEvents, gap, previousGap, touch:lastTouch?.date,
    trend:slow.at(-1) == null ? null : Math.sign(fast.at(-1)-slow.at(-1)),
    levels:levels(bars), bull, bear, compare:dropComparison(bars,bear),
    daily, weekly:weeklyStage, stats,
  };
}
