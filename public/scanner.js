import { chartEvents } from './signalChart.js';
import { active,button,color,detail,empty,escape,group,labels,lastCross,link,metrics,money,move,near,score,select,signalCard,table } from './scanViews.js';
import { earningsCard, earningsView, insiderView, investorView, putCard, putIntro } from './researchViews.js';

const $=id=>document.getElementById(id);
const views={overview:'Nine checks',stages:'Setups',ema:'8 / 21 EMA',rsi:'RSI',long:'200-week',earnings:'Earnings',puts:'Puts',filings:'Filings',activity:'Activity'};
const titles={...views,overview:'Signal overview',stages:'Breakout stages',ema:'Daily EMA crosses',rsi:'RSI divergences',long:'Long-term trend',earnings:'Earnings calendar',puts:'Get paid to wait',filings:'Reported purchases',activity:'Scan activity'};
const state={tab:'overview',symbol:'AAPL',scope:'mine',order:'date',holdings:'buys',nearLimit:5,frame:'daily'};
const symbolOK=s=>/^[A-Z][A-Z0-9]{0,8}([.-][A-Z]{1,2})?$/.test(s);
const compact=()=>matchMedia('(max-width:790px)').matches;
const rows=new Map(),options={},insiders={},jobs=new Map();
let data,watch=[],funds,large,loadingLarge=false,undo=[],visible=[],timer,checking=false;
const lookup=s=>rows.get(s);
const wait=ms=>new Promise(r=>setTimeout(r,ms));
const fmtDate=t=>new Date(t).toLocaleString('en-US',{dateStyle:'medium',timeStyle:'short',timeZone:'America/New_York'})+' ET';
function saved(key) {
  try {return JSON.parse(localStorage.getItem('scanner.'+key));} catch{return null;}
}
function save(key,v) { localStorage.setItem('scanner.'+key,JSON.stringify(v)); }
function issue(text) { $('issues').textContent=text; }

async function api(path='',body) {
  const res=await fetch('/api/scanner'+path,body?{method:'POST',headers:{'X-Scanner':'local','Content-Type':'application/json'},body:JSON.stringify(body)}:{});
  const value=await res.json();
  if (!res.ok) throw Error(value.error||'Request failed');
  return value;
}
function loading(status) {
  $('loading').hidden=false;
  $('loading').innerHTML=`<progress max="${status.total||1}" value="${status.done||0}"></progress> ${escape(status.step)} · ${status.done}/${status.total}`;
}
async function load(keep=false) {
  try {
    let result=await api();
    while (result.busy || !result.rows) {
      const progress=result.rows?await api('/status'):result;
      loading(progress);
      while ((await api('/status')).busy) { await wait(900);loading(await api('/status')); }
      result=await api();
    }
    data=result;
    large=null;
    Object.assign(insiders,data.insiderCache);
    rows.clear();
    Object.keys(options).forEach(s=>delete options[s]);
    for (const r of data.rows) rows.set(r.symbol,r);
    watch=data.local?data.symbols:(saved('watch')||data.symbols);
    state.nearLimit=data.local?data.near:(saved('near')||5);
    $('loading').hidden=true;
    $('run').hidden=!data.local;
    $('run').disabled=false;
    const sum=data.summary;
    $('stamp').innerHTML=`${sum?'Close · '+sum.asOf+' &nbsp; / &nbsp; '+sum.count+' updated &nbsp; / &nbsp; ':''}
      ${link('https://finance.yahoo.com/','Yahoo Finance')} · USD · Saved prices, not a live feed`;
    issue([data.error,...(sum?.errors||[]).map(e=>e.symbol+' · '+e.reason+' (last saved copy retained if available)')].filter(Boolean).join(' | '));
    if (!keep) navigate();
    else render();
    loadInvestors();
    if (!data.local) for (const s of watch.filter(s=>!lookup(s))) await fetchStock(s);
    render();
  } catch (error) {
    $('loading').hidden=true;
    $('run').disabled=false;
    issue(error.message);
  }
}
async function loadInvestors() {
  try { funds=await api('/investors'); } catch { funds=[]; }
  if (state.tab==='filings') render();
  if (state.tab==='overview') updateChecks();
}
async function fetchStock(s) {
  if (!symbolOK(s)) return;
  if (rows.has(s)) return lookup(s);
  const row=await api('/stock?symbol='+encodeURIComponent(s));
  rows.set(s,row);
  return row;
}
async function derivative(s) {
  if (options[s]) return;
  if (jobs.has(s)) return jobs.get(s);
  const job=(async()=>{
    try {options[s]=await api('/options?symbol='+encodeURIComponent(s));}
    catch(e) {options[s]={moveReason:e.message,put:{reason:e.message}};}
    jobs.delete(s);
    if (state.tab==='overview'&&s===state.symbol) updateChecks();
    if (['earnings','puts'].includes(state.tab)) delayed();
  })();
  jobs.set(s,job);
  return job;
}
function delayed() { clearTimeout(timer);timer=setTimeout(render,240); }
async function queueQuotes(symbols) {
  const queue=symbols.filter(s=>!options[s]);
  await Promise.all(Array.from({length:3},async()=>{
    while (queue.length && ['puts','earnings'].includes(state.tab)) await derivative(queue.shift());
  }));
}
async function extended() {
  if (loadingLarge || large?.done) return;
  loadingLarge=true;
  try {
    large??=await api('/calendar');
    const current=large;
    const queue=current.selected.filter(s=>!lookup(s));
    await Promise.all(Array.from({length:3},async()=>{
      while (queue.length && current===large && state.tab==='earnings' && state.scope==='all') {
        try {await fetchStock(queue.shift());} catch {current.partial=true;}
        delayed();
      }
    }));
    current.done=!queue.length;
  } catch(e){large={done:true,selected:[],error:true};issue(e.message);}
  finally { loadingLarge=false;render(); }
}
async function loadInsiders(s) {
  if (!data.sec) return issue('SEC contact is not configured for this server.');
  if (checking) return;
  checking=true;
  const list=s==='all'?watch.filter(k=>!lookup(k)?.fund && (!insiders[k]||insiders[k].error||insiders[k].gaps)):[s];
  try {
    for (const k of list) {
      insiders[k]={loading:true};render();
      try { insiders[k]=await api('/insiders?symbol='+k); }
      catch (e) {insiders[k]={error:e.message};issue(e.message);break;}
      if (state.tab!=='filings') break;
    }
  } finally {checking=false;render();}
}

function navigate() {
  const id=location.hash.slice(1);
  const tab=Object.hasOwn(views,id)?id:location.pathname==='/admin'?'activity':'overview';
  Object.assign(state,{tab,filter:'all',sort:({overview:'score',ema:'manual',stages:'distance',rsi:'latest',long:'nearest'})[tab],
    bias:tab==='ema'?'up':'bull',period:tab==='long'?260:tab==='rsi'?252:63,focus:0,highlight:null,manager:-1,showAll:false,open:false,
    minPrice:0,minVolume:0,minCap:0,filing:'funds'});
  $('search').value='';
  $('title').textContent=titles[tab];
  $('views').innerHTML=group('tab',views,tab);
  $('popup').close();
  window.scrollTo(0,0);
  if (data) render();
}

function changed() {
  const since=data.summary?.changes||[];
  const last=watch.map(lookup).filter(Boolean).flatMap(r=>{
    const labels=[];
    if(r.shortEvents.at(-1)?.date===r.date) labels.push(r.symbol+' crossed '+r.shortEvents.at(-1).side+' (8/21)');
    if(r.daily.entered===r.date) labels.push(r.symbol+' → '+r.daily.stage);
    for (const k of ['bull','bear']) if(r[k].at(-1)?.date===r.date) labels.push(r.symbol+' · '+k+'ish RSI');
    return labels;
  });
  const lines=state.tab==='stages'?since:last;
  return `<div class="strip"><b>${state.tab==='stages'?'Since the last scan':'Latest close'}</b> ${escape(lines.slice(0,3).join(' · '))||'No new changes.'}
    ${lines.length>3?`<details><summary>+${lines.length-3} more</summary>${lines.slice(3).map(x=>'<p>'+escape(x)+'</p>').join('')}</details>`:''}</div>`;
}
function tiles(options,rows,predicate) {
  return `<div class="tiles">${Object.entries(options).map(([id,label])=>{
    const count=rows.filter(r=>id==='all'||predicate(r,id)).length;
    return button('filter',id,`<span>${label}</span><strong class="${id==='good'?'pos':id==='warnings'?'neg':''}">${count}</strong>`,state.filter===id);
  }).join('')}</div>`;
}

function updateChecks() {
  const r=lookup(state.symbol);
  if (!r||!$('detail-body')||state.tab!=='overview') return;
  const current=$('detail-body');
  const values=[$('budget')?.value,$('exit')?.value];
  const open=current.querySelector('details')?.open;
  current.innerHTML=detail(r,state,options[r.symbol],funds);
  if (open) {
    current.querySelector('details').open=true;
    $('budget').value=values[0];$('exit').value=values[1];
  }
  sizing();
}
function sizing() {
  const r=lookup(state.symbol);
  if (!$('budget')||!r) return;
  const risk=+$('budget').value,price=+$('exit').value;
  const shares=Math.floor(risk/(r.price-price));
  $('size').textContent=price>0&&price<r.price&&risk>0?
    `${shares} shares · ${money(shares*r.price)} position · ${money(shares*(r.price-price))} modeled loss`:'Enter a positive budget and an exit below the close.';
}

function overview(list) {
  const matches=(r,k)=>k==='good'?score(r)>0:k==='even'?score(r)===0:score(r)<0;
  $('main').innerHTML=changed()+tiles({all:'All',good:'More good',even:'Even',warnings:'More warnings'},list,matches);
  visible=list.filter(r=>state.filter==='all'||matches(r,state.filter));
  if (state.sort==='score') visible.sort((a,b)=>score(b)-score(a)||b.dailyChange-a.dailyChange);
  if (state.sort==='move') visible.sort((a,b)=>b.dailyChange-a.dailyChange);
  if (!visible.some(r=>r.symbol===state.symbol)) state.symbol=visible[0]?.symbol;
  const row=lookup(state.symbol);
  const roster=visible.map(r=>button('pick',r.symbol,`<span class="line"><strong>${r.symbol}</strong> ${money(r.price)} <span>${move(r.dailyChange)}</span></span>
    <span class="labels">${labels(r)}</span>`,r===row)).join('');
  $('content').innerHTML=`<div class="layout ${state.open?'open':''}">
    <section class="panel roster"><div class="space"><b>Watchlist · ${visible.length}</b>${select('sort',{score:'Best score',move:'Daily move',manual:'My order'},state.sort)}</div>
      <div class="list">${roster||empty('No matching stocks.')}</div></section>
    ${row?`<section class="panel detail"><div class="space">
      <button data-action="back" class="back">← List</button>
      <div class="tabs"><button data-action="prev" aria-label="Previous stock">‹</button>
      <button data-action="next" aria-label="Next stock">›</button></div>
      ${button('fundamentals',row.symbol,'Fundamental report ↗')}</div>
      <div id="detail-body">${detail(row,state,options[row.symbol],funds)}</div>
      <small>One point each for trend direction, the 200-week level, active RSI divergences and the peer group’s return. Negative signs subtract a point. Missing data and event checks carry no points.</small></section>`:''}</div>`;
  if (row) {sizing();derivative(row.symbol);}
}

function signals(input) {
  const {tab,filter,sort,frame,bias}=state;
  let list=[...input],head='',note='',filters='',sorting={};
  if (tab==='stages') {
    list=list.filter(r=>r.price>=state.minPrice && r.volume>=state.minVolume && (r.marketCap||0)>=state.minCap*1e9);
    const matches=(r,k)=>r[frame].stage===k;
    head=changed()+tiles({all:'All',Watch:'Watch',Triggered:'Triggered',Confirmed:'Confirmed'},list,matches);
    filters=group('frame',{daily:'Daily',weekly:'Weekly'},frame)+
      [['minPrice','Min $'],['minVolume','Avg shares'],['minCap','Cap $B']].map(([k,t])=>`<label>${t} <input type="number" min="0" data-change="${k}" value="${state[k]}"></label>`).join('');
    list=list.filter(r=>filter==='all'||matches(r,filter));
    sorting={distance:'Closest to level',date:'Newest stage',price:'Highest price'};
    if (sort==='distance') list.sort((a,b)=>Math.abs(a[frame].distance??Infinity)-Math.abs(b[frame].distance??Infinity));
    if (sort==='date') list.sort((a,b)=>(b[frame].entered||'').localeCompare(a[frame].entered||''));
    if (sort==='price') list.sort((a,b)=>b.price-a.price);
    note='Watch begins within 3% of a 50-bar closing high. A close above that fixed level triggers it. A second close above confirms it. A decline over 8% on Watch or a close below the level within five bars of triggering ends the setup. Weekly stages use completed weeks.';
  } else if (tab==='ema') {
    const down=bias==='down';
    filters=group('bias',{up:'Bullish crosses',down:'Bearish crosses'},bias)+group('filter',down?{below:'Below',above:'Above',all:'All'}:{all:'All',above:'Above',below:'Below'},filter);
    sorting={manual:'My order',latest:down?'Newest cross below':'Newest cross',move:down?'Biggest drop':'Biggest move'};
    list=list.filter(r=>filter==='all'||(filter==='above'?r.trend>0:r.trend<0));
    if (sort==='latest') list.sort((a,b)=>(lastCross(b,down)?.date||'').localeCompare(lastCross(a,down)?.date||''));
    if (sort==='move') list.sort((a,b)=>down?a.dailyChange-b.dailyChange:Math.abs(b.dailyChange)-Math.abs(a.dailyChange));
    note='Daily closes only. EMAs lag price. A cross can precede sideways trading or a reversal. Review support, resistance, volume and RSI together.';
  } else if (tab==='long') {
    head='<div class="strip">Only use this for companies you believe in for the long term. Price can fall through the average and never recover.</div>';
    filters=group('filter',{all:'All',near:'Near or approaching',above:'Above',below:'Below'},filter);
    list=list.filter(r=>filter==='all'||(filter==='near'?['Near','Approaching'].includes(near(r,state.nearLimit)):filter==='above'?r.gap>0:r.gap<0));
    list.sort((a,b)=>Math.abs(a.gap??Infinity)-Math.abs(b.gap??Infinity));
    note=`Near means within ${state.nearLimit}%. Approaching means within 15% and closer than four weeks ago. Rings mark crosses and the dot marks the last touch. The most recent week may still be forming.`;
  } else {
    const bear=bias==='bear';
    filters=group('bias',{bull:'Bullish',bear:'Bearish'},bias)+group('filter',{all:'All',Active:'Active now',Earlier:'Earlier',Failed:'Failed'},filter);
    sorting=bear?{latest:'Latest signal',drop:'Biggest drop'}:{latest:'Latest signal'};
    list=list.filter(r=>r[bias].length && (filter==='all'||r[bias].at(-1).state===filter));
    if (sort==='drop') list.sort((a,b)=>Math.min(...a.bear.map(s=>s.drop))-Math.min(...b.bear.map(s=>s.drop)));
    else list.sort((a,b)=>b[bias].at(-1).date.localeCompare(a[bias].at(-1).date));
    note=`${bear?'Buying strength weakened. Drop measures the worst close over 30 sessions before invalidation.':'Selling strength weakened. Return starts at confirmation.'} Signals arrive five sessions late and can fail repeatedly in a strong trend. Filters use the latest signal.`;
  }
  visible=list;
  $('main').innerHTML=head+`<div class="filters">${filters}<span class="push">${Object.keys(sorting).length>1?select('sort',sorting,sort):''}</span></div>
    <p class="note sub">${list.length} matching · ${note}</p>`;
  $('content').innerHTML=list.length?`<div class="grid ${tab==='ema'?'ema-grid':''}">${list.map(r=>signalCard(r,state)).join('')}</div>`:empty('No matching setups for this filter.');
}

function popup(html) {
  $('dialog-data').innerHTML=html;
  if (!$('popup').open) $('popup').showModal();
}
function openDetail() {
  const r=lookup(state.symbol);
  if (r) popup(detail(r,state,options[r.symbol],funds));
}
async function activity() {
  const status=await api('/status');
  if (state.tab!=='activity') return;
  $('content').innerHTML=`<section class="panel"><h2>After-close monitoring</h2>
    <p>Trading days at 5:15 pm Eastern while this server is running. Prices and stage history are saved locally. Weekly signals update on the final session of each week.</p>
    ${metrics([['Most recent close',data.summary?.asOf||'—'],['SEC contact',data.sec?'Configured':'Missing'],['Delivery',status.mailEnabled&&status.mailReady?'Personal Gmail + in app':'In-app alerts']])}
    ${data.local?`<details><summary>My scanner alerts</summary>
      <p>New triggers, crosses or approaches to the 200-week line, newly detected purchases, and changed or upcoming earnings within seven days. Quiet days skip delivery.</p>
      ${!status.mailReady?'<p>Add MOVERS_GMAIL and MOVERS_APP_PASSWORD to the local server environment to use your personal Gmail. Only the sender receives these emails.</p>':''}
      ${status.mailReady||status.mailEnabled?button('email',status.mailEnabled?'no':'yes',status.mailEnabled?'Turn off scanner emails':'Enable personal scanner emails'):''}</details>`:''}
    <p>The daily Biggest Movers digest uses separate ${link('/#biggest-movers','preferences')}.</p>
    ${data.local?table(['Start · Eastern','Status'],status.runs.map(x=>[fmtDate(x.started),escape(x.note)])):'<p>Manual scans and logs are available on localhost.</p>'}</section>
    <section class="panel"><h2>Recent changes</h2>${data.alerts.map(a=>`<p>${escape(a.message)}</p>`).join('')||'<p>No new alerts yet.</p>'}</section>`;
}
function render() {
  if (!data) return;
  const term=$('search').value.trim().toUpperCase();
  const savedScroll=document.querySelector('.list')?.scrollTop||0;
  const symbols=[...new Set([...watch,...(term&&rows.has(term)?[term]:[])])];
  const list=symbols.map(lookup).filter(r=>r && (!term||r.symbol.includes(term)||r.name.toUpperCase().includes(term)));
  $('main').innerHTML='';
  if(state.tab==='overview') {
    overview(list);
    document.querySelector('.list').scrollTop=savedScroll;
  } else if (['stages','ema','rsi','long'].includes(state.tab)) signals(list);
  else if (state.tab==='activity') { $('content').innerHTML='';activity().catch(e=>issue(e.message)); }
  else if (state.tab==='filings') {
    $('main').innerHTML=`<div class="filters">${group('filing',{funds:'Big investors',insiders:'Insider buys'},state.filing)}
      <span class="sub">Approximate numbers. Prices updated ${data.summary?.asOf||'—'}.</span></div>`;
    $('content').innerHTML=(state.filing==='funds'?investorView(funds,state,data.local&&data.sec):insiderView(list.filter(r=>!r.fund),insiders))+
      `<div class="panel"><h3>These numbers are approximate</h3><p>SEC 13F reports show positions. Net increases use quarter-end values, not the actual cost. Prices paid and portfolio weights are estimates. Options show exposure, not a known bet direction. Corporate actions can change share counts. US House disclosures report ranges. Insider data comes from SEC Form 4. Changes use Yahoo closes for mapped stocks.</p>
      <small>Filings can arrive weeks later. Holdings may already have changed. For education only, not investment advice or a buy signal.</small></div>`;
  } else {
    const earning=state.tab==='earnings';
    let chosen=list;
    if (earning && state.scope==='all') {
      if (!large?.done && !loadingLarge) extended();
      chosen=[...list,...(large?.selected||[]).filter(s=>!symbols.includes(s) && s.includes(term)).map(lookup).filter(Boolean)];
      $('main').innerHTML=empty(loadingLarge?'Getting large-cap prices…':large && !large.error?`Checked ${large.checked} of ${large.total} other S&P 500 stocks. ${large.partial?'Some results unavailable.':''}`:'Large-cap coverage unavailable.');
    }
    if (earning) chosen=chosen.filter(r=>!r.fund);
    else chosen.sort((a,b)=>Number(b.fund)-Number(a.fund));
    $('content').innerHTML=earning?earningsView(chosen,state,options,new Set(watch),data.now):
      putIntro+`<div class="grid">${chosen.map(r=>putCard(r,options[r.symbol])).join('')}</div>`;
    if (!checkingQuotes && chosen.some(r=>!options[r.symbol])) {
      checkingQuotes=true;
      queueQuotes(chosen.map(r=>r.symbol)).finally(()=>{
        checkingQuotes=false;
        if (['earnings','puts'].includes(state.tab)) delayed();
      });
    }
  }
}

let checkingQuotes=false;
async function run() {
  $('run').disabled=true;
  try {await api('/run',{}); await load(true);}
  catch (e) {issue(e.message);$('run').disabled=false;}
}
$('run').onclick=run;
$('search').oninput=()=>{state.open=false;render();};
$('search-form').onsubmit=async event=>{
  event.preventDefault();
  const s=$('search').value.trim().toUpperCase();
  if (!symbolOK(s)) return issue('Enter a US ticker.');
  issue('Getting prices for '+s+'…');
  try {
    await fetchStock(s);
    issue('');
    Object.assign(state,{symbol:s,open:true,filter:'all'});
    render();
    if (['stages','ema','rsi','long'].includes(state.tab)) openDetail();
  } catch(e) {issue(s+' · '+e.message);}
};
function focusStock(symbol) {
  Object.assign(state,{symbol,open:true,focus:0,highlight:null});
  render();
  if (compact()) document.querySelector('.detail')?.scrollIntoView();
  else document.querySelector('.list [aria-pressed=true]')?.scrollIntoView({block:'nearest'});
}
document.addEventListener('click',event=>{
  const b=event.target.closest('button[data-action]');
  if (!b||!data) return;
  const {action,value}=b.dataset;
  switch(action) {
    case 'tab': location.hash=value; return;
    case 'back': state.open=false;break;
    case 'pick':focusStock(value);return;
    case 'prev':case 'next': {
      const index=visible.findIndex(r=>r.symbol===state.symbol);
      focusStock(visible[(index+(action==='next'?1:-1)+visible.length)%visible.length].symbol);return;
    }
    case 'filter': state.filter=value;state.open=false;break;
    case 'bias':
      Object.assign(state,{bias:value,filter:value==='down'?'below':'all',sort:value==='up'?'manual':'latest',highlight:null});
      break;
    case 'frame':state.frame=value;state.period=value==='weekly'?52:63;break;
    case 'detail':
      state.symbol=value;
      state.highlight=state.sort==='drop'?[...lookup(value).bear].sort((a,b)=>a.drop-b.drop)[0]?.date:null;
      openDetail();return;
    case 'focus':state.focus=Number(value);updateChecks();return;
    case 'highlight':state.highlight=value;openDetail();return;
    case 'period':state.period=Number(value);if($('popup').open)openDetail();else updateChecks();return;
    case 'scope':case 'order':case 'filing':case 'holdings':state[action]=value;state.showAll=false;break;
    case 'manager':state.manager=Number(value);state.holdings='buys';state.showAll=false;break;
    case 'all':state.showAll=true;break;
    case 'insiderLoad':loadInsiders(value);return;
    case 'report':popup(earningsCard(lookup(value),options[value]));return;
    case 'reports':popup([...rows.values()].filter(r=>(options[r.symbol]?.earnings?.next||r.earnings)?.date===value).map(r=>earningsCard(r,options[r.symbol])).join(''));return;
    case 'email':
      b.disabled=true;
      api('/email?enabled='+value,{}).catch(e=>issue(e.message)).finally(render);
      return;
    case 'history': {
      const current=funds[state.manager];
      b.disabled=true;b.textContent='Reading quarterly reports…';
      api('/history?cik='+current.cik,{}).then(history=>{current.history=history;})
        .catch(e=>issue(e.message)).finally(render);
      return;
    }
    case 'fundamentals':window.open('/api/html?ticker='+encodeURIComponent(value),'_blank','noopener');return;
    default:return;
  }
  render();
});
document.addEventListener('change',event=>{
  const key=event.target.dataset.change;
  if (key) {state[key]=key==='sort'?event.target.value:Math.max(0,Number(event.target.value));render();}
});
document.addEventListener('input',event=>{if(['budget','exit'].includes(event.target.id))sizing();});
$('edit').onclick=()=>{
  if (!data) return;
  undo=[];$('symbols').value=watch.join(', ');$('near').value=state.nearLimit;
  $('storage').textContent=data.local?'Saved to this local scanner, including the after-close watchlist.':'Saved in this browser. Server scans use the owner’s watchlist.';
  $('editor').showModal();
};
$('symbols').onbeforeinput=()=>undo.push($('symbols').value);
$('undo').onclick=()=>{if(undo.length)$('symbols').value=undo.pop();};
$('reset').onclick=()=>{undo.push($('symbols').value);$('symbols').value=data.defaults.join(', ');};
$('cancel').onclick=()=>$('editor').close();
$('editor-form').onsubmit=async event=>{
  event.preventDefault();
  const symbols=[...new Set($('symbols').value.toUpperCase().split(/[\s,]+/).filter(Boolean))];
  if (!symbols.length||symbols.length>60||!symbols.every(symbolOK)) return $('storage').textContent='Use 1–60 valid US tickers.';
  const near=Number($('near').value);
  try {
    $('storage').textContent='Getting prices…';
    if (data.local) await api('/watch',{symbols,near});
    else {
      for(const s of symbols) await fetchStock(s);
      save('watch',symbols);save('near',near);watch=symbols;state.nearLimit=near;
    }
    $('search').value='';$('editor').close();large=null;
    if(data.local) await load(true);else render();
  } catch(e) {$('storage').textContent=e.message;}
};
document.documentElement.classList.toggle('light',saved('theme')==='light');
$('theme').onclick=()=>save('theme',document.documentElement.classList.toggle('light')?'light':'dark');
window.addEventListener('hashchange',navigate);
chartEvents(document,lookup);
navigate();
load();
