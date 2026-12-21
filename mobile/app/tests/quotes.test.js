const {test} = require('node:test');
const assert = require('node:assert/strict');
const {requestSummary,readPickedFile} = require('../bridge');
const {sample} = require('../desk');
const {quote,universe,empty} = require('../portfolio');

test('fresh paired quotes are visible without a watch scan and expire independently',async()=>{
  const now=Date.now(), account='a'.repeat(32);
  const auth={paired:true,accountId:account,deviceId:'b'.repeat(32)};
  const data=sample(now);
  data.watch={status:'missing'};
  const stock={symbol:'TEST.US',price:11,change_pct:10,status:'ok',
    quote_at:data.generated,expires_at:new Date(now+900000).toISOString()};
  data.paired_quotes={account,status:'ok',stocks:[stock]};
  const fetch=async()=>new Response(JSON.stringify(data));
  const result=await requestSummary(fetch,auth);
  assert.equal(quote(result,stock.symbol,now).price,11);
  assert.ok(universe(result,empty(),now).includes(stock.symbol));
  assert.equal(quote(result,stock.symbol,now+900000),null);
  await assert.rejects(requestSummary(fetch,{...auth,accountId:auth.deviceId}),/snapshot/);
  stock.expires_at=new Date(now+900001).toISOString();
  await assert.rejects(requestSummary(fetch,auth),/snapshot/);
  data.quotes=data.paired_quotes;
  const offline=await readPickedFile({uri:'cache/DocumentPicker/test.json',size:1024,
    text:async()=>JSON.stringify(data),delete:()=>{}},'cache','file.prism.json');
  assert.equal(offline.quotes,undefined);
  assert.equal(offline.paired_quotes,undefined);
});
