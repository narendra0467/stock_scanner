import { gzip } from 'node:zlib';
import { promisify } from 'node:util';
import { validSymbol } from '../movers/universe.js';
import { marketDate } from '../movers/engine.js';
import { config } from './config.js';
import { createScanner } from './scan.js';
import { deliver, ready, enable } from './alerts.js';
import { session, easternHour } from './calendar.js';
import { investors, insiders, hasContact, managers, researchHistory } from './filings.js';

const zip=promisify(gzip);
const pending=new Map();
let scanner;
export function privateRequest(req) {
  return !process.env.RENDER && !req.headers.forwarded && !req.headers['x-forwarded-for']
    && ['127.0.0.1','::1','::ffff:127.0.0.1'].includes(req.socket.remoteAddress)
    && /^(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$/.test(req.headers.host);
}
async function sameJob(key,task) {
  if (!pending.has(key)) pending.set(key,task().finally(()=>pending.delete(key)));
  return pending.get(key);
}
async function refreshAll(s,day) {
  const summary=await s.refresh();
  if (day!==summary.asOf || summary.count===0) throw Error('Today’s closing data is unavailable');
  const groups=await investors(s.store);
  if (hasContact && !groups.slice(1).every(g=>g.error)) {
    for (const symbol of s.symbols().filter(x=>!config.funds.includes(x))) {
      try { await insiders(s.store,symbol); } catch (e) { console.warn(symbol,e.message); }
    }
  }
  try { await deliver(s,day); }
  catch (error) {
    s.store.record('delivery:'+day,day+' · Personal email failed. Check sender settings.');
    throw error;
  }
  return summary;
}
export function schedule() {
  if (process.env.SCANNER_DISABLE_SCHEDULE==='1') return;
  let attempted;
  function check() {
    const now=Date.now(), day=marketDate(now), hour=easternHour(now);
    if (!session(day) || attempted===day || hour<config.scanHourET ||
      (hour===config.scanHourET && new Date(now).getUTCMinutes()<config.scanMinuteET)) return;
    scanner??=createScanner();
    attempted=day;
    if (scanner.store.get('scheduled')===day) return;
    sameJob('scheduled',()=>refreshAll(scanner,day)).then(()=>scanner.store.put('scheduled',day))
      .catch(error=>{console.warn('Scheduled scan:',error.message); setTimeout(()=>{attempted=null;},30*60000).unref();});
  }
  setInterval(check,60000).unref();
  check();
}

export async function scannerApi(req,res,url) {
  scanner??=createScanner();
  const s=scanner;
  const local=privateRequest(req);
  async function send(data,status=200) {
    const body=JSON.stringify(data);
    const compress=body.length>20000 && /\bgzip\b/.test(req.headers['accept-encoding']||'');
    const payload=compress ? await zip(body) : body;
    res.writeHead(status,{'Content-Type':'application/json','Cache-Control':'no-store',
      ...(compress?{'Content-Encoding':'gzip'}:{})});
    res.end(payload);
  }
  const path=url.pathname.slice('/api/scanner'.length);
  const symbol=url.searchParams.get('symbol')||'';
  try {
    if (req.method==='POST') {
      if (!local || req.headers.origin!=='http://'+req.headers.host || req.headers['x-scanner']!=='local') {
        return send({error:'This control is available only on localhost.'},403);
      }
      if (path==='/run') {
        s.refresh().catch(()=>{});
        return send({running:true},202);
      }
      if (path==='/email') {
        const on=url.searchParams.get('enabled');
        if (!['yes','no'].includes(on)) return send({error:'Select a delivery preference.'},400);
        enable(s.store,on==='yes');
        return send({enabled:on==='yes'});
      }
      if (path==='/history') {
        const cik=url.searchParams.get('cik');
        if (!managers.some(m=>m[1]===cik)) return send({error:'Unknown fund'},400);
        return send(await sameJob('history:'+cik,()=>researchHistory(s.store,cik)));
      }
      if (path==='/watch') {
        let text='';
        for await (const part of req) {
          text+=part;
          if (text.length>2000) return send({error:'List too large'},413);
        }
        const {symbols,near}=JSON.parse(text);
        if (!Array.isArray(symbols)||!symbols.length||symbols.length>60||!symbols.every(v=>typeof v==='string'&&validSymbol(v))||
            ![3,5,10].includes(near)) return send({error:'Check tickers and proximity setting.'},400);
        if (s.busy) return send({error:'Wait for this scan to finish.'},409);
        s.store.put('watch',[...new Set(symbols)]);
        s.store.put('near',near);
        s.refresh().catch(()=>{});
        return send({running:true},202);
      }
      return send({error:'Unknown action'},404);
    }
    if (req.method!=='GET') return send({error:'GET only'},405);
    if (path==='') {
      const summary=s.store.get('summary'), lastError=s.store.get('error',300000);
      if ((!summary || Date.now()-summary.at>6*3600000) && !s.busy && !lastError) s.refresh().catch(()=>{});
      if (s.busy && !summary) return send(s.progress,202);
      return send({...s.view(),local,busy:s.busy,now:marketDate(Date.now()),sec:hasContact});
    }
    if (path==='/status') {
      return send({busy:s.busy,...s.progress,runs:local?s.store.runs():[],error:s.store.get('error')?.message,
        ...(local && {mailReady:ready(),mailEnabled:!!s.store.get('email')})});
    }
    if (path==='/investors') return send(await sameJob('investors',()=>investors(s.store)));
    if (path==='/calendar') return send(await s.large());
    if (!validSymbol(symbol)) return send({error:'Enter a US ticker.'},400);
    if (path==='/stock') return send(await s.extra(symbol));
    if (path==='/options') return send(await s.options(symbol));
    if (path==='/insiders') {
      if (!s.symbols().includes(symbol)) return send({error:'Add this ticker to your list first.'},400);
      const cached=s.store.get('insiders:'+symbol,6*3600000);
      if (cached) return send(cached);
      return send(await sameJob('insiders:'+symbol,()=>insiders(s.store,symbol)));
    }
    return send({error:'Unknown scanner endpoint'},404);
  } catch (error) {
    const message=/^(No |Missing |Close |SEC |Refresh |Large-|Yahoo )/.test(error.message)?error.message:'Source unavailable. Retry after refreshing prices.';
    return send({error:message},502);
  }
}
