import YahooFinance from 'yahoo-finance2';
import { config } from './config.js';
import { easternHour, nextSession } from './calendar.js';
import { days, eventExpiry, expected, iso, monthlyExpiry, putScreen } from './options.js';
import { marketDate } from '../movers/engine.js';
import { change } from './signals.js';
import { constituents, INDEX_URL } from '../movers/universe.js';
import { earningsFilings } from './filings.js';

const horizon = {
  AAPL:'apple', MSFT:'microsoft', NVDA:'nvidia', GOOGL:'alphabet', AMZN:'amazon', META:'meta',
  TSLA:'tesla', NFLX:'netflix', PLTR:'palantir', AMD:'amd', JPM:'jpmorgan', COST:'costco',
  HD:'home-depot', INTC:'intel', DIS:'disney', SMCI:'super-micro-computer-inc', TSM:'taiwan-semiconductor',
  SOFI:'sofi', MU:'micron', BAC:'bank-of-america', COIN:'coinbase', UBER:'uber', NVO:'novo_nordisk',
};
const yf = new YahooFinance({ suppressNotices:['yahooSurvey'], queue:{ concurrency:5 } });
const opts = { validateResult:false };
const symbolKey = s => s.replace('.','-');

export async function pool(items, count, task) {
  const queue = items.values();
  await Promise.all(Array.from({length:Math.min(items.length,count)},async () => {
    for (const item of queue) await task(item);
  }));
}

export async function quotes(symbols) {
  const map = {};
  const chunks=[];
  for (let i=0; i<symbols.length; i+=60) chunks.push(symbols.slice(i,i+60));
  await pool(chunks,2,async chunk=>{
    try {
      const rows=await yf.quote(chunk.map(symbolKey),{},opts);
      for (const s of chunk) {
        const quote=rows.find(q=>q.symbol===symbolKey(s));
        if (quote) map[s]=quote;
      }
    } catch { /* Only verified quotes can be used for options. */ }
  });
  return map;
}

export function reportDate(q,today) {
  if (!q?.earningsTimestampStart) return null;
  const stamp=+new Date(q.earningsTimestampStart);
  const date=marketDate(stamp);
  if (date<today) return null;
  const hour=easternHour(stamp);
  const end=q.earningsTimestampEnd && marketDate(+new Date(q.earningsTimestampEnd));
  const range=end && end!==date;
  const beforeOpen=hour>=4 && (hour<9 || (hour===9 && new Date(stamp).getUTCMinutes()<30));
  const time=range ? 'Time unknown' : hour>=16 ? 'After close' : beforeOpen ? 'Before open' : 'Time unknown';
  return { date, time, end:range?end:null, status:q.isEarningsDateEstimate===false && !range ? 'Confirmed by Yahoo' : 'Estimated' };
}

export function parseCalendar(html) {
  const text=html.replace(/<script[\s\S]*?<\/script>/gi,' ').replace(/<[^>]*>/g,' ').replace(/&nbsp;/g,' ').replace(/\s+/g,' ');
  const entries=part=>[...part.matchAll(/(\d\d)\/(\d\d)\/(\d{4}) Q\d \d{4} (After Market|Before Market|Before Open|After Close) \w{3}(?: (UNCONFIRMED|CONFIRMED|INFERRED))?/gi)]
    .map(m=>({date:`${m[3]}-${m[1]}-${m[2]}`,time:/After/i.test(m[4])?'After close':'Before open',status:m[5]}));
  const [future,prior='']=text.split('Historical Earnings Dates (1 Year)');
  return { next:entries(future)[0], history:entries(prior).slice(0,4) };
}

export function reactions(announcements,bars) {
  const prices=new Map(bars.map(row=>[row[0],row[4]]));
  return announcements.map(({date,time,source,url})=>{
    const after=time==='After close';
    const start=after?date:nextSession(date,-1), end=after?nextSession(date):date;
    return { date,time,source,url,start,end,pct:change(prices.get(start),prices.get(end)) };
  });
}

async function calendar(symbol,q,today,bars,store) {
  let next=reportDate(q,today), previous=[];
  const slug=horizon[symbol];
  let url;
  if (slug) {
    url=`https://www.wallstreethorizon.com/${slug}-earnings-calendar`;
    try {
      const res=await fetch(url,{signal:AbortSignal.timeout(5500)});
      if (!res.ok) throw Error('Calendar unavailable');
      const data=parseCalendar(await res.text());
      previous=reactions(data.history,bars);
      const entry=data.next;
      if (entry?.date>=today) {
        if (next && (next.date!==entry.date || (next.time!=='Time unknown' && next.time!==entry.time))) {
          next={...next, conflict:entry.date+' '+entry.time, status:'Calendars disagree'};
        } else {
          next={date:entry.date,time:entry.time,status:entry.status==='CONFIRMED'?'Confirmed':'Estimated',verified:!!next};
        }
      }
    } catch { /* Leave the second source unverified. */ }
  }
  if (!previous.length && q?.earningsTimestamp && marketDate(+q.earningsTimestamp)<today) {
    const dt=q.earningsTimestamp;
    const hour=easternHour(+dt);
    if (hour>=16 || (hour>=4 && hour<9)) previous=reactions([{date:marketDate(+dt),time:hour>=16?'After close':'Before open'}],bars);
  }
  if (store && previous.length<4) {
    try {
      const filings=await earningsFilings(store,symbol);
      const known=new Set(previous.map(p=>p.date));
      previous.push(...reactions(filings.filter(f=>!known.has(f.date)),bars).filter(p=>p.pct!=null));
      previous.sort((a,b)=>b.date.localeCompare(a.date));
      previous=previous.slice(0,4);
    } catch { /* Missing SEC coverage is shown in the count. */ }
  }
  return { next, previous, url };
}

export async function derivatives(stock,q,today,store) {
  const {symbol,date,series}=stock;
  const fund=config.funds.includes(symbol) || q?.quoteType==='ETF';
  const earnings=fund ? { previous:[] } : await calendar(symbol,q,today,series,store);
  const result={earnings,fund,checked:Date.now(),spot:stock.price};
  const no=reason=>({...result,put:{reason},moveReason:reason});
  const open=q?.marketState==='REGULAR';
  if (!q || marketDate(+q.regularMarketTime)!==(open?today:date) || !q.regularMarketPrice ||
      (open && nextSession(date)!==today)) return no('Current underlying quote unavailable');
  if (earnings.next?.conflict) return no('Conflicting earnings dates or release times');
  if (!fund && !earnings.next) return no('Upcoming earnings date unavailable');
  try {
    const ticker=symbolKey(symbol);
    const base=await yf.options(ticker,{},opts);
    const dates=base.expirationDates.map(iso).sort();
    const expiry=monthlyExpiry(today,dates);
    const event=eventExpiry(earnings.next,dates);
    const spot=q.regularMarketPrice;
    result.spot=spot;
    result.quoted=+q.regularMarketTime;
    result.open=open;
    const needPut=fund || expiry<earnings.next.date;
    const chains=new Map(base.options.map(c=>[iso(c.expirationDate),c]));
    for (const day of new Set([needPut && expiry,event].filter(Boolean))) {
      if (chains.has(day)) continue;
      try {
        const response=await yf.options(ticker,{date:new Date(day)},opts);
        const chain=response.options.find(c=>iso(c.expirationDate)===day);
        if (chain) chains.set(day,chain);
      } catch { /* A missing expiry must not invalidate a different chain. */ }
    }
    result.move=expected(spot,chains.get(event));
    if (!result.move) result.moveReason=event ? 'No complete at-the-money bid and ask' : 'No matching expiry or report time yet';
    result.put=putScreen({today,date,spot,closes:series.map(b=>b[4]),expiry,
      earnings:earnings.next,fund,chain:chains.get(expiry),open});
    return result;
  } catch { return no('Option quotes unavailable'); }
}

// The broader calendar uses S&P 500 constituents outside the personal list.
export async function largeCalendar(exclude,today) {
  const res=await fetch(INDEX_URL,{signal:AbortSignal.timeout(10000)});
  const index=constituents(await res.text());
  const symbols=Object.keys(index).filter(s=>!exclude.includes(s));
  const map=await quotes(symbols);
  const selected=Object.keys(map).filter(s=>map[s].marketCap>=config.largeCap && days(today,reportDate(map[s],today)?.date)<=config.earningsDays);
  if (!Object.keys(map).length) throw Error('Large-cap prices unavailable');
  return { selected,checked:Object.keys(map).length,total:symbols.length };
}
