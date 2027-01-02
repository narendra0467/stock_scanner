// Run on an isolated SQLite copy. Never interact with the owner's alerts or list.
import { chromium } from 'playwright';
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, mkdirSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { DatabaseSync, backup } from 'node:sqlite';
import assert from 'node:assert/strict';
import { setTimeout as delay } from 'node:timers/promises';

const folder=mkdtempSync(join(tmpdir(),'stock-scanner-test-'));
const output=process.env.SCREENSHOTS;
if(output) mkdirSync(output,{recursive:true});
const port=process.env.TEST_PORT||'55203';
const url='http://127.0.0.1:'+port;
if(existsSync('.scanner/scanner.db')) {
  const source=new DatabaseSync('.scanner/scanner.db',{readOnly:true});
  await backup(source,join(folder,'scanner.db'));
  source.close();
}
const env={...process.env,SCANNER_DIR:folder,HOST:'127.0.0.1',PORT:port,SCANNER_DISABLE_SCHEDULE:'1'};
delete env.SEC_USER_AGENT;
delete env.MOVERS_APP_PASSWORD;
delete env.MOVERS_GMAIL;
delete env.SCANNER_EMAIL;
const server=spawn(process.execPath,['server.js'],{env,stdio:'inherit',windowsHide:true});
let browser;
try {
  for(let i=0;i<60;i++) {
    try {if((await fetch(url)).ok)break;} catch {}
    await delay(300);
  }
  browser=await chromium.launch({channel:process.env.BROWSER_CHANNEL||undefined,headless:true});
  const errors=[];
  const page=await browser.newPage();
  await page.route('https://**',route=>route.abort());
  page.on('pageerror',e=>{errors.push(e.message);console.error(e.message);});
  page.setDefaultTimeout(15000);
  const loc=s=>page.locator(s);
  const click=async (id,value)=>loc(`[data-action="${id}"]${value==null?'':`[data-value="${value}"]`}`).first().click();
  await page.goto(url);
  await loc('a[href="/scanner"]').click();
  await page.waitForSelector('.checks button, #issues:not(:empty)',{state:'attached',timeout:120000});
  if (!await loc('.checks button').count()) throw Error(await loc('#issues').textContent());
  for (const [width,height] of [[1366,950],[390,844]]) {
    const phone=width<500;
    await page.setViewportSize({width,height});
    const snap=async name=>{
      if(name==='stock') await loc('.detail').evaluate(el=>el.scrollIntoView());
      else await page.evaluate(()=>window.scrollTo(0,0));
      await delay(200);
      const w=await page.evaluate(()=>document.documentElement.scrollWidth);
      assert.ok(w<=width+1,`${name} overflows to ${w} at ${width}`);
      if(output) await page.screenshot({path:join(output,name+'-'+width+'.png')});
    };
    for(const tab of ['overview','stages','ema','rsi','long','earnings','puts','filings','activity']) {
      await click('tab',tab);
      await loc(`#views [data-value="${tab}"][aria-pressed=true]`).waitFor();
      await delay(300);
      if(tab==='overview'){
        await snap(tab);
        await click('pick','AAPL');
        await loc('#detail-body svg').waitFor();
        assert.equal(await loc('.checks button').count(),9);
        if (phone) await snap('stock');
        for(let i=0;i<9;i++)await click('focus',i);
        await click('period',126);
        await click('next');await click('prev');
        if(phone)await click('back');
        for(const k of ['good','warnings','even','all'])await click('filter',k);
        await loc('#search').fill('MSFT');
        assert.equal(await loc('.list button').count(),1);
        await loc('#search').fill('');
        await loc('#edit').click();await loc('#reset').click();await loc('#undo').click();await loc('#cancel').click();
      } else if(['stages','ema','rsi','long'].includes(tab)){
        await snap(tab);
        if(tab==='stages'){
          for(const k of ['Watch','Triggered','Confirmed','all']) {
            await click('filter',k);
            assert.equal(await loc('#content .card').count(),Number(await loc(`[data-value="${k}"] strong`).first().textContent()));
          }
          await click('frame','weekly');
        }
        if(tab==='ema') await click('bias','down');
        if(tab==='rsi') await click('bias','bear');
        if(tab==='long') {await click('filter','near');await click('filter','all');}
        if(await loc('#content .card').count()) {
          await click('detail');
          await loc('#popup svg').waitFor();
          await snap(tab+'-detail');
          await page.keyboard.press('Escape');
        }
      } else if(tab==='filings'){
        await loc('[data-action="manager"]').first().waitFor({timeout:60000});
        await snap(tab);await click('manager',1);await click('holdings','portfolio');await snap('fund');
        await click('filing','insiders');await snap('insiders');
      } else if(tab==='earnings'){
        await snap(tab);
        if(await loc('[data-action="report"]').count()){
          await click('report');await loc('#popup').waitFor();await page.keyboard.press('Escape');
        }
        await click('order','size');await snap('moves');await click('order','date');
      } else {await delay(500);await snap(tab);}
    }
  }
  await page.goto(url+'/admin');
  await loc('#run').waitFor();
  await loc('#content table').first().waitFor();
  await page.goto(url+'/#biggest-movers');
  await loc('#biggest-movers').waitFor();
  await loc('a[href="#reports"]').click();
  await loc('#ticker').waitFor();
  assert.deepEqual(errors,[]);
  console.log('Browser checks passed on both viewports.');
} finally {
  await browser?.close();
  server.kill();
  await delay(500);
  rmSync(folder,{recursive:true,force:true,maxRetries:3});
}
