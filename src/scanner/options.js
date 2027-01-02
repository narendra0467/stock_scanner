import { config as cfg } from './config.js';
import { marketDate } from '../movers/engine.js';
import { nextSession, isMonthly, tradingDays } from './calendar.js';

export const iso = date => new Date(date).toISOString().slice(0,10);
export const days = (a,b) => Math.round((Date.parse(b)-Date.parse(a))/86400000);
const mid = o => o?.ask > 0 && o.bid >= 0 && o.ask >= o.bid && Number.isFinite(o.bid) ? (o.ask+o.bid)/2 : null;

function cdf(z) {
  const x = Math.abs(z), t = 1/(1+0.2316419*x);
  const tail = 0.3989422804014327*Math.exp(-x*x/2)*t*
    (0.31938153+t*(-0.356563782+t*(1.781477937+t*(-1.821255978+1.330274429*t))));
  return z>0 ? 1-tail : tail;
}

// European, no dividends. Solve IV from the actual option price, not the
// provider's IV field. N(d2) is risk-neutral expiry probability, not assignment odds.
export function implied(spot, strike, premium, dte, rate=cfg.puts.interest) {
  const t=dte/365, pv=strike*Math.exp(-rate*t);
  if (!(spot>0 && strike>0 && t>0 && premium>Math.max(0,pv-spot) && premium<pv)) return null;
  const model = sigma => {
    const v=sigma*Math.sqrt(t);
    const d1=(Math.log(spot/strike)+rate*t)/v+v/2, d2=d1-v;
    return { premium:pv*cdf(-d2)-spot*cdf(-d1), probability:cdf(d2), sigma };
  };
  let lo=0, hi=10;
  if (model(hi).premium<premium) return null;
  for (let i=0; i<55; i++) {
    const m=(lo+hi)/2;
    if (model(m).premium>premium) hi=m;
    else lo=m;
  }
  return model((lo+hi)/2);
}

export function eventExpiry(earnings, expiries) {
  if (!earnings?.date || !['Before open','After close'].includes(earnings.time)) return null;
  const first=earnings.time==='Before open' ? earnings.date : nextSession(earnings.date);
  return expiries.find(d=>d>=first && days(earnings.date,d)<=cfg.maxLag) ?? null;
}

export function expected(spot, chain) {
  if (!(spot>0 && chain?.calls?.length && chain?.puts?.length)) return null;
  const strikes = [...new Set([...chain.calls,...chain.puts].filter(o=>o.contractSize==='REGULAR').map(o=>o.strike))];
  const strike = strikes.sort((a,b)=>Math.abs(a-spot)-Math.abs(b-spot))[0];
  const [call,put] = [chain.calls,chain.puts].map(options => mid(options.find(o=>o.strike===strike && o.contractSize==='REGULAR')));
  if (call == null || put == null) return null;
  const amount=call+put;
  return { strike, call, put, amount, pct:100*amount/spot, low:spot-amount, high:spot+amount, expiry:iso(chain.expirationDate) };
}

export function monthlyExpiry(today, expiries) {
  return expiries.find(d=>isMonthly(d) && days(today,d)>=cfg.puts.minDays && days(today,d)<=cfg.puts.maxDays);
}

export function putScreen({ today, date, spot, closes, expiry, earnings, fund, chain, open }) {
  const rules=cfg.puts;
  if (!expiry || monthlyExpiry(today,[expiry])!==expiry) return { reason:'No listed monthly expiry 14–45 days away' };
  if (!fund && !earnings?.date) return { expiry, reason:'No verified upcoming earnings date' };
  if (!fund && expiry>=earnings.date) return { expiry, reason:'Skip · earnings before or on expiry' };
  if (!chain?.puts?.length || iso(chain.expirationDate)!==expiry) return { expiry, reason:'Option chain unavailable' };
  const dte=days(today,expiry), horizon=tradingDays(date,expiry);
  if (closes.length<480 || horizon<=0) return { expiry, reason:'Two years of prices required' };
  const ratios=closes.slice(horizon).map((v,i)=>v/closes[i]);
  const candidates=chain.puts.filter(o=>o.strike<spot && o.openInterest>=rules.minOI && o.contractSize==='REGULAR')
    .sort((a,b)=>b.strike-a.strike);
  let quoted=0;
  for (const option of candidates) {
    const strike=option.strike;
    const premium=open ? mid(option) : option.lastTradeDate && marketDate(+new Date(option.lastTradeDate))===date ? option.lastPrice : null;
    if (!(premium>0)) continue;
    quoted++;
    const tail=ratios.filter(r=>r<=strike/spot).length/ratios.length;
    if (tail>rules.maxTail) continue;
    const model=implied(spot,strike,premium,dte);
    if (!model || model.probability<rules.minProbability) continue;
    const cash=strike*100, income=premium*100;
    return {
      expiry, dte, horizon, strike, premium, income, cash, probability:model.probability, volatility:model.sigma,
      under:100*(1-strike/spot), tail, samples:ratios.length, annual:100*premium/strike*365/dte,
      breakEven:strike-premium, loss10:Math.max(0,cash*0.1-income), maxLoss:cash-income,
      openInterest:option.openInterest, basis:open?'Bid/ask midpoint':'Last trade', tradeTime:option.lastTradeDate,
      skip:income<rules.minPremium,
    };
  }
  return { expiry, reason:quoted?'Skip · no strike passed both tests':'No eligible quotes from the latest session' };
}
