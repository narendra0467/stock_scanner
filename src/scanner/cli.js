import { createScanner } from './scan.js';
import { investors, managers, researchHistory } from './filings.js';

const scanner=createScanner();
try {
  const summary=await scanner.refresh();
  const views=scanner.view().rows;
  console.table(views.map(row=>({
    symbol:row.symbol,close:row.price.toFixed(2),stage:row.daily.stage,
    weekly:row.weekly.stage,signal:row.trend>0?'Above':row.trend<0?'Below':'—',
    earnings:row.earnings?.date||'—',
  })));
  if (process.argv.includes('--filings')) {
    console.table((await investors(scanner.store)).map(r=>({manager:r.name,date:r.date,coverage:r.error||r.additions.length})));
  }
  if (process.argv.includes('--history')) for (const [name,cik] of managers) {
    const history=await researchHistory(scanner.store,cik);
    console.log(name,history.count,'quarterly reports since',history.from,history.missing,'unavailable');
  }
  console.log(summary);
  if (summary.errors.length) process.exitCode=1;
} finally { scanner.store.db.close(); }
