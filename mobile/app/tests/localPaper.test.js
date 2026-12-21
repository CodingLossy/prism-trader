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

test('closing marks are optional, ordered, finite and never from future dates',()=>{
  const point={date:'2020-01-01',equity:100};
  const check=US=>validAccounts([{...a,history:{US,HK:[]}}],now);
  assert.ok(check([point]));
  assert.equal(check([point,point]),false);
  assert.equal(check([{...point,equity:Infinity}]),false);
  assert.equal(check([{...point,date:'2999-01-01'}]),false);
});
