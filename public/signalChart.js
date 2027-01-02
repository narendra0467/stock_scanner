const f=n=>n.toFixed(2);
const green='var(--green)', red='var(--red)', gold='var(--gold)';
const line=(x,y,x2,y2,c,w=1)=>`<line x1="${x}" y1="${y}" x2="${x2}" y2="${y2}" stroke="${c}" stroke-width="${w}"/>`;
const circle=(x,y,color,r=4)=>`<circle cx="${x}" cy="${y}" r="${r}" fill="var(--panel)" stroke="${color}" stroke-width="2"/>`;
const label=(x,y,t,c='var(--muted)',anchor='start')=>`<text x="${x}" y="${y}" text-anchor="${anchor}" fill="${c}">${t}</text>`;

export function chart(row,{mode='overview',period=63,mini=false,focus='',signal,level,put,marker}={}) {
  const weekly=['long','weekly','insiders'].includes(mode);
  const showRSI=['overview','bull','bear'].includes(mode);
  const size=mini?310:matchMedia('(max-width:620px)').matches?440:800;
  const height=mini?130:(size<500?315:325);
  const foot=showRSI?(mini?38:100):0;
  const right=size-(mini?4:70), base=height-foot-(mini?6:25);
  const input=weekly?row.weekBars:row.series;
  let end=input.length, start=Math.max(0,end-period);
  if (signal) {
    const first=input.findIndex(b=>b[0]===signal.first.date);
    const last=input.findIndex(b=>b[0]===(signal.lowDate||signal.date));
    if (first<start || mini) {
      end=Math.min(end,Math.max(first+period-6,last+9));
      start=Math.max(0,Math.min(first-6,end-period));
    }
  }
  const bars=input.slice(start,end);
  if (!bars.length) return '<p>No price history.</p>';
  const dates=bars.map(b=>b[0]),step=(right-8)/bars.length;
  const x=i=>8+step*(i+0.5);
  const index=d=>dates.indexOf(d);
  const paths=mode==='overview' ? [[5,green,'fast'],[6,red,'fast'],[8,gold,'long']] :
    mode==='ema' || mode==='below' ? [[5,green,'fast'],[6,red,'fast']] : mode==='long' ? [[5,gold,'long']] : [];
  const horizontal=[];
  if (mode==='overview') {
    for (const z of row.levels.support) horizontal.push([z.price,green,'levels']);
    for (const z of row.levels.resistance) horizontal.push([z.price,red,'levels']);
  }
  if (level) horizontal.push([level,gold,'stage']);
  if (put) horizontal.push([put,red,'put']);
  const vals=[...bars.flatMap(b=>[b[2],b[3],...paths.map(([k])=>b[k])]),...horizontal.map(([p])=>p)].filter(Number.isFinite);
  const low=Math.min(...vals),high=Math.max(...vals),delta=high-low||1;
  const y=p=>base-4-(p-low)*(base-18)/delta;
  const ry=v=>base+foot*(1-v/100)+3;
  const items=[];
  const width=(id,w)=>focus===id?w+1.5:w;
  if (!mini) {
    for(let i=0;i<5;i++) {
      const v=low+delta*i/4;
      items.push(line(6,y(v),right,y(v),'var(--line)'),label(right+6,y(v)+4,f(v)));
    }
    for(let i=0;i<4;i++){
      const p=Math.round((bars.length-1)*i/3);
      const txt=new Date(dates[p]+'T12:00Z').toLocaleDateString('en-US',{month:'short',...(period>260?{year:'2-digit'}:{day:'numeric'}),timeZone:'UTC'});
      items.push(label(x(p),height-5,txt,'var(--muted)',i===0?'start':i===3?'end':'middle'));
    }
  }
  if (showRSI) {
    items.push(line(6,base+2,right,base+2,'var(--line)'));
    if (!mini) for(const n of [30,70]) items.push(line(6,ry(n),right,ry(n),'var(--line)'),label(right+5,ry(n)+4,'RSI '+n));
  }
  for(const [p,color,id] of horizontal) {
    items.push(`<g opacity="${id==='levels' && focus!=='levels'?0.42:1}">${line(6,y(p),right,y(p),color,width(id,1.35))}</g>`);
    if (id==='put' && !mini) items.push(label(12,y(p)-5,'Put $'+f(p),red));
  }
  bars.forEach((b,i)=>{
    const color=b[4]>=b[1]?'var(--up)':'var(--down)',w=Math.max(0.6,step*.65);
    items.push(line(x(i),y(b[3]),x(i),y(b[2]),color,0.9),
      `<rect x="${x(i)-w/2}" y="${y(Math.max(b[1],b[4]))}" width="${w}" height="${Math.max(1,Math.abs(y(b[1])-y(b[4])))}" fill="${color}"/>`);
  });
  function path(k,toY,color,w) {
    const points=bars.map((b,i)=>b[k]==null?'':`${x(i)},${toY(b[k])}`).join(' ');
    items.push(`<polyline points="${points}" fill="none" stroke="${color}" stroke-width="${w}" stroke-linejoin="round"/>`);
  }
  for(const [k,color,id] of paths) path(k,y,color,width(id,mini?1.6:2.25));
  if (showRSI) path(7,ry,'var(--purple)',width('rsi',mini?1.3:2));
  const events=mode==='long'?row.longEvents:paths.length?row.shortEvents:[];
  for (const e of mode==='overview'?events.slice(-1):events) {
    const i=index(e.date);
    if (i<0) continue;
    if (mode==='below' && e.side==='below') {
      const top=y(bars[i][2])-4;
      items.push(`<path d="M${x(i)} ${top}l-5 -9h10Z" fill="${red}"/><line x1="${x(i)}" x2="${x(i)}" y1="${top}" y2="${base}" stroke="${red}" opacity=".55" stroke-dasharray="3 4"/>`);
    } else items.push(circle(x(i),y(bars[i][5]),e.side==='above'?green:red,mini?3:4));
  }
  if (mode==='long' && index(row.touch)>=0) {
    const i=index(row.touch);
    items.push(`<circle cx="${x(i)}" cy="${y(bars[i][5])}" r="3" fill="${gold}"/>`);
  }
  if (marker) {
    const i=dates.findIndex(d=>d>=marker);
    if (i>=0 && marker>=dates[0]) items.push(circle(x(i),y(bars[i][4]),gold,6));
  }
  if (showRSI) for (const s of signal?[signal]:[row.bull.at(-1),row.bear.at(-1)].filter(Boolean)) {
    const a=s.first,b=s.second, bearish=s.drop!=null;
    if ([a.date,b.date,a.rsiDate,b.rsiDate].some(d=>index(d)<0)) continue;
    items.push(line(x(index(a.date)),y(a.price),x(index(b.date)),y(b.price),bearish?green:red,width('rsi',2.4)),
      line(x(index(a.rsiDate)),ry(a.rsi),x(index(b.rsiDate)),ry(b.rsi),bearish?red:green,width('rsi',2.4)));
    if (bearish && s.drop<0 && index(s.lowDate)>=0 && mode==='bear') {
      const x0=x(index(s.date)),x1=x(index(s.lowDate));
      items.push(`<rect x="${x0}" y="${y(s.price)}" width="${x1-x0}" height="${y(s.low)-y(s.price)}" fill="${red}" opacity=".16"/>`);
      if (!mini) items.push(label(x1,y(s.low)-3,s.drop.toFixed(1)+'%',red,'end'));
    }
  }
  if (!mini) {
    const last=bars.at(-1)[4],top=y(last);
    items.push(`<rect x="${right}" y="${top-10}" width="69" height="20" rx="4" fill="var(--accent)"/>`,label(right+5,top+4,f(last),'white'));
  }
  const svg=`<svg class="candles" role="img" aria-label="${row.symbol} ${weekly?'weekly':'daily'} prices from ${dates[0]} to ${dates.at(-1)}"
    viewBox="0 0 ${size} ${height}" ${mini?'':`tabindex="0" data-symbol="${row.symbol}" data-week="${weekly}" data-from="${start}" data-end="${end}" data-step="${step}"`}>
    ${items.join('')}</svg>`;
  return mini?svg:`<div class="plot">${svg}<output>${readout(bars.at(-1),weekly)}</output></div>`;
}

function readout(b,weekly) {
  return `${b[0]} · O ${f(b[1])}  H ${f(b[2])}  L ${f(b[3])}  C ${f(b[4])}${!weekly && b[7]!=null?' · RSI '+b[7].toFixed(1):''}`;
}

export function chartEvents(container,lookup) {
  function inspect(event) {
    const svg=event.target.closest?.('svg[data-step]');
    if (!svg) return;
    const {symbol,week,from,end,step}=svg.dataset;
    const series=lookup(symbol)?.[week==='true'?'weekBars':'series'];
    if (!series) return;
    const box=svg.getBoundingClientRect();
    let i=+from+Math.floor(((event.clientX-box.left)*svg.viewBox.baseVal.width/box.width-8)/+step);
    if(event.type==='keydown') {
      if (!['ArrowRight','ArrowLeft'].includes(event.key)) return;
      event.preventDefault();
      i=+(svg.dataset.cursor??(+end-1))+(event.key==='ArrowLeft'?-1:1);
    }
    i=Math.max(+from,Math.min(+end-1,i));
    svg.dataset.cursor=i;
    svg.nextElementSibling.textContent=readout(series[i],week==='true');
  }
  for (const type of ['pointermove','pointerdown','keydown']) container.addEventListener(type,inspect);
}
