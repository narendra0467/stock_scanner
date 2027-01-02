import { execFile } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { shift } from './signals.js';

export const ready=()=>/^[a-z0-9._+-]+@gmail\.com$/i.test(process.env.MOVERS_GMAIL||'') &&
  !!process.env.MOVERS_APP_PASSWORD?.trim() && !process.env.RENDER;
const last=store=>store.db.prepare('SELECT COALESCE(MAX(rowid),0) AS id FROM alerts').get().id;
export function enable(store,on) {
  if (on && !ready()) throw Error('Missing personal Gmail settings');
  store.put('email',on?{cursor:last(store)}:null);
}

const percent=n=>Number.isFinite(n)?n.toFixed(1)+'%':'unavailable';
export async function compose(scanner,day,changes) {
  const lines=[],events=[];
  for (const change of changes) {
    if (/Earnings date moved| · Reports /.test(change)) continue;
    if (/200-week EMA|→ Triggered|https:\/\/(www\.sec\.gov|disclosures-clerk\.house\.gov)\//.test(change)) lines.push(change);
  }
  for (const symbol of scanner.symbols()) {
    const stock=scanner.stock(symbol);
    const report=stock?.earnings;
    const moved=changes.some(x=>x.includes(' · '+symbol+' · Earnings date moved'));
    if (!report || report.date<day || (!moved && report.date>shift(day,7))) continue;
    let z;
    try {z=await scanner.options(symbol);} catch { /* Keep the date without a number. */ }
    const next=z?.earnings?.next || report;
    const past=z?.earnings?.previous?.map(p=>percent(p.pct)+(p.source?'*':'')).join(', ')||'unavailable';
    const move=z?.move?'±'+percent(z.move.pct):'unavailable';
    events.push(`${next.date} · ${symbol} · ${next.time} · ${next.status}${moved?' · date changed':''} · Priced move ${move} · Previous moves ${past}`);
  }
  if (!events.length && !lines.length) return '';
  return [...events.sort(),...lines,'','* Filing time used as a proxy for the announcement.',
    'Delayed data. Verify dates and quotes. For education only. Options involve risk.'].join('\n');
}

function send(body) {
  return new Promise((resolve,reject)=>{
    const child=execFile(process.env.SCANNER_PYTHON||'python',['-B','-m','src.scanner.send_alerts'],{
      cwd:fileURLToPath(new URL('../../',import.meta.url)),timeout:45000,windowsHide:true,
      env:{PATH:process.env.PATH,SystemRoot:process.env.SystemRoot,PYTHONUTF8:'1',
        MOVERS_GMAIL:process.env.MOVERS_GMAIL,MOVERS_APP_PASSWORD:process.env.MOVERS_APP_PASSWORD},
    },error=>error?reject(Error('Scanner delivery failed. Check Python and personal Gmail settings.')):resolve());
    child.stdin.on('error',reject);
    child.stdin.end(body);
  });
}

export async function deliver(scanner,day,sender=send) {
  const store=scanner.store,settings=store.get('email');
  if (!settings||settings.day===day||!ready()) return;
  const cursor=last(store);
  const changes=store.db.prepare('SELECT message FROM alerts WHERE rowid>? AND rowid<=? ORDER BY rowid')
    .all(settings.cursor,cursor).map(x=>x.message);
  const body=await compose(scanner,day,changes);
  if (!store.get('email') || !ready()) return;
  if (body) await sender(body);
  store.put('email',{day,cursor});
}
