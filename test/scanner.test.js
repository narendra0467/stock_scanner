import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync,rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { ema,crosses,weekly,stages,replay,levels,divergences,dropComparison,shift } from '../src/scanner/signals.js';
import { alertChanges } from '../src/scanner/scan.js';
import { openStore } from '../src/scanner/store.js';
import { compose, deliver, enable } from '../src/scanner/alerts.js';
import { nextSession,tradingDays,isMonthly,weekComplete } from '../src/scanner/calendar.js';
import { eventExpiry,expected,implied,monthlyExpiry,putScreen } from '../src/scanner/options.js';
import { parseCalendar,reactions,reportDate } from '../src/scanner/events.js';
import { clusterBuys,holdings,housePurchases,insiderTrades,positionHistory } from '../src/scanner/filings.js';

const bars=(n,price=100,first='2025-01-01')=>Array.from({length:n},(_,i)=>({
  date:shift(first,i),open:price,high:price+1,low:price-1,close:price,volume:10,
}));
const barsFor=values=>bars(values.length).map((b,i)=>({...b,close:values[i]}));
const setup=(...end)=>stages(barsFor([...Array(49).fill(100),...end]));
test('EMA starts at simple mean and a tie does not generate a crossover',()=>{
  assert.deepEqual(ema([1,2,3,4],3),[null,null,2,3]);
  assert.deepEqual(crosses(bars(5),[0,1,2,2,1],[null,2,2,1,2]).map(e=>e.side),['above','below']);
});
test('weekly candles keep the first open and last close across New Year',()=>{
  const sample=bars(4,100,'2025-12-29');
  sample[1].high=120;sample[2].low=80;sample[3].close=98;
  assert.deepEqual(weekly(sample.concat(bars(1,90,'2026-01-05')))[0],
    {date:'2026-01-01',open:100,close:98,volume:40,high:120,low:80});
});
test('watch thresholds, frozen high and consecutive closes are strict',()=>{
  assert.equal(setup(96.99).stage,'Outside');
  assert.equal(setup(97,92).stage,'Watch');
  assert.equal(setup(97,91.99).stage,'Outside');
  assert.equal(setup(97,100,101).stage,'Triggered');
  assert.equal(setup(97,101,100).stage,'Outside');
  const event=setup(97,101,102);
  assert.equal(event.level,100);
  assert.deepEqual(event.history.map(e=>e.stage),['Watch','Triggered','Confirmed']);
});
test('follow-through fails on bar five and ages out on bar six',()=>{
  assert.equal(setup(97,101,103,101,102,101,99).history.at(-1).reason,'Breakout failed');
  assert.equal(setup(97,101,103,101,102,101,103,103).history.at(-1).reason,'Follow-through complete');
});
test('replay excludes signals without a full 20-session forward window',()=>{
  const sample=bars(21);sample[20].close=115;
  const stats=replay(sample,[{stage:'Confirmed',i:0,date:sample[0].date,price:100},{stage:'Confirmed',i:1}]);
  assert.equal(stats.count,1);assert.equal(stats.wins,1);assert.ok(stats.testing);
  assert.ok(Math.abs(stats.average-15)<1e-8);
});
test('support and resistance require two distinct fully confirmed pivots',()=>{
  const sample=bars(24);
  sample[6].low=90;sample[18].low=91;sample[7].high=110;sample[17].high=111;
  assert.equal(levels(sample.slice(0,23)).support.length,0);
  assert.equal(levels(sample).support[0].price,90.5);
  assert.equal(levels(sample).resistance[0].price,110.5);
});
function divergenceFixture(bear,n=24) {
  const sample=bars(n),rsi=Array(n).fill(50);
  rsi[6]=bear?75:30;rsi[18]=bear?65:35;
  sample[6][bear?'high':'low']=bear?110:90;
  sample[18][bear?'high':'low']=bear?115:85;
  return {sample,rsi,run:()=>divergences(sample,rsi,bear)};
}
test('bullish divergence waits five sessions, expires after ten, and can fail',()=>{
  assert.equal(divergenceFixture(false,23).run().length,0);
  assert.equal(divergenceFixture(false,33).run()[0].state,'Active');
  const f=divergenceFixture(false,34);
  assert.equal(f.run()[0].state,'Earlier');
  f.sample[30].close=84;
  assert.equal(f.run()[0].state,'Failed');
});
test('bearish divergence respects line crossings, confirmation and the full sample horizon',()=>{
  const f=divergenceFixture(true,54);
  f.sample[25].close=85;
  const signal=f.run()[0];
  assert.equal(signal.date,f.sample[23].date);
  assert.equal(signal.low,85);
  assert.deepEqual(dropComparison(f.sample,[signal]),{hits:1,total:1,baseline:24,samples:24});
  f.sample[24].close=116;
  assert.equal(f.run()[0].state,'Failed');
  assert.equal(f.run()[0].drop,0);
  f.rsi[12]=73;
  assert.equal(f.run().length,0);
});
test('exchange closures, observed Friday expiry and trading days',()=>{
  assert.equal(nextSession('2026-12-24'),'2026-12-28');
  assert.equal(weekComplete('2026-12-24'),true);
  assert.equal(isMonthly('2025-04-17'),true);
  assert.equal(isMonthly('2025-04-18'),false);
  assert.equal(monthlyExpiry('2027-01-01',['2027-01-08','2027-01-15']),'2027-01-15');
  assert.equal(tradingDays('2026-12-31','2027-01-15'),10);
});
test('earnings date and release time choose different expiries',()=>{
  const date='2027-01-08',dates=[date,'2027-01-15'];
  assert.equal(eventExpiry({date,time:'Before open'},dates),date);
  assert.equal(eventExpiry({date,time:'After close'},dates),'2027-01-15');
  assert.equal(eventExpiry({date,time:'After close'},['2027-01-22']),null);
  assert.equal(eventExpiry({date,time:'Time unknown'},dates),null);
  assert.equal(reportDate({earningsTimestampStart:new Date('2027-01-08T14:45Z')},date).time,'Time unknown');
});
test('calendar preserves estimates and actual close-to-close windows',()=>{
  const calendar=parseCalendar('01/08/2027 Q1 2027 Before Market Fri UNCONFIRMED Historical Earnings Dates (1 Year) 10/09/2026 Q4 2026 After Market Fri CONFIRMED');
  assert.equal(calendar.next.status,'UNCONFIRMED');
  const reaction=reactions(calendar.history,[['2026-10-09',0,0,0,100],['2026-10-12',0,0,0,112]])[0];
  assert.equal(reaction.end,'2026-10-12');
  assert.equal(Math.round(reaction.pct),12);
  assert.equal(reactions(calendar.history,[])[0].pct,null);
});
const contract={strike:100,contractSize:'REGULAR',bid:1,ask:3};
test('expected move needs the same strike and usable quotes on both sides',()=>{
  const chain={expirationDate:'2027-01-15',calls:[contract],puts:[{...contract,bid:2,ask:4}]};
  assert.equal(expected(100,chain).pct,5);
  chain.puts[0].strike=95;
  assert.equal(expected(100,chain),null);
  assert.equal(implied(90,100,1,20),null);
});
function putInput() {
  const expiry='2027-01-15';
  return {today:'2027-01-01',date:'2026-12-31',spot:100,expiry,closes:Array(500).fill(100),earnings:{date:'2027-01-20'},
    chain:{expirationDate:expiry,puts:[89,90,91].map(strike=>({...contract,strike,openInterest:strike===91?99:110,
      lastTradeDate:'2026-12-31T20:45Z',lastPrice:0.12,bid:0.09,ask:0.11}))}};
}
test('put screen chooses highest liquid passing strike and accounts for contract risk',()=>{
  const data=putInput(),result=putScreen(data);
  assert.ok(Math.abs(implied(100,90,0.12,14).probability-0.94908)<0.00001);
  assert.equal(result.strike,89);assert.ok(result.probability>=0.95);
  assert.equal(result.maxLoss,8888);assert.equal(result.samples,490);
  const intraday=putScreen({...data,open:true});
  assert.equal(intraday.basis,'Bid/ask midpoint');
  assert.equal(intraday.strike,90);
  assert.match(putScreen({...data,earnings:null}).reason,/earnings/);
  assert.match(putScreen({...data,earnings:{date:data.expiry}}).reason,/Skip/);
  assert.equal(putScreen({...data,fund:true,earnings:null}).strike,89);
});
test('stale puts, thin premium and repeated downside are handled explicitly',()=>{
  const data=putInput();
  for(const o of data.chain.puts)o.lastPrice=0.05;
  assert.ok(putScreen(data).skip);
  const falling=data.closes.map((_,i)=>i%20<10?100:75);
  assert.equal(putScreen({...data,closes:falling}).strike,undefined);
  for(const o of data.chain.puts)o.lastTradeDate='2026-12-30T21:00Z';
  assert.match(putScreen(data).reason,/latest session/);
});
test('13F lots combine by CUSIP and security type',()=>{
  const entry=type=>`<infoTable><cusip>037833100</cusip><nameOfIssuer>Apple</nameOfIssuer><value>50</value>${type}<shrsOrPrnAmt><sshPrnamtType>SH</sshPrnamtType><sshPrnamt>5</sshPrnamt></shrsOrPrnAmt></infoTable>`;
  const rows=holdings('<informationTable>'+entry('')+entry('')+entry('<putCall>Call</putCall>')+'</informationTable>');
  assert.equal(rows.length,2);assert.equal(rows[0].shares,10);assert.equal(rows[0].symbol,'AAPL');
});
test('position history respects splits, gaps and the start of the current position',()=>{
  const reports=['2025-06-30','2025-03-31','2024-12-31'].map((date,i)=>({date,rows:i===2?[]:[{id:'A',shares:i===0?20:10}]}));
  const prices=[...bars(90,100),...bars(91,150,'2025-04-01')];
  const result=positionHistory('A',reports,prices,[{date:'2025-04-03',ratio:2}]);
  assert.equal(result.first,'2025-03-31');assert.equal(result.average,100);
  reports[1].rows=null;
  assert.equal(positionHistory('A',reports,prices,[]).average,null);
});
test('House extraction uses the reported spouse purchase range and excludes sales',()=>{
  const rows=housePurchases('SP Test (ABC) [ST] P 1/1/26 1/2/26 $1,000 - $5,000 SP Other (ABC) [ST] S 1/1/26 1/2/26 $1 - $2','source','2026-01-02');
  assert.equal(rows.length,1);assert.equal(rows[0].amount,3000);assert.equal(rows[0].date,'2026-01-01');
});
test('Form 4 excludes plans, gifts, and former directors, and aggregates by person and window',()=>{
  const xml='<ownershipDocument><documentType>4</documentType><issuer><issuerTradingSymbol>ABC</issuerTradingSymbol></issuer><reportingOwner><reportingOwnerId><rptOwnerName>A</rptOwnerName></reportingOwnerId><reportingOwnerRelationship><isDirector>1</isDirector><officerTitle>Director A</officerTitle></reportingOwnerRelationship></reportingOwner><nonDerivativeTable><nonDerivativeTransaction><transactionDate><value>2026-01-01</value></transactionDate><transactionCoding><transactionCode>P</transactionCode></transactionCoding><transactionAmounts><transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode><transactionShares><value>3000</value></transactionShares><transactionPricePerShare><value>100</value></transactionPricePerShare></transactionAmounts></nonDerivativeTransaction></nonDerivativeTable></ownershipDocument>';
  const [trade]=insiderTrades(xml,{url:'first'});
  assert.equal(trade.amount,300000);
  for(const excluded of [xml.replace('>P<','>G<'),xml.replace('Director A','Former Director'),xml.replace('Director A','10b5-1')]) assert.deepEqual(insiderTrades(excluded,{}),[]);
  assert.equal(clusterBuys([trade,{...trade,date:'2026-01-14'}])[0].amount,600000);
  assert.equal(clusterBuys([trade,{...trade,date:'2026-01-15'},{...trade,name:'Other'}]).length,0);
});
test('stage changes replay missed sessions but never resend a baseline',()=>{
  const daily=setup(97,101,102);
  const row={daily,weekly:{history:[]},weekBars:[],shortEvents:[],longEvents:[],bull:[],bear:[],date:daily.entered};
  assert.deepEqual(alertChanges(null,row,5),[]);
  assert.equal(alertChanges({...row,date:daily.history[0].date},row,5).length,2);
  assert.deepEqual(alertChanges(row,row,5),[]);
});
test('SQLite updates prices atomically, deduplicates alerts, records stages and backs up',async()=>{
  const dir=mkdtempSync(join(tmpdir(),'scanner-test-'));
  const store=openStore(dir);
  try {
    store.merge('TEST',bars(4),true);store.merge('TEST',bars(5,110));
    assert.equal(store.prices('TEST').length,5);assert.equal(store.prices('TEST')[0].close,110);
    const row={symbol:'TEST',daily:setup(97,101,102),weekly:{history:[]}};
    store.save(row);store.save(row);
    assert.equal(store.db.prepare('SELECT COUNT(*) AS n FROM stages').get().n,3);
    assert.ok(store.record('id','message'));assert.ok(!store.record('id','message'));
    await store.backup('2026-01-01');
    await store.backup('2026-01-01');
  } finally {store.db.close();rmSync(dir,{recursive:true,force:true});}
});
test('earnings alerts sort soonest first, label proxies and stay quiet otherwise',async()=>{
  const scanner={symbols:()=>['AAA','BBB','CCC'],stock:s=>({earnings:{date:{AAA:'2027-01-06',BBB:'2027-01-05',CCC:'2027-02-15'}[s],time:'After close',status:'Estimated'}}),
    options:async()=>({earnings:{previous:[{pct:1.5,source:'8-K'}]},move:{pct:2.7}})};
  const text=await compose(scanner,'2027-01-04',[]);
  assert.ok(text.indexOf('BBB')<text.indexOf('AAA'));
  assert.match(text,/1\.5%\*/);assert.doesNotMatch(text,/CCC/);
  assert.equal(await compose(scanner,'2027-01-10',[]),'');
  assert.match(await compose(scanner,'2027-01-10',['Jan · CCC · Earnings date moved']),/CCC/);
});
test('email requires opt-in, skips prior alerts and sends only once a day',async()=>{
  const dir=mkdtempSync(join(tmpdir(),'scanner-test-'));
  const store=openStore(dir),scanner={store,symbols:()=>[]},messages=[];
  const send=async text=>messages.push(text);
  const env=process.env;
  try {
    process.env={...env,RENDER:'',MOVERS_GMAIL:'test@gmail.com',MOVERS_APP_PASSWORD:'dummy'};
    store.record('1','Old · Watch → Triggered');
    await deliver(scanner,'2027-01-04',send);
    enable(store,true);
    store.record('2','New · Watch → Triggered');
    await deliver(scanner,'2027-01-04',send);
    await deliver(scanner,'2027-01-04',send);
    assert.equal(messages.length,1);assert.doesNotMatch(messages[0],/Old/);
    enable(store,false);
    assert.equal(store.get('email'),null);
  } finally {process.env=env;store.db.close();rmSync(dir,{recursive:true,force:true});}
});
