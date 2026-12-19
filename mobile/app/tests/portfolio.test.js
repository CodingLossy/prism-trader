const test = require('node:test');
const assert = require('node:assert/strict');
const {sample} = require('../desk');
const {paperChart} = require('../portfolio');

test('paper chart rebases both series to the preceding settlement and validates dates', () => {
  const rows = Array.from({length:6},(_,i) => ['2025-01-0'+(i+1), .1+i*.02, .2-i*.01]);
  const now = '2025-01-07T00:00:00Z';
  const view = paperChart(rows,now,5);
  assert.ok(Math.abs(view.strategy-(1.2/1.1-1)) < 1e-12);
  assert.ok(Math.abs(view.benchmark-(1.15/1.2-1)) < 1e-12);
  assert.equal(view.start,'2025-01-02');
  assert.equal(view.excess,view.strategy-view.benchmark);
  assert.equal(paperChart(rows,now,60).count,6);
  assert.equal(paperChart([['2025-01-01',0,0]],now,20).zero,70);
  for (const bad of [[...rows].reverse(),[rows[0],rows[0]],[['2025-01-09',1,1]],
    [['2025-01-01',-1,0]], [['2025-01-01',NaN,0]]]) assert.equal(paperChart(bad,now,5),null);
});
const {answer} = require('../assistant');
const {empty, change, parseBackup, bookStore, allocation, universe, studySymbol} = require('../portfolio');
const save = (symbol, target = '') => ({type:'save', symbol, shares:'2.5', cost:'10', target});

test('watch list normalizes aliases, deduplicates and reorders independently of positions', () => {
  let b = change(empty(), save('700.HK'));
  for (const symbol of ['orbit.us','00700.hk','700.HK']) b = change(b,{type:'watch', symbol});
  b = change(b,{type:'up',symbol:'700.HK'});
  assert.deepEqual(b.watch,['700.HK','ORBIT.US']);
  assert.equal(change(b,{type:'unwatch',symbol:'700.HK'}).positions.length,1);
  assert.throws(() => change(b,{type:'watch',symbol:'bad'}));
});

test('targets are per market and positions require explicit edits', () => {
  const b = change(change(empty(),save('ORBIT.US','90')),save('700.HK','100'));
  assert.throws(() => change(b,save('BAY.US','11')));
  assert.throws(() => change(b,save('00700.HK')));
  for (const shares of ['0','-1','NaN','1e8','']) assert.throws(() => change(b,{...save('BAY.US'),shares}));
  const edited = change(b,{...save('700.HK'),edit:true});
  assert.equal(edited.positions[1].target,null);
  assert.equal(change(edited,{type:'remove',symbol:'700.HK'}).positions.length,1);
});

test('quote expiry suppresses aggregate and weights only for affected market', () => {
  const data = sample(0);
  data.watch.stocks[2].symbol = '00700.HK';
  data.study.stocks['00700.HK'] = data.study.stocks['ORBIT.US'];
  let b = empty();
  for (const symbol of ['ORBIT.US','BAY.US','700.HK']) b = change(b,save(symbol));
  assert.equal(studySymbol(data,'700.HK',0),'00700.HK');
  assert.ok(!universe(data,b,0).includes('00700.HK'));
  assert.equal(allocation(b,data,'US',0).basis,50);
  data.watch.stocks[0].expires_at = new Date(1).toISOString();
  const us = allocation(b,data,'US',1);
  assert.equal(us.total,null);
  assert.equal(us.rows[1].weight,null);
  assert.equal(allocation(b,data,'HK',1).total,86.25);
  assert.equal(allocation(b,data,'HK',3600000).total,null);
  assert.deepEqual(universe(data,empty(),3600000),[]);
});

test('restore validates schema, aliases, bounds and strips unrelated fields', () => {
  const b = change(empty(),save('700.HK'));
  assert.deepEqual(parseBackup(JSON.stringify({...b, extra:true})),b);
  for (const bad of [sample(0),{...b,watch:['700.HK','00700.HK']},{...b,positions:Array(101).fill(b.positions[0])}])
    assert.throws(() => parseBackup(JSON.stringify(bad)));
  assert.throws(() => parseBackup('{'));
});

test('reopening waits for writes, separates services and surfaces storage errors', async () => {
  const map = new Map();
  const storage = {getItem:k => map.get(k) ?? null, setItem:(k,v) => map.set(k,v)};
  const b = change(empty(),save('ORBIT.US'));
  const pending = bookStore(storage,'a').save(b);
  assert.deepEqual(await bookStore(storage,'a').load(),b);
  await pending;
  assert.deepEqual(await bookStore(storage,'b').load(),empty());
  await assert.rejects(bookStore({getItem:()=>'{'} ,'a').load());
  await assert.rejects(bookStore({setItem:()=>Promise.reject(Error('full'))},'a').save(b));
  assert.deepEqual(await bookStore(storage,'a').load(),b);
});

test('announcement prompts use only fresh matching titles', () => {
  const data = sample(0);
  const q = 'ORBIT.US 公告解读';
  assert.match(answer(q,data,0),/合同金额/);
  assert.doesNotMatch(answer(q,data,0),/资本预算/);
  assert.doesNotMatch(answer(q,data,3600000),/合同金额/);
});
