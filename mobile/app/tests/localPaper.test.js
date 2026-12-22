const {test} = require('node:test');
const assert = require('node:assert/strict');
const {sample} = require('../desk');
const {requestSummary, readPickedFile} = require('../bridge');
const {validAccounts, marketView} = require('../localPaper');
const now = Date.now();
const updated = new Date(now).toISOString();
const row = {symbol:'ORBIT.US', quantity:2};
const a = {id:'H111', updated, cash:{US:100,HK:200}, last_run:null, pending:0,
  positions:[{...row,cost:10}], fill_count:1,
  fills:[{...row,date:updated.slice(0,10),side:'BUY',fee:1,price:10}]};

test('closing marks are optional, ordered, finite and never from future dates',()=>{
  const point={date:'2020-01-01',equity:100};
  const check=US=>validAccounts([{...a,history:{US,HK:[]}}],now);
  assert.ok(check([point]));
  assert.equal(check([point,point]),false);
  assert.equal(check([{...point,equity:Infinity}]),false);
  assert.equal(check([{...point,date:'2999-01-01'}]),false);
});

test('reject invalid and duplicate simulated records before rendering', () => {
  assert.ok(validAccounts([a],now));
  for (const data of [null,[],[null],[a,a],[{...a,cash:{US:0,HK:-1}}],
    [{...a,updated:new Date(now+1).toISOString()}],[{...a,positions:[{...row,symbol:'../',cost:2}]}],
    [{...a,fills:[{...a.fills[0],date:'2025-02-30'}]}],[{...a,fills:[]}],[{...a,positions:[null]}]]) {
    assert.equal(validAccounts(data,now),false);
  }
});

test('simulated cash is segregated and stale prices suppress market equity', () => {
  const data = sample(now);
  assert.equal(marketView(a,data,'HK',now).equity,200);
  assert.equal(marketView(a,data,'US',now).equity,100+2*108.62);
  assert.equal(marketView(a,data,'US',now+3600001).equity,null);
});

test('only a selected offline file can populate simulated details', async () => {
  const data = sample(now);
  data.watch.expires_at = new Date(now+600000).toISOString();
  for (const row of data.watch.stocks) row.expires_at = data.watch.expires_at;
  data.local_paper = [a];
  const raw = JSON.stringify(data);
  const api = await requestSummary(async () => new Response(raw),{endpoint:'https://fixture.invalid'});
  assert.equal(api.local_paper,undefined);
  let removed = false;
  const file = {size:raw.length, uri:'cache/DocumentPicker/123.json',text:async()=>raw,delete:()=>{removed=true;}};
  assert.deepEqual((await readPickedFile(file,'cache','offline.prism.json')).local_paper,[a]);
  assert.equal(removed,true);
  file.text = async () => JSON.stringify({...data,local_paper:[{}]});
  await assert.rejects(readPickedFile(file,'cache','bad.prism.json'),/snapshot/);
});

test('managed paper records require both matching identity and a paired device',async()=>{
  const data=sample(now);
  data.watch.expires_at = new Date(now+600000).toISOString();
  for (const row of data.watch.stocks) row.expires_at = data.watch.expires_at;
  const account='a'.repeat(32);
  data.paired_paper={account,records:[a]};
  const fetch=async()=>new Response(JSON.stringify(data));
  const auth={accountId:account,deviceId:'b'.repeat(32),paired:true};
  assert.deepEqual((await requestSummary(fetch,auth)).paired_paper,[a]);
  for(const invalid of [{},{...auth,accountId:auth.deviceId},{...auth,paired:false}]){
    await assert.rejects(requestSummary(fetch,invalid),/snapshot/);
  }
  const file={size:1024,uri:'cache/DocumentPicker/1.json',delete:()=>{},text:async()=>JSON.stringify(data)};
  assert.equal((await readPickedFile(file,'cache','t.prism.json')).paired_paper,undefined);
});

test('retry only temporary failures with bounded foreground backoff',()=>{
  const {retrySync,syncDue}=require('../bridge');
  let session={key:'test',syncedAt:0};
  for (const e of ['auth','clock','snapshot','denied']) assert.equal(retrySync(session,e,now),null);
  for (const [err,ms] of [['network',300000],['timeout',600000],['limited',900000],['unavailable',900000]]) {
    session=retrySync(session,err,now);
    assert.equal(syncDue(session,true,true,now+ms-1),false);
    assert.equal(syncDue(session,true,false,now+ms),false);
    assert.equal(syncDue(session,true,true,now+ms),true);
  }
});

test('validate and explain signal snapshots without guessing legacy reasons',()=>{
  const {fillExplanation}=require('../localPaper');
  const f={...a.fills[0],date:'2020-03-02'};
  const signal={date:'2020-02-28',reference:9,requested:4,rule:'ma_cross',fast:9,slow:8};
  const ok=x=>validAccounts([{...a,fills:[{...f,signal:x}]}],now);
  assert.ok(ok(signal));
  assert.match(fillExplanation({...f,signal}),/快线 9 高于 慢线 8.*仅成交 2 股/);
  assert.match(fillExplanation(f),/缺少信号/);
  for(const bad of [{fast:7},{reference:-1},{requested:0},{date:f.date},{date:'2020-02-30'},
      {rule:'text'},{rule:'low_vol_defense',weight:1.1}]) assert.equal(ok({...signal,...bad}),false);
});

test('fully exited accounts still have an offline review with actual evidence',()=>{
  const {todayBrief}=require('../today');
  const {landingTab}=require('../bridge');
  const signal={date:'2020-01-02',reference:9,requested:2,rule:'low_vol_defense',weight:0};
  const record={...a,positions:[],fills:[{...a.fills[0],side:'SELL',signal}]};
  assert.ok(validAccounts([record],now));
  const rows=todayBrief({local_paper:[record]},{positions:[],watch:[]},now,true);
  assert.equal(rows.length,1);
  assert.match(rows[0].explanation,/低波防守.*0.00%/);
  assert.equal(landingTab({paired_paper:[record]},now),0);
  assert.equal(landingTab({quotes:{stocks:[{status:'ok',expires_at:new Date(now+1000).toISOString()}]}},now),0);
});

test('market detail links each matching paper account once, including closed positions', () => {
  const {linkedAccounts} = require('../localPaper');
  const recent = {...a,positions:[],fills:[{...a.fills[0],symbol:'00700.HK'}]};
  const both = {...recent,id:'H222',positions:[{symbol:'700.HK',quantity:10,cost:1}]};
  for (const field of ['local_paper','paired_paper']) {
    const data = {[field]:[recent,both,{...a,id:'H333'}]};
    assert.deepEqual(linkedAccounts(data,'700.HK'),['H111','H222']);
    assert.deepEqual(linkedAccounts(data,'ORBIT.US'),['H333']);
    assert.deepEqual(linkedAccounts(data,'BAY.US'),[]);
  }
  assert.deepEqual(linkedAccounts({},'700.HK'),[]);
});

test('demo links an explicitly synthetic fill without populating other snapshots', () => {
  const {demoDesk} = require('../desk');
  const {linkedAccounts,fillExplanation} = require('../localPaper');
  const data = demoDesk();
  assert.ok(validAccounts(data.local_paper,Date.parse(data.generated)));
  assert.deepEqual(linkedAccounts(data,'ORBIT.US'),['H000']);
  assert.match(fillExplanation(data.local_paper[0].fills[0]), /双均线/);
  assert.equal(sample().local_paper,undefined);
});
