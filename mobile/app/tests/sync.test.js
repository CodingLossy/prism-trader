const {test} = require('node:test');
const assert = require('node:assert/strict');
const {sample} = require('../desk');
const {requestSummary,syncReceipt} = require('../bridge');
const {advanceSession} = require('../todaySession');

const auth = {key:'key',endpoint:'https://fixture.invalid/v1/summary'};
const cursor = 'v1' + ('.' + 'a'.repeat(32)).repeat(7);
function source() {
  const data = sample(0);
  delete data.study;
  data.watch.expires_at = new Date(900000).toISOString();
  for (const row of data.watch.stocks) row.expires_at = data.watch.expires_at;
  return data;
}
function reply(data, base='v1', reuse=[], next=cursor) {
  return new Response(JSON.stringify({schema:'prism.sync.v1',base,cursor:next,reuse,data}));
}
async function start() {
  const data = await requestSummary(async (_,options)=>{
    assert.equal(options.headers['X-Prism-Sync'],'v1');
    return reply(source());
  },auth);
  return advanceSession(auth,data,1);
}

test('rebuild and validate only retained sections without extending expiry', async () => {
  const session = await start();
  const expected = source();
  expected.generated = new Date(1000).toISOString();
  expected.daily = {status:'expired'};
  const next = 'v1.'+'b'.repeat(32)+cursor.slice(35);
  const data = await requestSummary(async (_,options)=>{
    assert.equal(options.headers['X-Prism-Sync'],cursor);
    return reply({schema:expected.schema,generated:expected.generated,daily:expected.daily},
      cursor,['watch','research'],next);
  },session);
  assert.deepEqual(data,expected);
  assert.equal(syncReceipt(data).kind,'增量');
  assert.equal(syncReceipt(data).sections,'盯盘、研究同步');
  assert.deepEqual(Object.keys(syncReceipt(data)).sort(),['bytes','kind','sections']);
  assert.equal(syncReceipt(JSON.parse(JSON.stringify(data))),null);
  assert.notEqual(data.watch,session.snapshots[0].data.watch);
  assert.equal(session.snapshots[0].data.daily.status,'ok');
  assert.equal(advanceSession(session,data,2).snapshots.length,2);
});

test('version gaps, conflicts and disallowed sections fall back to one full read', async () => {
  const session = await start();
  for (const bad of [reply(source(),'v1'),reply(source(),cursor,['watch']),
    reply(source(),cursor,['paired_paper']),reply(source(),cursor,['__proto__']),
    reply(source(),cursor,['study']),reply({},cursor,[]),reply({},cursor,['daily'],cursor.replace('a','b'))]) {
    let calls = 0;
    const result = await requestSummary(async (_,options)=>{
      if (!calls++) return bad;
      assert.equal(options.headers['X-Prism-Sync'],undefined);
      return new Response(JSON.stringify(source()));
    },session);
    assert.equal(calls,2);
    assert.equal(syncReceipt(result).kind,'回退全量');
    assert.ok(syncReceipt(result).bytes > Buffer.byteLength(JSON.stringify(source())));
    assert.deepEqual(result,source());
  }
});

test('session change resets cursor and authorization failures never retry', async () => {
  const session = await start();
  for (const patch of [{key:'other'},{accountId:'other'},{deviceId:'other'},{endpoint:'other'}]) {
    let calls = 0;
    await assert.rejects(requestSummary(async (_,options)=>{
      calls++;
      assert.equal(options.headers['X-Prism-Sync'],'v1');
      return new Response('',{status:401});
    },{...session,...patch}), /auth/);
    assert.equal(calls,1);
  }
});

test('reconstructed UTF-8 payload is subject to the full snapshot size cap', async () => {
  const full = source();
  full.watch.news[0].title = '中'.repeat(400000);
  const result = await requestSummary(async () => reply(full),auth);
  const session = advanceSession(auth,result,1);
  const changed = source();
  delete changed.watch;
  changed.daily.note = '文'.repeat(400000);
  const next = 'v1.'+'b'.repeat(32)+cursor.slice(35);
  await assert.rejects(requestSummary(async () => reply(changed,cursor,['watch'],next),session), /size/);
  assert.equal(session.snapshots.length,1);
  assert.equal(session.snapshots[0].data.daily.note,undefined);
});

test('explicit full refresh renegotiates versions and keeps the last validated snapshot on failure', async () => {
  const session = await start();
  const prior = session.snapshots[0].data;
  const receipt = syncReceipt(prior);
  const data = await requestSummary(async (_,options) => {
    assert.equal(options.headers['X-Prism-Sync'],'v1');
    return reply(source());
  },session,undefined,true);
  const raw = await reply(source()).text();
  assert.deepEqual(syncReceipt(data),{kind:'全量',sections:'',bytes:Buffer.byteLength(raw)});
  await assert.rejects(requestSummary(async () => new Response('',{status:503}),session,undefined,true));
  assert.equal(syncReceipt(prior),receipt);
  assert.equal(session.snapshots.length,1);
});

test('sync history exposes only timestamps and receipt, no account or payload data', async () => {
  const {syncHistory} = require('../todaySession');
  const session = await start();
  const copy = syncHistory(session.snapshots);
  assert.equal(copy.length,1);
  assert.deepEqual(Object.keys(copy[0]).sort(),['generated','receipt','received']);
  assert.equal(copy[0].receipt.kind,'全量');
  assert.doesNotMatch(JSON.stringify(copy),/ORBIT|key|cursor|endpoint|fixture|account/);
  assert.deepEqual(syncHistory([]),[]);
});
