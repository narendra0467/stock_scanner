import { DatabaseSync, backup } from 'node:sqlite';
import { mkdirSync, readdirSync, unlinkSync } from 'node:fs';
import { join, resolve } from 'node:path';

export function openStore(folder=resolve(process.env.SCANNER_DIR || '.scanner')) {
  mkdirSync(folder,{recursive:true});
  const db=new DatabaseSync(join(folder,'scanner.db'));
  db.exec(`PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000;
    CREATE TABLE IF NOT EXISTS prices(symbol TEXT, date TEXT, o REAL,h REAL,l REAL,c REAL,v REAL, PRIMARY KEY(symbol,date));
    CREATE TABLE IF NOT EXISTS cache(id TEXT PRIMARY KEY, at INTEGER, payload TEXT);
    CREATE TABLE IF NOT EXISTS stages(symbol TEXT, frame TEXT, date TEXT, previous TEXT, stage TEXT, level REAL, reason TEXT, PRIMARY KEY(symbol,frame,date));
    CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, started INTEGER, ended INTEGER, note TEXT);
    CREATE TABLE IF NOT EXISTS alerts(id TEXT PRIMARY KEY, at INTEGER, message TEXT);
  `);
  const read=db.prepare('SELECT at,payload FROM cache WHERE id=?');
  const write=db.prepare('INSERT OR REPLACE INTO cache VALUES(?,?,?)');
  const insert=db.prepare('INSERT OR REPLACE INTO prices VALUES(?,?,?,?,?,?,?)');
  const transition=db.prepare('INSERT OR REPLACE INTO stages VALUES(?,?,?,?,?,?,?)');
  function transaction(fn) {
    db.exec('BEGIN IMMEDIATE');
    try { fn(); db.exec('COMMIT'); } catch(error) { db.exec('ROLLBACK'); throw error; }
  }
  return {
    db,
    get(key,ttl=Infinity) {
      const row=read.get(key);
      return row && Date.now()-row.at<ttl ? JSON.parse(row.payload) : null;
    },
    put(key,data) { write.run(key,Date.now(),JSON.stringify(data)); },
    prices(symbol) {
      return db.prepare('SELECT date,o AS open,h AS high,l AS low,c AS close,v AS volume FROM prices WHERE symbol=? ORDER BY date').all(symbol);
    },
    merge(symbol,rows,reset) {
      transaction(()=>{
        if (reset) db.prepare('DELETE FROM prices WHERE symbol=?').run(symbol);
        for (const b of rows) insert.run(symbol,b.date,b.open,b.high,b.low,b.close,b.volume);
      });
    },
    save(stock) {
      transaction(()=>{
        for (const frame of ['daily','weekly']) {
          db.prepare('DELETE FROM stages WHERE symbol=? AND frame=?').run(stock.symbol,frame);
          for (const e of stock[frame].history) transition.run(stock.symbol,frame,e.date,e.from,e.stage,e.level,e.reason);
        }
        this.put('stock:'+stock.symbol,stock);
      });
    },
    start() {
      return db.prepare('INSERT INTO runs(started,note) VALUES(?,?)').run(Date.now(),'Running').lastInsertRowid;
    },
    finish(id,note) { db.prepare('UPDATE runs SET ended=?,note=? WHERE id=?').run(Date.now(),note,id); },
    runs() { return db.prepare('SELECT * FROM runs ORDER BY id DESC LIMIT 15').all(); },
    record(id,message) {
      return db.prepare('INSERT OR IGNORE INTO alerts VALUES(?,?,?)').run(id,Date.now(),message).changes>0;
    },
    async backup(day) {
      const dest=join(folder,'snapshots');
      mkdirSync(dest,{recursive:true});
      const files=()=>readdirSync(dest).filter(f=>/^\d{4}-\d\d-\d\d\.db$/.test(f)).sort();
      if (!files().includes(day+'.db')) await backup(db,join(dest,day+'.db'));
      for (const f of files().slice(0,-14)) unlinkSync(join(dest,f));
    },
  };
}
