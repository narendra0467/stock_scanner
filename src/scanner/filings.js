// All reported activity retains the original filing. SEC reads are serialized
// and cached. The House reader handles only disclosed spouse transactions.
import { XMLParser } from 'fast-xml-parser';
import { readFileSync, existsSync } from 'node:fs';
import { resolve } from 'node:path';
import { unzipSync } from 'fflate';
import { change, avg, shift } from './signals.js';
import { config } from './config.js';
import { parseChart } from '../../longterm/data/yahoo.js';
import { validSymbol } from '../movers/universe.js';
import { marketDate } from '../movers/engine.js';

export const managers=[
  ['Berkshire Hathaway','1067983','US holding company'],
  ['Bill Ackman','2026053','Pershing Square'],
  ['David Tepper','1656456','Appaloosa LP'],
  ['Stanley Druckenmiller','1536411','Duquesne Family Office'],
  ['Dan Loeb','1040273','Third Point LLC'],
];
const house='https://disclosures-clerk.house.gov/public_disc/';
const sec='https://www.sec.gov';
const contactFile=resolve(process.env.SCANNER_DIR || '.scanner','sec-contact');
const agent=process.env.SEC_USER_AGENT || (existsSync(contactFile) ? 'StockScanner research '+readFileSync(contactFile,'utf8').trim() : '');
export const hasContact=!!agent;
const parse=new XMLParser({removeNSPrefix:true,parseTagValue:false,processEntities:false});
const list=x=>x==null?[]:Array.isArray(x)?x:[x];
const today=()=>marketDate(Date.now());
const desc=(a,b)=>b.amount-a.amount;
const dateUS=d=>{
  const [m,n,y]=d.split('/');
  return `${y.length===2?'20':''}${y}-${m.padStart(2,'0')}-${n.padStart(2,'0')}`;
};

export function housePurchases(text,url,filed) {
  const rows=[];
  for (const part of text.replaceAll('\0','').replace(/\s+/g,' ').split(/\bSP\s+/).slice(1)) {
    const m=part.match(/^(.{1,150}?)\(([A-Z.-]{1,8})\)\s*\[(ST|OP|AB)\]\s+P\s+([\d/]+)\s+[\d/]+\s+\$([\d,]+)\s*-\s*\$([\d,]+)/);
    if (!m) continue;
    const [,name,symbol,code,date,lo,hi]=m;
    const type=/exercised/i.test(part)?'Option exercise':code==='OP'?(/call option/i.test(part)?'Call':/put option/i.test(part)?'Put':'Option'):'Shares';
    const strike=part.match(/strike price of \$([\d,.]+)/i)?.[1];
    const expiry=part.match(/expiration date of ([\d/]+)/i)?.[1];
    rows.push({name:name.trim(),symbol,type,date:dateUS(date),url,filed,range:'$'+lo+' – $'+hi,
      amount:(+lo.replaceAll(',','') + +hi.replaceAll(',',''))/2, strike:strike?'$'+strike:null,expiry:expiry?dateUS(expiry):null});
  }
  return rows;
}

async function publicFile(url) {
  const res=await fetch(url,{signal:AbortSignal.timeout(13000)});
  if (!res.ok) throw Error('House disclosure unavailable');
  return new Uint8Array(await res.arrayBuffer());
}
async function houseData(store) {
  const {getDocument}=await import('pdfjs-dist/legacy/build/pdf.mjs');
  const year=+today().slice(0,4), rows=[];
  let latest, gaps=0;
  for (const y of [year,year-1,year-2]) {
    let files;
    try {
      const zip=unzipSync(await publicFile(house+'financial-pdfs/'+y+'FD.zip'));
      files=new TextDecoder().decode(zip[y+'FD.txt']).split(/\r?\n/).map(line=>line.split('\t'))
        .filter(f=>f[1]==='Pelosi' && f[2]==='Nancy' && f[4]==='P' && /^\d+$/.test(f[8]));
    } catch { gaps++;continue; }
    for (const f of files.reverse()) {
      const filed=dateUS(f[7]);
      if (filed<shift(today(),-731)) continue;
      latest=latest||filed;
      const key='house:'+f[8],url=house+'ptr-pdfs/'+y+'/'+f[8]+'.pdf';
      let buys=store.get(key);
      if (!buys) {
        try {
          const task=getDocument({data:await publicFile(url),isEvalSupported:false,useSystemFonts:true});
          const doc=await task.promise;
          let text='';
          for (let i=1;i<=doc.numPages;i++) text+=' '+(await (await doc.getPage(i)).getTextContent()).items.map(t=>t.str).join(' ');
          buys=housePurchases(text,url,filed);
          await task.destroy();
          store.put(key,buys);
        } catch { gaps++;continue; }
      }
      rows.push(...buys);
    }
  }
  if (!latest) throw Error('No House reports available');
  return {name:'Nancy Pelosi',firm:'US House · spouse disclosures',date:latest,house:true,gaps,
    additions:rows.sort((a,b)=>b.date.localeCompare(a.date)||desc(a,b)),portfolio:[]};
}

let tail=Promise.resolve(), blockedUntil=0;
function edgar(store,url,ttl=Infinity) {
  const key='sec:'+url;
  const query=async()=>{
    const saved=store.get(key,ttl);
    if (saved) return saved;
    if (!agent) throw Error('SEC contact not configured');
    if (blockedUntil>Date.now()) throw Error('SEC rate limit · retry later');
    await new Promise(resolve=>setTimeout(resolve,220));
    const res=await fetch(url,{headers:{'User-Agent':agent},redirect:'error',signal:AbortSignal.timeout(12000)});
    if (res.status===403 || res.status===429) blockedUntil=Date.now()+900000;
    if (!res.ok) throw Error('SEC unavailable · '+res.status);
    const data=url.endsWith('.json') ? await res.json() : await res.text();
    store.put(key,data);
    return data;
  };
  const pending=tail.then(query);
  tail=pending.catch(()=>{});
  return pending;
}

function matches(r,cik,form) {
  return r.form.flatMap((f,i)=>{
    if (f!==form) return [];
    const id=r.accessionNumber[i];
    const dir=`${sec}/Archives/edgar/data/${Number(cik)}/${id.replaceAll('-','')}/`;
    return [{id,dir,date:r.reportDate[i],filed:r.filingDate[i],url:dir+id+'-index.html',doc:r.primaryDocument[i].split('/').at(-1)}];
  });
}

async function submissions(store,cik,form,archives=false) {
  const root='https://data.sec.gov/submissions/';
  const info=(await edgar(store,root+'CIK'+String(cik).padStart(10,'0')+'.json',3600000)).filings;
  const rows=matches(info.recent,cik,form);
  if (archives) for (const file of info.files||[]) {
    if (file.filingTo<'2013-06-30' || !/^CIK\d{10}-submissions-\d+\.json$/.test(file.name)) continue;
    rows.push(...matches(await edgar(store,root+file.name),cik,form));
  }
  return rows;
}

export async function earningsFilings(store,symbol) {
  if (!agent) return [];
  const map=await edgar(store,sec+'/files/company_tickers.json',86400000);
  const cik=Object.values(map).find(x=>x.ticker===symbol.replace('.','-'))?.cik_str;
  if (!cik) return [];
  const r=(await edgar(store,'https://data.sec.gov/submissions/CIK'+String(cik).padStart(10,'0')+'.json',3600000)).filings.recent;
  const seen=new Set();
  return r.form.flatMap((f,i)=>{
    if (f!=='8-K' || !r.items[i]?.split(',').includes('2.02') || r.reportDate[i]!==r.filingDate[i]) return [];
    const ms=Date.parse(r.acceptanceDateTime[i]), date=r.filingDate[i];
    if (!Number.isFinite(ms) || marketDate(ms)!==date || seen.has(date)) return [];
    const clock=new Date(ms).toLocaleTimeString('en-GB',{timeZone:'America/New_York',hourCycle:'h23'});
    const time=clock<'09:30:00'?'Before open':clock>='16:00:00'?'After close':null;
    if (!time) return [];
    const id=r.accessionNumber[i];
    seen.add(date);
    return [{date,time,source:'8-K acceptance',url:sec+'/Archives/edgar/data/'+cik+'/'+id.replaceAll('-','')+'/'+id+'-index.html'}];
  }).slice(0,4);
}

// Only map exact identifiers. An unknown CUSIP stays a named holding.
const identifiers={
  '037833100':'AAPL','594918104':'MSFT','67066G104':'NVDA','023135106':'AMZN','02079K305':'GOOGL',
  '02079K107':'GOOG','30303M102':'META','88160R101':'TSLA','11135F101':'AVGO','007903107':'AMD',
  '64110L106':'NFLX','79466L302':'CRM','00724F101':'ADBE','68389X105':'ORCL','458140100':'INTC',
  '747525103':'QCOM','22160K105':'COST','931142103':'WMT','46625H100':'JPM','92826C839':'V',
  '57636Q104':'MA','91324P102':'UNH','532457108':'LLY','30231G102':'XOM','166764100':'CVX',
  '437076102':'HD','742718109':'PG','191216100':'KO','713448108':'PEP','254687106':'DIS','654106103':'NKE',
  '09857L108':'BKNG','69608A108':'PLTR','874039100':'TSM','025816109':'AXP','060505104':'BAC',
  '595112103':'MU','632307104':'NTRA','G7997R103':'STX','91529Y106':'UNM','90353T100':'UBER','11271J107':'BN',
  '526057104':'LEN','526057302':'LEN-B','247361702':'DAL','500754106':'KHC','674599105':'OXY',
  '615369105':'MCO','H1467J104':'CB','71531U102':'PS','44267T102':'HHH','76131D103':'QSR',
  '78409V104':'SPGI','45866F104':'ICE','H01301128':'ALC','84615Q103':'SPCX','92840M102':'VST',
  '512807306':'LRCX','01609W102':'BABA','038222105':'AMAT','35137L105':'FOXA','984245100':'YPF',
  '91332U101':'U','81141R100':'SE','457669307':'INSM','76155X100':'RVMD','G25508105':'CRH',
  '852234103':'XYZ','Y2573F102':'FLEX','14040H105':'COF','49338L103':'KEYS','538034109':'LYV',
  '00187Y100':'APG','T19377109':'BSP',
};
export function holdings(xml) {
  const data=parse.parse(xml).informationTable;
  const rows=new Map();
  for (const item of list(data?.infoTable)) {
    const type=item.putCall || 'Shares';
    const id=item.cusip+'-'+type;
    if (!item.cusip || !item.nameOfIssuer || item.shrsOrPrnAmt?.sshPrnamtType!=='SH') continue;
    const row=rows.get(id)||{id,name:item.nameOfIssuer.replaceAll('&amp;','&'),symbol:identifiers[item.cusip],type,shares:0,amount:0};
    row.shares+=Number(item.shrsOrPrnAmt.sshPrnamt);
    row.amount+=Number(item.value);
    if (Number.isFinite(row.shares+row.amount)) rows.set(id,row);
  }
  if (!rows.size) throw Error('No verifiable 13F rows');
  return [...rows.values()].sort(desc);
}

async function reportsFor(store,cik,all=false) {
  const reports=await submissions(store,cik,'13F-HR',all);
  // Pershing moved its reported holdings to the public parent in Q2 2026.
  if (cik==='2026053' && (all || reports.length<3)) {
    const prior=await submissions(store,'1336528','13F-HR',all);
    reports.push(...prior.filter(f=>f.date<'2026-06-30'));
  }
  const unique=reports.filter((r,i)=>r.date>='2013-06-30' && reports.findIndex(x=>x.date===r.date)===i);
  return unique.sort((a,b)=>b.date.localeCompare(a.date)).slice(0,all?Infinity:3);
}

async function tableFor(store,f) {
  const files=(await edgar(store,f.dir+'index.json')).directory.item;
  const table=files.find(x=>/\.xml$/i.test(x.name) && !/^primary_doc/i.test(x.name));
  if (!table) throw Error('SEC holdings table unavailable');
  return holdings(await edgar(store,f.dir+table.name));
}

// Walk backwards only through consecutive disclosures of the current holding.
// Share deltas and daily closes are both expressed in the latest split units.
export function positionHistory(id,reports,prices,splits) {
  let earliest, complete=false, total=0, cost=0, priced=0;
  const scale=d=>splits.filter(s=>s.date>d).reduce((v,s)=>v*s.ratio,1);
  const shares=r=>(r.rows.find(x=>x.id===id)?.shares||0)*scale(r.date);
  for (let i=0;i<reports.length;i++) {
    const cur=reports[i],older=reports[i+1];
    if (!cur.rows || !shares(cur)) break;
    earliest=cur;
    if (!older?.rows || older.date<shift(cur.date,-110)) break;
    const delta=shares(cur)-shares(older);
    if (delta>0.01) {
      total+=delta;
      const bars=prices.filter(b=>b.date>older.date && b.date<=cur.date);
      if (bars.length>=55 && bars[0].date<=shift(older.date,7) && bars.at(-1).date>=shift(cur.date,-5)) {
        cost+=avg(bars.map(b=>b.close))*delta;
        priced+=delta;
      }
    }
    if (!shares(older)) {complete=true;break;}
  }
  if (!earliest) return null;
  const first=prices.findLast(b=>b.date<=earliest.date);
  return {first:earliest.date,url:earliest.url,complete,
    firstClose:first?.date>=shift(earliest.date,-5)?first.close:null,
    average:complete && total>0 && priced===total ? cost/total : null};
}

export async function researchHistory(store,cik) {
  if (!managers.some(m=>m[1]===cik)) throw Error('No matching fund');
  const reports=await reportsFor(store,cik,true);
  let missing=0;
  for (const f of reports) {
    try { f.rows=await tableFor(store,f); }
    catch (e) { if (blockedUntil>Date.now() || f===reports[0]) throw e; missing++; }
  }
  const positions={};
  for (const row of reports[0].rows.filter(x=>x.type==='Shares').slice(0,10)) {
    let prices=[],splits=[];
    if (row.symbol && validSymbol(row.symbol)) {
      const key='history-prices:'+row.symbol;
      let data=store.get(key,86400000);
      if (!data) {
        try {
          const url='https://query1.finance.yahoo.com/v8/finance/chart/'+row.symbol.replace('.','-')+'?range=20y&interval=1d&events=splits';
          const res=await fetch(url,{signal:AbortSignal.timeout(12000)});
          if (!res.ok) throw Error('Price history unavailable');
          const payload=await res.json(),{bars,meta}=parseChart(payload);
          if (meta.currency!=='USD'||meta.symbol!==row.symbol.replace('.','-')) throw Error('Unmatched prices');
          data={prices:bars.map(({date,close})=>({date,close})),splits:Object.values(payload.chart.result[0].events?.splits||{})
            .map(s=>({date:marketDate(s.date*1000),ratio:s.numerator/s.denominator}))};
          store.put(key,data);
        } catch { /* Retain the first observed filing without a price. */ }
      }
      if (data) ({prices,splits}=data);
    }
    positions[row.id]=positionHistory(row.id,reports,prices,splits);
  }
  const history={positions,date:reports[0].date,count:reports.length-missing,missing,from:reports.at(-1).date};
  store.put('history:'+cik,history);
  return history;
}

async function fundData(store,[name,cik,firm]) {
  const reports=await reportsFor(store,cik);
  for (const f of reports) {
    f.rows=await tableFor(store,f);
    const cover=parse.parse(await edgar(store,f.dir+'primary_doc.xml')).edgarSubmission;
    f.total=Number(cover?.formData?.summaryPage?.tableValueTotal);
  }
  if (reports.length<3) throw Error('Insufficient quarterly coverage');
  await portfolioPrices(store,[...new Set(reports.flatMap(r=>r.rows.map(x=>x.symbol)).filter(Boolean))]);
  for (const report of reports) {
    // Some tables have a 1,000x scale discrepancy. Suppress their currency
    // figures instead of guessing a unit or displaying a misleading value.
    const compared=report.rows.flatMap(r=>{
      if (!r.symbol || r.type!=='Shares') return [];
      const end=store.db.prepare('SELECT c FROM prices WHERE symbol=? AND date<=? ORDER BY date DESC LIMIT 1').get(r.symbol,report.date)
        || {c:store.get('filing-prices:'+r.symbol)?.findLast(b=>b.date<=report.date)?.close};
      return end ? [r.amount/(r.shares*end.c)] : [];
    });
    const suspect=compared.filter(x=>x<0.02 || x>50).length;
    if (suspect>=2 && suspect>compared.length/2) for (const row of report.rows) row.unitsUnknown=true;
  }
  const additions=[];
  for (let i=0;i<2;i++) {
    const cur=reports[i],old=reports[i+1];
    for (const row of cur.rows) {
      const prev=old.rows.find(p=>p.id===row.id);
      const splits=store.get('splits:'+row.symbol);
      const scale=(splits||[]).filter(s=>s.date>old.date && s.date<=cur.date).reduce((n,s)=>n*s.ratio,1);
      const extra=row.shares-(prev?.shares||0)*scale;
      if (extra<=0 || row.shares<=0) continue;
      if (cik==='2026053' && row.symbol==='PS') continue;
      const dates=row.symbol && (store.get('filing-prices:'+row.symbol)||store.prices(row.symbol)).filter(b=>b.date>old.date && b.date<=cur.date);
      const estimate=dates?.length>=55 ? avg(dates.map(b=>b.close)) : null;
      additions.push({...row,date:cur.date,filed:cur.filed,url:cur.url,amount:row.amount*extra/row.shares,
        changeShares:extra,estimate:row.type==='Shares'?estimate:null,unverified:!!prev&&!splits,
        weight:cur.total>0?100*row.amount/cur.total:null});
    }
  }
  const current=reports[0];
  const portfolio=current.rows.map(row=>{
    const adds=additions.filter(a=>a.id===row.id && a.estimate && !a.unverified);
    const estimate=adds.length ? adds.reduce((v,a)=>v+a.estimate*a.changeShares,0)/adds.reduce((v,a)=>v+a.changeShares,0) : null;
    return {...row,date:current.date,url:current.url,estimate,weight:current.total>0?100*row.amount/current.total:null};
  });
  return {name,firm,portfolio,additions:additions.sort(desc),date:current.date,filed:current.filed,url:current.url};
}

export function insiderTrades(xml,f) {
  const doc=parse.parse(xml).ownershipDocument;
  if (!doc || doc.documentType!=='4' || /^(1|true)$/i.test(doc.aff10b5One) ||
      /10b5-?1|private placement|privately negotiated|private transaction/i.test(xml)) return [];
  const owners=list(doc.reportingOwner);
  if (owners.length!==1) return [];
  const relation=owners[0].reportingOwnerRelationship;
  const yes=v=>/^(1|true)$/i.test(v);
  if (!yes(relation?.isOfficer) && !yes(relation?.isDirector)) return [];
  const role=relation.officerTitle || (yes(relation.isDirector)?'Director':'Officer');
  if (/former|retired/i.test(role)) return [];
  const name=owners[0].reportingOwnerId.rptOwnerName;
  return list(doc.nonDerivativeTable?.nonDerivativeTransaction).flatMap(t=>{
    const a=t.transactionAmounts;
    if (t.transactionCoding?.transactionCode!=='P' || a?.transactionAcquiredDisposedCode?.value!=='A') return [];
    const amount=Number(a.transactionShares.value)*Number(a.transactionPricePerShare?.value);
    if (!(amount>0)) return [];
    return [{name,role,date:t.transactionDate.value,amount,url:f.url,filed:f.filed,symbol:doc.issuer.issuerTradingSymbol}];
  });
}

export function clusterBuys(rows) {
  return rows.map(r=>{
    const batch=rows.filter(x=>x.name===r.name && x.symbol===r.symbol && x.date<=r.date && x.date>shift(r.date,-config.insiderWindow));
    return {...r,amount:batch.reduce((s,x)=>s+x.amount,0),links:[...new Set(batch.map(x=>x.url))]};
  }).filter(r=>r.amount>=config.insiderMinimum).sort(desc);
}

async function portfolioPrices(store,symbols) {
  const asOf=store.get('summary')?.asOf;
  if (!asOf) return;
  const queue=symbols.filter(s=>validSymbol(s) && store.get('filing-prices:'+s)?.at(-1)?.date!==asOf &&
    (store.db.prepare('SELECT MAX(date) AS d FROM prices WHERE symbol=?').get(s)?.d??'')<asOf);
  await Promise.all(Array.from({length:4},async()=>{
    while (queue.length) {
      const s=queue.shift();
      try {
        const url='https://query1.finance.yahoo.com/v8/finance/chart/'+s.replace('.','-')+'?range=2y&interval=1d&events=splits';
        const res=await fetch(url,{signal:AbortSignal.timeout(8000)});
        if (!res.ok) continue;
        const payload=await res.json();
        const {meta,bars}=parseChart(payload);
        if (meta.currency!=='USD'||meta.symbol!==s.replace('.','-')) continue;
        const saved=bars.filter(b=>b.date<=asOf);
        if (!saved.length) continue;
        store.put('filing-prices:'+s,saved);
        if (!store.get('splits:'+s)) store.put('splits:'+s,Object.values(payload.chart.result[0].events?.splits||{}).map(e=>({
          date:marketDate(e.date*1000),ratio:e.numerator/e.denominator,
        })));
      } catch { /* Prices outside the watchlist are optional. */ }
    }
  }));
}
function mark(store,row) {
  if (!row.symbol) return row;
  const latest=store.db.prepare('SELECT date,c AS close FROM prices WHERE symbol=? ORDER BY date DESC LIMIT 1').get(row.symbol);
  const external=store.get('filing-prices:'+row.symbol);
  const data=external?.at(-1)?.date>(latest?.date??'')?external:null;
  const current=data?.at(-1)||latest;
  const base=data ? data.findLast(b=>b.date<=row.date) :
    store.db.prepare('SELECT date,c AS close FROM prices WHERE symbol=? AND date<=? ORDER BY date DESC LIMIT 1').get(row.symbol,row.date);
  if (!current || !base || base.date<shift(row.date,-4) || current.date<row.date) return row;
  const splits=store.get('splits:'+row.symbol)||[];
  const scale=splits.filter(s=>s.date>row.date && s.date<=current.date).reduce((x,s)=>x*s.ratio,1);
  const value=row.type==='Shares' && row.shares ? row.shares*scale*current.close : null;
  return {...row,now:current.close,then:base.close,asOf:current.date,since:change(base.close,current.close),value};
}

export async function investors(store) {
  const results=[];
  for (const [name,cik,firm] of [['Nancy Pelosi',null,'House · spouse disclosures'],...managers]) {
    const key='investor:v4:'+name;
    let group=store.get(key,6*3600000);
    if (!group) {
      try {
        group=cik?await fundData(store,[name,cik,firm]):await houseData(store);
        if (!cik) await portfolioPrices(store,[...new Set(group.additions.map(r=>r.symbol))]);
        const previous=store.get(key);
        if (previous) for (const buy of group.additions) {
          if (!previous.additions.some(r=>r.url===buy.url)) store.record(name+buy.url,`${name} · ${buy.name} · ${buy.date} · ${buy.url}`);
        }
        store.put(key,group);
      } catch (e) {
        group={...(store.get(key)||{name,firm,portfolio:[],additions:[]}),error:e.message};
      }
    }
    const history=cik && store.get('history:'+cik);
    results.push({...group,cik,history:history?.date===group.date?history:null,
      portfolio:group.portfolio.map(r=>mark(store,r)),additions:group.additions.map(r=>mark(store,r))});
  }
  return results;
}

export async function insiders(store,symbol) {
  const map=await edgar(store,sec+'/files/company_tickers.json',86400000);
  const cik=Object.values(map).find(x=>x.ticker===symbol.replace('.','-'))?.cik_str;
  if (!cik) throw Error('SEC issuer not matched');
  const filings=(await submissions(store,cik,'4')).filter(f=>f.filed>=shift(today(),-731));
  const trades=[];
  let gaps=0;
  for (const f of filings) {
    try {
      const xml=await edgar(store,f.dir+f.doc);
      const rows=insiderTrades(xml,f).filter(r=>r.symbol===symbol && r.date>=shift(today(),-731));
      trades.push(...rows);
    } catch (error) {
      if (blockedUntil>Date.now()) throw error;
      gaps++;
    }
  }
  const buys=clusterBuys(trades);
  if (store.get('insiders:'+symbol)) for (const b of buys) {
    if (!store.get('insiders:'+symbol).buys.some(p=>p.url===b.url)) store.record('insider:'+b.url,`${symbol} · ${b.name} · ${b.date} · ${b.url}`);
  }
  const result={buys:buys.map(b=>mark(store,b)),gaps,total:filings.length};
  store.put('insiders:'+symbol,result);
  return result;
}
