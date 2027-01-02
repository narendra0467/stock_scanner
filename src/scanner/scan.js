import { config } from './config.js';
import { parseChart } from '../../longterm/data/yahoo.js';
import { GROUPS, validSymbol } from '../movers/universe.js';
import { marketDate } from '../movers/engine.js';
import { analyze, avg, change, shift } from './signals.js';
import { nextSession, weekComplete } from './calendar.js';
import { quotes, pool, derivatives, reportDate, largeCalendar } from './events.js';
import { openStore } from './store.js';

const peers = {
  'Consumer devices':'AAPL DELL HPQ LOGI SONY GRMN',
  'Cloud platforms':'MSFT ORCL AMZN GOOGL IBM CRM NOW',
  'Digital advertising':'GOOGL META PINS SNAP TTD ROKU',
  'Online retail':'AMZN SHOP EBAY MELI SE CPNG',
  'Electric vehicles':'TSLA RIVN LCID NIO XPEV LI GM F',
  'Streaming':'NFLX DIS ROKU SPOT CMCSA AMZN AAPL',
  'Large retailers':'COST WMT TGT BJ DG DLTR',
  'Payments':'V MA AXP PYPL FI GPN',
  'Managed care':'UNH CVS ELV CI HUM CNC',
  'Household products':'PG CL KMB CHD CLX',
  'Beverages':'KO PEP MNST KDP STZ CELH',
  'Athletic apparel':'NKE LULU DECK ONON UAA CROX',
  'Data software':'PLTR SNOW DDOG MDB ESTC CFLT',
  'Digital health':'HIMS TDOC DOCS AMWL LFMD',
};
const sets=[...Object.entries(GROUPS),...Object.entries(peers).map(([k,v])=>[k,v.split(' ')])];
export const defaults=[...config.symbols,...config.funds];
const today=()=>marketDate(Date.now());

async function prices(symbol,range) {
  const url=`https://query1.finance.yahoo.com/v8/finance/chart/${symbol.replace('.','-')}?range=${range}&interval=1d&events=splits`;
  const res=await fetch(url,{headers:{'User-Agent':'Mozilla/5.0 (StockScanner)'},signal:AbortSignal.timeout(14000)});
  if (!res.ok) throw Error('Yahoo prices unavailable ('+res.status+')');
  const payload=await res.json();
  const {meta,bars}=parseChart(payload);
  if (meta.currency!=='USD' || meta.symbol!==symbol.replace('.','-')) throw Error('No matching USD history');
  const regular=meta.currentTradingPeriod?.regular;
  const rows=new Map();
  for (const b of bars) {
    if (regular && Date.now()<regular.end*1000 && b.date===marketDate(regular.start*1000)) continue;
    if (b.low<=0 || b.high<b.low || b.close<=0 || b.open<=0) continue;
    const { date,open,high,low,close,volume }=b;
    rows.set(date,{date,open,high,low,close,volume});
  }
  if (!rows.size) throw Error('No completed sessions');
  return { bars:[...rows.values()],name:meta.longName||meta.shortName||symbol,
    splits:Object.values(payload.chart.result[0].events?.splits || {}).map(s=>({date:marketDate(s.date*1000),ratio:s.numerator/s.denominator})) };
}

export async function updatePrices(store,symbol,asOf) {
  const old=store.prices(symbol);
  const latest=old.at(-1);
  const full=()=>prices(symbol,config.historyYears+'y');
  let reset=!latest || latest.date<shift(today(),-20);
  let result=await (reset?full():prices(symbol,'1mo'));
  if (!reset) {
    const overlap=result.bars.find(b=>b.date===latest.date);
    if (!overlap || Math.abs(change(latest.close,overlap.close))>0.001 || result.splits.some(s=>s.date>latest.date)) {
      result=await full();
      reset=true;
    }
  }
  if (asOf && result.bars.at(-1).date!==asOf) throw Error('Close does not match SPY on '+asOf);
  if (!asOf && result.bars.at(-1).date<shift(today(),-4)) throw Error('SPY close is stale');
  const prior=store.get('splits:'+symbol)||[];
  if (reset) store.put('splits:'+symbol,result.splits);
  else if (result.splits.length) store.put('splits:'+symbol,[...prior.filter(p=>p.date<result.bars[0].date),...result.splits]);
  store.merge(symbol,reset?result.bars:result.bars.filter(b=>b.date>=latest.date),reset);
  const start=shift(result.bars.at(-1).date,-Math.round(config.historyYears*365.25));
  const history=store.prices(symbol).filter(b=>b.date>=start);
  return {history,name:result.name};
}

function comparable(prices,date) {
  const last=prices.at(-1);
  const base=prices.findLast(b=>b.date<=shift(date,-30));
  if (last?.date!==date || !base || base.date<shift(date,-35)) return null;
  return {date:base.date,pct:change(base.close,last.close)};
}

export function alertChanges(previous,stock,near) {
  if (!previous || previous.date>stock.date) return [];
  const changes=[];
  for (const frame of ['daily','weekly']) {
    const last=frame==='weekly'?previous.weekBars.at(previous.weekClosed?-1:-2)?.[0]:previous.date;
    for (const e of stock[frame].history.filter(e=>e.date>last)) changes.push([e.date,frame+' · '+e.from+' → '+e.stage]);
  }
  for (const e of stock.shortEvents.filter(e=>e.date>previous.date)) changes.push([e.date,'8 EMA crossed '+e.side+' 21 EMA']);
  if (stock.weekClosed) {
    const cutoff=previous.weekBars.at(previous.weekClosed?-1:-2)?.[0];
    for (const e of stock.longEvents.filter(e=>e.date>cutoff)) changes.push([e.date,'Crossed '+e.side+' 200-week EMA']);
  }
  if (stock.gap!=null && Math.abs(stock.gap)<=near && previous.gap!=null && Math.abs(previous.gap)>near) changes.push([stock.date,'Within '+near+'% of 200-week EMA']);
  for (const [type,title] of [['bull','Bullish'],['bear','Bearish']]) {
    for (const d of stock[type].filter(d=>d.date>previous.date)) changes.push([d.date,title+' RSI divergence confirmed']);
  }
  return changes;
}

export function createScanner(store=openStore()) {
  let job, progress={done:0,total:0}, calendar;
  const pending=new Map();
  const once=(id,fn)=>{
    if (!pending.has(id)) pending.set(id,fn().finally(()=>pending.delete(id)));
    return pending.get(id);
  };
  const stock=s=>store.get('stock:'+s);
  const symbols=()=>store.get('watch') || defaults;
  const log=(id,message)=>store.record(id,message);
  const note=(s,date,text)=>log(s+' '+date+' '+text,`${date} · ${s} · ${text}`);

  async function run(list,save) {
    const id=save && store.start();
    const errors=[],results=[],changes=[],returns={};
    const lookup=quotes(list);
    try {
      const existing=store.get('summary');
      const history=save ? [] : store.prices('SPY');
      const spy=existing && history.at(-1)?.date===existing.asOf ? {history,name:'SPDR S&P 500 ETF Trust'} : await updatePrices(store,'SPY');
      const asOf=spy.history.at(-1).date;
      const expected=spy.history.slice(-505);
      const map=await lookup;
      const quotesToCache={};
      if (save) progress={ done:0,total:list.length,step:'Checking closing prices' };
      await pool(list,5,async symbol=>{
        try {
          const {history,name}=symbol==='SPY'?spy:await updatePrices(store,symbol,asOf);
          const dates=new Set(history.map(b=>b.date));
          if (expected.some(b=>b.date>=history[0].date && !dates.has(b.date))) throw Error('Missing trading sessions in price history');
          const row=analyze(symbol,name,history,weekComplete(asOf));
          const q=map[symbol];
          if (q) quotesToCache[symbol]=q;
          row.marketCap=q?.marketCap??null;
          row.earnings=reportDate(q,today());
          row.fund=q?.quoteType==='ETF' || config.funds.includes(symbol);
          row.asOf=Date.now();
          returns[symbol]=comparable(history,asOf);
          const prior=stock(symbol);
          if (save) {
            const events=alertChanges(prior,row,store.get('near')||config.near);
            if (prior?.earnings && row.earnings && prior.earnings.date!==row.earnings.date) {
              events.push([asOf,'Earnings date moved to '+row.earnings.date]);
            }
            if (row.earnings && row.earnings.date<=shift(today(),7)) {
              const msg='Reports '+row.earnings.date+' · '+row.earnings.time;
              if (log(symbol+' earnings '+row.earnings.date,symbol+' · '+msg)) changes.push(symbol+' · '+msg);
            }
            for (const [date,text] of events) if (note(symbol,date,text)) changes.push(`${symbol} · ${text} · ${date}`);
          }
          results.push(row);
        } catch (e) { errors.push({symbol,reason:e.message}); }
        finally { if (save) progress.done++; }
      });
      const related=new Map();
      for (const row of results) {
        const group=sets.find(([,tickers])=>tickers.includes(row.symbol));
        if (group) related.set(row.symbol,{name:group[0],symbols:group[1].filter(s=>s!==row.symbol).slice(0,8)});
      }
      const extras=[...new Set([...related.values()].flatMap(g=>g.symbols))].filter(s=>!returns[s]);
      if (save) progress={done:0,total:extras.length,step:'Comparing peers'};
      await pool(extras,6,async s=>{
        try {
          const hit=store.get('peer:'+s);
          if (hit?.asOf===asOf) returns[s]=hit.move;
          else {
            const move=comparable((await prices(s,'3mo')).bars,asOf);
            if (move) store.put('peer:'+s,{asOf,move});
            returns[s]=move;
          }
        } catch { /* Exclude the missing peer and expose the sample size. */ }
        finally { if (save) progress.done++; }
      });
      for (const row of results) {
        const group=related.get(row.symbol);
        if (group) {
          const peers=group.symbols.filter(s=>returns[s]?.date && returns[s].date===returns[row.symbol]?.date);
          if (peers.length>=4) row.group={name:group.name,peers,move:avg(peers.map(s=>returns[s].pct)),own:returns[row.symbol].pct};
        }
        store.save(row);
        if (quotesToCache[row.symbol]) store.put('quote:'+row.symbol,quotesToCache[row.symbol]);
      }
      const summary={at:Date.now(),asOf,changes,errors,count:results.length};
      if (save) {
        store.put('summary',summary);
        store.put('snap:'+today(),true);
      }
      if (save) store.finish(id,`${asOf} · ${results.length}/${list.length} updated · ${changes.length} changes · ${errors.length} unavailable`);
      return summary;
    } catch (e) {
      if (save) store.finish(id,'Failed · '+e.message);
      throw e;
    }
  }

  function refresh() {
    if (!job) {
      calendar=null;
      progress={done:0,total:symbols().length,step:'Loading SPY and company quotes'};
      job=run(symbols(),true).then(async summary=>{
        try { await store.backup(today()); } catch (e) { console.warn('Backup failed',e.message); }
        return summary;
      }).catch(e=>{
        store.put('error',{at:Date.now(),message:e.message});
        throw e;
      }).finally(()=>{job=null;});
    }
    return job;
  }

  async function extra(symbol) {
    if (!validSymbol(symbol)) throw Error('Invalid ticker');
    return once('extra:'+symbol,async()=>{
      const cached=stock(symbol);
      if (cached && cached.date===store.get('summary')?.asOf && Date.now()-cached.asOf<86400000) return cached;
      const summary=await run([symbol],false);
      if (summary.errors.length) throw Error(summary.errors[0].reason);
      return stock(symbol);
    });
  }

  async function options(symbol) {
    const row=stock(symbol);
    if (!row || row.date!==store.get('summary')?.asOf) throw Error('Refresh the stock price first');
    return once('options:'+symbol,async()=>{
      const key='events:v2:'+symbol;
      const hit=store.get(key,15*60000);
      if (hit && hit.date===row.date && hit.today===today()) return hit;
      const q=await quotes([symbol]);
      const result=await derivatives(row,q[symbol],today(),store);
      const value={...result,date:row.date,today:today()};
      store.put(key,value);
      return value;
    });
  }
  return {
    store, symbols, stock, refresh, extra, options,
    get busy() { return !!job; },
    get progress() { return progress; },
    large() {
      if (!calendar || calendar.day!==today()) {
        calendar={day:today(),request:largeCalendar(symbols(),today()).catch(error=>{calendar=null;throw error;})};
      }
      return calendar.request;
    },
    view() {
      const summary=store.get('summary'), error=store.get('error');
      return {summary,error:error?.at>(summary?.at??0)?error.message:null,defaults,symbols:symbols(),
        rows:symbols().map(stock).filter(Boolean).map(row=>{
          row.daily.history=row.daily.history.slice(-10);
          row.weekly.history=row.weekly.history.slice(-10);
          delete row.stats.outcomes;
          return row;
        }),near:store.get('near')||config.near,
        insiderCache:Object.fromEntries(symbols().map(s=>[s,store.get('insiders:'+s,86400000)]).filter(([,value])=>value)),
        alerts:store.db.prepare('SELECT * FROM alerts ORDER BY at DESC LIMIT 60').all()};
    },
  };
}
