import { chart } from './signalChart.js';

export const escape = v => String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
export const money=n=>Number.isFinite(n)?'$'+n.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}):'—';
export const compact=n=>Number.isFinite(n)?'$'+n.toLocaleString('en-US',{notation:'compact',maximumFractionDigits:2}):'—';
export const pct=(n,d=2)=>Number.isFinite(n)?(n>0?'+':'')+n.toFixed(d)+'%':'—';
export const color=n=>n>0?'pos':n<0?'neg':'neutral';
export const move=(n,d)=>`<b class="${color(n)}">${pct(n,d)}</b>`;
export const tag=(name,tone='')=>`<span class="tag ${tone}">${escape(name)}</span>`;
export const button=(id,value,text,on=false)=>`<button data-action="${id}" data-value="${escape(value)}" aria-pressed="${on}">${text}</button>`;
export const group=(id,map,choice)=>Object.entries(map).map(([k,v])=>button(id,k,v,k===String(choice))).join('');
export const select=(id,map,choice)=>`<select data-change="${id}" aria-label="${id}">${Object.entries(map).map(([k,v])=>`<option value="${k}" ${k===choice?'selected':''}>${v}</option>`).join('')}</select>`;
export const link=(href,text)=>`<a target="_blank" rel="noopener noreferrer" href="${escape(href)}">${escape(text)} ↗</a>`;
export const metric=(title,value)=>`<div><dt>${title}</dt><dd>${value}</dd></div>`;
export const metrics=rows=>`<dl class="metrics">${rows.map(r=>metric(...r)).join('')}</dl>`;
export const table=(titles,rows)=>`<table><thead><tr>${titles.map(v=>`<th>${v}</th>`).join('')}</tr></thead><tbody>${rows.map(row=>`<tr>${row.map((v,i)=>`<td data-label="${titles[i]}">${v??'—'}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
export const empty=text=>`<div class="empty">${escape(text)}</div>`;
export const rate=(n,total)=>total?`${(100*n/total).toFixed(1)}% (${n}/${total})`:'No completed samples';
export const lastCross=(r,down)=>down?r.shortEvents.findLast(e=>e.side==='below'):r.shortEvents.at(-1);
export const active=events=>events.some(s=>s.state==='Active');
export const near=(r,limit)=>r.gap==null?'Too new':Math.abs(r.gap)<=limit?'Near':Math.abs(r.gap)<=15 && r.previousGap!=null && Math.abs(r.gap)<Math.abs(r.previousGap)?'Approaching':'';
export const labels=r=>[
  r.trend ? tag('8 '+(r.trend>0?'above':'below')+' 21',color(r.trend)) : '',
  r.gap!=null ? tag((r.gap>=0?'Above':'Below')+' 200w',color(r.gap)) : '',
  active(r.bull)?tag('RSI ↑','pos'):'',active(r.bear)?tag('RSI ↓','neg'):'',
  r.daily.stage!=='Outside'?tag(r.daily.stage):'',
].join('');
export const score=r=>(r.trend||0)+Math.sign(r.gap||0)+Number(active(r.bull))-Number(active(r.bear))+Math.sign(r.group?.move||0);
const datePrice=e=>e?`${e.date} · ${money(e.price)}`:'None in history';
const changes=(r,e)=>e?move((r.price/e.price-1)*100):'';
const trend=r=>r.trend==null?'No data':r.trend>0?'Above':r.trend<0?'Below':'Equal';
export const card=(r,body,tone=0,action='detail')=>`<button class="card ${tone>0?'positive':tone<0?'negative':''}" data-action="${action}" data-value="${r.symbol}">
  <span class="space"><b>${r.symbol}</b>${money(r.price)} ${move(r.dailyChange)}</span>
  <small class="clamp">${escape(r.name)}</small>${body}</button>`;

function nine(r,z,funds) {
  const cross=r.shortEvents.at(-1);
  const details=z?.earnings?.next||r.earnings;
  const additions=funds?.flatMap(f=>f.additions.filter(t=>t.symbol===r.symbol && (!f.house||t.date>=new Date(Date.parse(r.date)-183*86400000).toISOString().slice(0,10)))
    .map(t=>link(t.url,`${f.name} · ${t.type} · ${t.date}`)));
  const coverage=funds?.filter(f=>!f.error).length||0;
  const put=z?.put;
  const result=(n,yes)=>n==null?'No data':yes?'Yes':'No';
  const divergence=(heading,list,kind)=>{
    const latest=list.at(-1);
    return [heading,latest?.state||'None',active(list)?kind:0,
      (latest?pairText(latest)+' Confirmed '+latest.date+'. ':'No qualifying pair in two years. ')+
      'Confirmation takes five sessions. Divergences can fail repeatedly in a strong trend.','rsi'];
  };
  return [
    ['Bullish 8 / 21',result(r.trend,r.trend>0),r.trend>0?1:0,'A faster average above the slower one reflects recent strength. Last cross · '+datePrice(cross)+'. Crossovers can arrive late.','fast'],
    ['Bearish 8 / 21',result(r.trend,r.trend<0),r.trend<0?-1:0,'The faster average below the slower one suggests fading momentum. Last cross · '+datePrice(cross)+'. Price can rebound quickly.','fast'],
    ['Next earnings',r.fund?'Fund':details?.date||'No data',0,r.fund?'Funds have no company earnings date.':details?
      `${details.time} · ${details.status}. ${z?.move?`At-the-money straddle ±${z.move.pct.toFixed(1)}% · ${money(z.move.low)} to ${money(z.move.high)}.`:z?.moveReason||'Checking option prices…'} The move has no direction.`:'No verified upcoming date.','event'],
    divergence('Bullish divergence',r.bull,1),divergence('Bearish divergence',r.bear,-1),
    ['Large investors',!funds?'Checking…':additions.length?additions.length+' disclosures':coverage<6?'No data':'No mapped additions',0,
      (additions?.join(' · ')||'No mapped purchases in the sources checked.')+` ${coverage}/6 sources available. Two reported quarters or six months of spouse purchases. CUSIP mapping is partial. Filing dates can lag trades by weeks.`,'filings'],
    ['200-week EMA',r.gap==null?'Too new':pct(r.gap),Math.sign(r.gap||0),
      r.gap==null?'Fewer than 200 weeks of data.':`The closing price is ${Math.abs(r.gap).toFixed(2)}% ${r.gap>=0?'above':'below'} ${money(r.weekBars.at(-1)[5])}. A weak company can fall through this level and never recover.`,'long'],
    ['Peer group · 30d',r.group?pct(r.group.move):'No data',Math.sign(r.group?.move||0),r.group?
      `${r.group.name} · equal-weight average of ${r.group.peers.join(', ')}. ${r.symbol} moved ${pct(r.group.own)} over the same period.`:'Fewer than four comparable peers with aligned closes.','group'],
    ['Cash-secured put',!z?'Checking…':put?.skip||put?.reason?.startsWith('Skip')?'Skip':put?.strike?money(put.strike):'No data',0,
      put?.strike?`${put.expiry} · ${money(put.income)} premium per contract against ${money(put.cash)} in cash. Maximum loss ${money(put.maxLoss)}. Early assignment is possible.`:escape(put?.reason||'Checking a monthly expiry, liquidity, past declines and model probability.'),'put'],
  ];
}

export function detail(r,state,z,funds) {
  const {tab,frame,bias,period,focus,nearLimit}=state;
  const mode=tab==='stages'?frame:tab==='ema' && bias==='down'?'below':tab==='rsi'?bias:tab;
  const isWeek=mode==='long'||mode==='weekly',isRSI=tab==='rsi';
  const periods=mode==='long'?{52:'1Y',156:'3Y',260:'5Y'}:isWeek?{13:'3M',26:'6M',52:'1Y'}:{21:'1M',63:'3M',126:'6M',252:'1Y'};
  const checks=nine(r,z,funds),check=checks[focus];
  let headline='',after='',signal;
  const stage=r[frame],long=r.weekBars.at(-1),cross=r.longEvents.at(-1);
  if (tab==='overview') {
    const bands=side=>r.levels[side].map(v=>money(v.price)+' ×'+v.touches).join(' · ')||'No repeated level';
    const metricsNow=metrics([['Support',bands('support')],['Resistance',bands('resistance')],['RSI · 14',r.series.at(-1)[7]?.toFixed(1)??'—']]);
    after=`<div class="checks">${checks.map(([name,text,n],i)=>button('focus',i,`${i+1}. ${name}<b class="${color(n)}">${escape(text)}</b>`,focus===i)).join('')}</div>
      <p class="explain"><strong>${check[0]}</strong> · ${check[3]}</p>
      ${metricsNow}
      <details><summary>Volatility and position size</summary>
        ${metrics([['14-day ATR',money(r.atr)],['Volume / 20d',r.relativeVolume?.toFixed(2)+'×'],['From 1-year high',pct(r.drawdown)]])}
        <p>Enter a hypothetical loss budget and exit price below the close to see how many whole shares fit. A gap can exceed that budget.</p>
        <div class="line"><label>Budget $ <input type="number" id="budget" min="0" value="100"></label>
        <label>Exit $ <input type="number" id="exit" min="0" step=".01" value="${r.levels.support[0]?.price.toFixed(2)||''}"></label></div>
        <output id="size"></output>
      </details>`;
  } else if (tab==='stages') {
    const hist=stage.history.slice(-10).reverse();
    headline=`<p>${tag(stage.stage)} ${stage.entered||''} · Level ${money(stage.level)} · ${move(stage.distance)}</p>`;
    const s=r.stats;
    after=`<h3>Stage history</h3>${table(['Date','Stage','Close','Level'],hist.map(e=>[e.date,e.stage,money(e.price),money(e.level)]))}
      <details open><summary>Daily confirmation replay · ${s.testing?'Testing':'Historical sample'}</summary>
        <p>Positive close-to-close returns after 20 sessions · ${rate(s.wins,s.count)}. Mean return ${pct(s.average)}. Older half ${rate(s.older.wins,s.older.count)}, newer half ${rate(s.newer.wins,s.newer.count)}.</p>
        <p>Up to ten years of price history. Overlapping observations, no fees or dividends. Samples below 50 are exploratory.</p></details>`;
  } else if (tab==='ema') {
    const e=lastCross(r,bias==='down');
    headline=`<h3 class="${color(r.trend)}">8 EMA ${trend(r).toLowerCase()} 21 EMA</h3>
      <p>Last cross ${bias==='down'?'below':e?.side||''} · ${datePrice(e)} ${changes(r,e)} ${e&&e.i<r.series.length-period?'· Outside this window':''}</p>`;
  } else if (isRSI) {
    const signals=r[bias];
    signal=signals.find(s=>s.date===state.highlight)||signals.at(-1);
    headline=signal?`<p>${tag(signal.state)} ${pairText(signal)} · Confirmed ${signal.date}</p>`:'<p>No matching signals.</p>';
    after=`<h3>Past signals</h3><div class="quick">${signals.map(s=>button('highlight',s.date,s.date+' · '+pct(bias==='bear'?s.drop:s.since),s===signal)).join('')}</div>`;
    if(bias==='bear') {
      const {hits,total,baseline,samples}=r.compare;
      after+=`<p>10% declines within 30 sessions · ${rate(hits,total)} after a signal, compared with ${rate(baseline,samples)} across all eligible start dates.</p>
        <small>${total<50?'Small sample. ':''}${total && hits/total<=baseline/samples?'No higher observed rate after signals. ':''}The signal measurement stops at invalidation. Overlapping windows are not independent.</small>`;
    }
  } else if (tab==='long') {
    headline=r.gap==null?'Too new for 200 weeks.':`<h3 class="${color(r.gap)}">${Math.abs(r.gap).toFixed(2)}% ${r.gap>=0?'above':'below'} the 200-week EMA ${tag(near(r,nearLimit))}</h3>
      <p>EMA ${money(long[5])} · Last touch ${r.touch||'—'} · Last cross ${datePrice(cross)}</p>`;
  }
  const showFast=['overview','ema'].includes(tab);
  return `<div class="space"><h2>${r.symbol} <span class="company">${escape(r.name)}</span></h2>
      <div class="titleprice"><b class="number">${money(r.price)}</b> ${move(r.dailyChange)}</div></div>
    ${headline}
    <div class="space"><div class="legend">
    ${showFast?`<span class="pos">8 EMA ${money(r.series.at(-1)[5])}</span><span class="neg">21 EMA ${money(r.series.at(-1)[6])}</span>`:''}
    ${['overview','long'].includes(tab)?'<span class="warn">200w EMA</span>':''}
    ${tab==='overview'||isRSI?'<span style="color:var(--purple)">RSI 14</span>':''}
    ${tab==='stages'?'<span class="warn">Watch level</span>':''}
    </div><div class="tabs">${group('period',periods,period)}</div></div>
    ${chart(r,{mode,signal,period,focus:check?.[4],level:tab==='stages'?stage.level:null,put:tab==='overview'?z?.put?.strike:null})}
    <small>${isWeek?'Weekly':'Daily'} candles · ${r.date} ${!r.weekClosed && (tab==='long'||tab==='overview')?'· Latest week in progress':''} · ${link('https://finance.yahoo.com/quote/'+r.symbol.replace('.','-')+'/history/','Prices')}</small>
    ${after}`;
}

const pairText=s=>`${s.first.date} to ${s.second.date} · ${money(s.first.price)} → ${money(s.second.price)}, RSI ${s.first.rsi.toFixed(1)} → ${s.second.rsi.toFixed(1)}`;
export function signalCard(r,state) {
  const {tab,bias,frame,nearLimit}=state;
  if (tab==='stages') {
    const t=r[frame];
    return card(r,`<p class="space">${tag(t.stage,'warn')} ${t.entered||'—'}</p>${chart(r,{mode:frame,period:60,mini:true,level:t.level})}
      <p class="space">Level ${money(t.level)} ${move(t.distance)}</p>
      <small>Daily replay · ${rate(r.stats.wins,r.stats.count)} ${r.stats.testing?'· Testing':''}</small>`);
  }
  if (tab==='ema') {
    const down=bias==='down',e=lastCross(r,down);
    return card(r,`<p>${tag(trend(r),color(r.trend))}</p>
      ${chart(r,{mode:down?'below':'ema',period:down&&e?Math.max(22,r.series.length-e.i+3):22,mini:true})}
      ${down?'':`<small>8 · ${money(r.series.at(-1)[5])} / 21 · ${money(r.series.at(-1)[6])}</small>`}
      <small>${datePrice(e)} ${changes(r,e)}</small>`,r.trend);
  }
  if (tab==='long') {
    return card(r,`<p class="space"><b class="number ${color(r.gap)}">${r.gap==null?'Too new':pct(r.gap)}</b>${tag(near(r,nearLimit)||'200w')}</p>
      ${chart(r,{mode:'long',period:52,mini:true})}
      <small>Touch · ${r.touch||'—'}</small><small>Cross · ${datePrice(r.longEvents.at(-1))}</small>`,r.gap);
  }
  const events=r[bias],s=state.sort==='drop'?[...events].sort((a,b)=>a.drop-b.drop)[0]:events.at(-1);
  return card(r,`<p class="space">${tag(s.state,s.state==='Active'?'warn':'')} <b class="number ${color(s.drop??s.since)}">${pct(s.drop??s.since)}</b></p>
    ${chart(r,{mode:bias,period:60,mini:true,signal:s})}
    <small>${pairText(s)}</small><small>${bias==='bear'?'10% declines · '+rate(r.compare.hits,r.compare.total):'Change since confirmation · '+s.date}</small>`);
}
