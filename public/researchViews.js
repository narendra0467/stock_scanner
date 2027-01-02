import { chart } from './signalChart.js';
import { button,card,compact,empty,escape,group,link,metrics,money,move,pct,table,tag } from './scanViews.js';

const dateLabel=date=>new Date(date+'T12:00Z').toLocaleDateString('en-US',{month:'short',day:'numeric',timeZone:'UTC'});
const sourceTime=ms=>new Date(ms).toLocaleString('en-US',{dateStyle:'medium',timeStyle:'short',timeZone:'America/New_York'})+' ET';
const small=n=>Number.isFinite(n)?n.toFixed(1)+'%':'—';
const nfmt=n=>n?.toLocaleString('en-US')||'—';
const event=(r,quotes)=>quotes[r.symbol]?.earnings?.next||r.earnings;
export function earningsCard(r,z) {
  const report=z?.earnings?.next||r.earnings,m=z?.move;
  const previous=z?.earnings?.previous||[];
  return `<article class="card">
    <div class="space"><b>${r.symbol}</b>${tag(report?.status||'No date',report?.conflict?'warn':'')}</div>
    <small>${escape(r.name)}</small><p>${report?.date||'—'} ${report?.end?'to '+report.end:''} · ${report?.time||'Time unknown'}</p>
    ${report?.conflict?`<p class="warn">Other calendar · ${report.conflict}</p>`:''}
    ${m?`<b class="number">±${small(m.pct)}</b>
      <div class="ruler"></div><div class="space">${money(m.low)} <b>${money(z.spot)}</b> ${money(m.high)}</div>
      <small>${m.expiry} · ${money(m.strike)} strike · call ${money(m.call)} + put ${money(m.put)}</small>`:
      `<b>${z?'No number yet':'Checking quotes…'}</b><small>${escape(z?.moveReason||'')}</small>`}
    <p>Previous reactions</p>
    <div class="labels">${previous.map(x=>`<span class="tag" title="${x.date} · ${x.time}">${x.url?link(x.url,dateLabel(x.date)+'*'):dateLabel(x.date)} ${move(x.pct,1)}</span>`).join('')||'No verified report times'}</div>
    ${previous.some(x=>x.source)?'<small>* SEC 8-K filing time used as a proxy. The release time may differ.</small>':''}
    <p class="sub">${previous.length} of 4 reports available · ${link('https://finance.yahoo.com/quote/'+r.symbol+'/options/','Yahoo')} ${z?.earnings?.url?link(z.earnings.url,'Calendar'):''}</p>
    <small>${z?.checked?'Retrieved '+sourceTime(z.checked):''}</small></article>`;
}

export function earningsView(rows,state,quotes,favorites,today) {
  const upcoming=rows.filter(r=>{
    const d=event(r,quotes)?.date;
    return d && d>=today && Date.parse(d)-Date.parse(today)<=45*86400000;
  });
  const ranked=[...upcoming].sort((a,b)=>(quotes[b.symbol]?.move?.pct||0)-(quotes[a.symbol]?.move?.pct||0));
  const most=ranked.find(r=>quotes[r.symbol]?.move);
  const no=rows.filter(r=>!r.fund && favorites.has(r.symbol) && !quotes[r.symbol]?.move);
  const day=86400000,start=Date.parse(today);
  const first=start-((new Date(start).getUTCDay()+6)%7)*day;
  let calendar='';
  for(let ms=first; ms<=start+45*day;ms+=day) {
    const date=new Date(ms),weekday=date.getUTCDay(),iso=date.toISOString().slice(0,10);
    if (!weekday || weekday===6) continue;
    const reports=upcoming.filter(r=>event(r,quotes).date===iso).sort((a,b)=>+favorites.has(b.symbol)-+favorites.has(a.symbol));
    const visible=reports.slice(0,Math.max(3,reports.filter(r=>favorites.has(r.symbol)).length));
    calendar+=`<div><b>${['','Mon','Tue','Wed','Thu','Fri'][weekday]} ${dateLabel(iso)}</b>${visible.map(({symbol:s})=>
      `<button class="${favorites.has(s)?'favorite':''}" data-action="report" data-value="${s}">${s}<small>${quotes[s]?.move?'±'+small(quotes[s].move.pct):'—'}</small></button>`).join('')}
      ${reports.length>visible.length?button('reports',iso,'+'+(reports.length-visible.length)):''}</div>`;
  }
  return `<div class="strip">${today} → ${new Date(start+45*day).toISOString().slice(0,10)} · ${upcoming.length} reports
    ${most?`<b>Largest priced move · ${most.symbol} ±${small(quotes[most.symbol].move.pct)}</b>`:''}</div>
    <div class="filters">${group('scope',{mine:'My favorites',all:'Include $100B+ S&P stocks'},state.scope)}
    <div class="push tabs">${group('order',{date:'By date',size:'Biggest move'},state.order)}</div></div>
    ${state.order==='date'?`<div class="calendar">${calendar}</div>`:`<div class="grid">${ranked.map(r=>earningsCard(r,quotes[r.symbol])).join('')}</div>`}
    <details><summary>Favorites without a priced move · ${no.length}</summary>
    ${no.map(r=>button('report',r.symbol,r.symbol+' · '+(event(r,quotes)?.date||'No date'))).join(' ')}</details>
    <p class="sub">The option move is the nearest at-the-money call plus put midpoint divided by the underlying price. The first eligible expiry must cover the release and fall within ten days of it. Estimated dates may change.</p>`;
}

export function putCard(r,z) {
  const p=z?.put;
  const subtitle=`<div class="space"><b>${r.symbol}</b> ${money(z?.spot??r.price)} · ${p?.expiry||'—'}</div><small>${escape(r.name)}</small>`;
  const earnings=`<small>${r.fund?'Index fund':('Earnings · '+(z?.earnings?.next?.date||r.earnings?.date||'Unknown')+' · '+(z?.earnings?.next?.status||r.earnings?.status||''))}</small>`;
  if (!p?.strike || p.skip) return `<article class="card">${subtitle}<p class="warn">${p?.skip?'Skip · less than $10 per contract':escape(p?.reason||'Checking option quotes…')}</p>${earnings}</article>`;
  return `<article class="card">${subtitle}
    ${metrics([['Strike',money(p.strike)+'<small>'+small(p.under)+' below</small>'],['Premium',money(p.premium)+'<small>'+money(p.income)+' total</small>'],['Annualized',small(p.annual)+'<small>'+p.dte+' days</small>']])}
    ${chart(r,{mode:'put',period:84,mini:true,put:p.strike})}
    <p>${small(100*p.probability)} modeled expiry above strike · ${small(p.tail*100)} historical declines this large over ${p.horizon} sessions (${p.samples} windows).</p>
    ${table(['Per contract','USD'],[['Cash required',money(p.cash)],['Break-even',money(p.breakEven)],['Loss 10% below strike',money(p.loss10)],['Maximum loss',money(p.maxLoss)]])}
    ${earnings}<small>Open interest · ${nfmt(p.openInterest)} · IV ${small(p.volatility*100)}</small>
    <small>${link('https://finance.yahoo.com/quote/'+r.symbol+'/options/','Yahoo')} · ${p.basis} · ${sourceTime(p.basis==='Last trade'?p.tradeTime:z.checked)}</small></article>`;
}
export const putIntro=`<div class="note"><b>Cash-secured put research</b> · One monthly expiry 14–45 days away, before earnings. At least 100 open contracts, a 95% modeled probability of finishing above the strike and at most 5% qualifying historical declines.
  <details><summary>How to read the risks</summary>
  <p>Premiums can be small relative to the required cash. Assignment may happen early. One standard contract can require buying 100 shares at the strike even after a severe drop. One loss can exceed many premiums.</p>
  <p>Probability uses Black–Scholes implied volatility from the option price with a 4% rate and zero dividends. It is a risk-neutral estimate, not a guarantee or a forecast of assignment. Annualized premium assumes repetition without losses, fees or taxes.</p>
  <p>Closed markets use trades dated to the latest session. If quotes are missing, verify the chain with your broker. ${link('https://www.optionseducation.org/strategies/all-strategies/cash-secured-put','Options Industry Council')}</p></details></div>`;

function amount(row) {
  if (row.range) return escape(row.range);
  if (row.unitsUnknown) return nfmt(Math.round(row.changeShares??row.shares))+' shares';
  return compact(row.amount);
}
export function investorView(groups,state,canResearch=false) {
  if (!groups) return empty('Reading SEC and House disclosures…');
  const manager=groups[state.manager];
  if (!manager) {
    const votes=new Map();
    for (const m of groups) for (const r of m.portfolio.filter(r=>r.type==='Shares').slice(0,10)) {
      const key=r.id;
      if (!votes.has(key)) votes.set(key,{name:r.name,holders:[]});
      votes.get(key).holders.push(m.name);
    }
    const overlap=[...votes.values()].filter(v=>v.holders.length>=3);
    return `<div class="grid manager-grid">${groups.map((m,i)=>{
      const buy=m.house?m.additions[0]:m.additions.find(t=>t.date===m.date);
      return `<button data-action="manager" data-value="${i}" class="card">
        <span class="space"><b>${escape(m.name)}</b></span><small>${escape(m.firm)} · ${m.date||'No date'}</small>
        <p>${buy?escape(buy.symbol||buy.name)+' · '+amount(buy):'No verified increase'}</p>
        ${buy?.since!=null?move(buy.since)+' since '+buy.date:'<small>Price change unavailable</small>'}
        ${m.error?`<small class="warn">${escape(m.error)}</small>`:''}</button>`;
    }).join('')}</div>
    <section class="panel"><h3>Shared top holdings</h3>${overlap.map(v=>`<p>${escape(v.name)} · ${escape(v.holders.join(', '))}</p>`).join('')||'<p>No verified overlap across three reporting managers.</p>'}</section>`;
  }
  const portfolio=state.holdings==='portfolio'&&!manager.house;
  const all=portfolio?[...manager.portfolio.filter(r=>r.type==='Shares').slice(0,10),...manager.portfolio.filter(r=>r.type!=='Shares')]:manager.additions;
  const shown=state.showAll?all:all.slice(0,5);
  const priced=all.filter(r=>r.since!=null && r.type==='Shares');
  const hist=portfolio && manager.history;
  const total=manager.house?all.reduce((v,r)=>v+r.amount,0):0;
  const tabular=rows=>{
    const showTerms=manager.house && rows.some(r=>r.type!=='Shares');
    return table(['Security',manager.house?'Bought':'Quarter','Filed or est. size',manager.house?'% of purchases':'Portfolio',
      ...(showTerms?['Expiry','Strike']:[]),'Price then','Now','Since','Source'],rows.map(r=>{
      const h=hist?.positions?.[r.id];
      const first=h?`<small>${link(h.url,h.complete?'First held':'Held by')} ${h.first} · ${money(h.firstClose)}</small>`:'';
      const price=h?.average?'<small>Est. average '+money(h.average)+'</small>':!portfolio&&r.estimate&&!r.unverified?'<small>Quarter avg. '+money(r.estimate)+'</small>':'';
      return [`<b>${escape(r.symbol||r.name)}</b><small>${escape(r.type)}</small>${first}`,r.date,
        amount(r)+(r.unitsUnknown?'<small>Currency units inconsistent</small>':''),
        manager.house && total?'~'+Math.round(100*r.amount/total)+'%':small(r.weight),
        ...(showTerms?[escape(r.expiry||'—'),escape(r.strike||'—')]:[]),
        money(r.then)+price,money(r.now)+(portfolio&&r.value?'<small>Position at latest price '+compact(r.value)+'</small>':''),move(r.since),link(r.url,'Filing')];
    }));
  };
  const shares=shown.filter(r=>r.type==='Shares'),options=shown.filter(r=>r.type!=='Shares');
  const unknown=shares.filter(r=>r.then==null);
  const known=shares.filter(r=>r.then!=null);
  return `<section class="panel">${button('manager','-1','← All investors')}<h2>${escape(manager.name)}</h2>
    <p>${escape(manager.firm)} · ${manager.date||'Date unavailable'} · ${manager.house?'Spouse transactions, not a complete portfolio. Dollar ranges are as filed.':'Top reported holdings and estimated net additions over two quarters. Increased shares do not establish when a trade happened.'}</p>
    ${manager.error?empty(manager.error):''}${manager.gaps?empty(manager.gaps+' disclosure archives or files unavailable. Coverage is partial.'):''}
    <div class="tabs">${group('holdings',manager.house?{buys:'Reported purchases'}:{portfolio:'Portfolio',buys:'Latest increases'},portfolio?'portfolio':'buys')}</div>
    ${priced.length?`<p>${priced.filter(r=>r.since>0).length} of ${priced.length} priced share positions rose since the dates shown.</p>`:''}
    ${manager.house?'<small>Percentages use the midpoints of reported purchase ranges. The total covers the purchases shown here.</small>':''}
    ${hist?`<p>${hist.count} quarterly reports since ${hist.from} · ${hist.missing} unavailable. First held means the first reported quarter of the current position. Held by marks an incomplete history. Estimated averages weight split-adjusted quarterly closes by net shares added. Actual trade dates and cost basis are unknown.</p>`:
      portfolio && canResearch?button('history',manager.cik,'Trace top holdings through earlier filings'):''}
    ${known.length?'<h3>Shares</h3>'+tabular(known):''}
    ${unknown.length?'<h3>Other shares · price unavailable</h3>'+unknown.map(r=>link(r.url,r.name)+' · '+r.date+' · '+amount(r)).join('<br>'):''}
    ${options.length?'<h3>Options and exercises</h3>'+tabular(options):''}
    ${all.length>shown.length?button('all','yes','Show all '+all.length):''}</section>`;
}

export function insiderView(rows,insiders) {
  const found=rows.map(r=>({r,b:insiders[r.symbol]?.buys?.[0]})).filter(v=>v.b).sort((a,b)=>b.b.amount-a.b.amount);
  const biggest=found[0]?.b;
  const zero=rows.filter(r=>insiders[r.symbol]?.buys?.length===0 && !insiders[r.symbol]?.gaps);
  const pending=rows.filter(r=>!insiders[r.symbol]||insiders[r.symbol].error||insiders[r.symbol].gaps);
  return `${biggest?`<div class="strip"><b>${escape(biggest.name)} reported ${compact(biggest.amount)} in ${biggest.symbol} purchases</b>
    ${move(biggest.since)} since ${biggest.date}</div>`:''}
    <p>${pending.length?button('insiderLoad','all','Check remaining filings · '+pending.length):''} ${pending.length?'SEC lookups are paced. Large histories can take several minutes.':''}</p>
    <div class="grid">${found.map(({r,b})=>`<article class="card"><h3>${r.symbol} · ${compact(b.amount)}</h3>
      ${escape(b.name)} · ${escape(b.role)} ${chart(r,{mini:true,mode:'insiders',period:Math.max(52,r.weekBars.filter(w=>w[0]>=b.date).length+3),marker:b.date})}
      ${move(b.since)} since ${b.date} · ${b.links.map((url,i)=>link(url,'Form 4 '+(i+1))).join(' ')}</article>`).join('')}</div>
    <p>${zero.length?'No qualifying purchases in checked filings · '+zero.map(r=>r.symbol).join(', '):''}</p>
    <div class="quick">${pending.map(r=>button('insiderLoad',r.symbol,r.symbol+' · '+(insiders[r.symbol]?.error?'Retry':insiders[r.symbol]?.loading?'Checking':'Check'))).join('')}</div>
    <details><summary>How this works</summary>Two years of available Form 4 reports. At least $500,000 within 14 days by the same officer or director. Code P can include private purchases. Filings explicitly identifying private deals or 10b5-1 plans are excluded. Review the filing to verify the trade and role.</details>`;
}
