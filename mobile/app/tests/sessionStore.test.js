const {test} = require('node:test');
const assert = require('node:assert/strict');
const {sessionStore} = require('../sessionStore');
const {cloudClient} = require('../cloud');
const user = {id:'11111111-1111-1111-1111-111111111111', device:'22222222-2222-2222-2222-222222222222',
  token:'c'.repeat(64), expires:Date.now()+60000, plan:'free', until:null};

function fixture() {
  let raw;
  const storage = {
    getItemAsync:async()=>raw, setItemAsync:async(k,v)=>{raw=v;}, deleteItemAsync:async()=>{raw=null;},
  };
  return {storage,store:sessionStore(storage)};
}
test('restore validates the server identity and stores no profile, email or code',async()=>{
  const {storage,store}=fixture();
  await store.save({...user,email:'private',code:'12345678'});
  assert.deepEqual(Object.keys(JSON.parse(await storage.getItemAsync())),['id','device','token','expires']);
  const api=cloudClient(async url=>{
    assert.equal(url,'https://prism-api.lossy.top/v1/me');
    return new Response(JSON.stringify(user));
  });
  assert.deepEqual(await store.restore(api),user);
  await Promise.all([store.save(user),store.save(null)]);
  assert.equal(await store.restore(api),null);
});
test('expired, malformed and revoked sessions never resume',async()=>{
  const {storage,store}=fixture();
  for(const raw of ['bad', JSON.stringify({...user,expires:1}), JSON.stringify(user)]) {
    await storage.setItemAsync('',raw);
    assert.equal(await store.restore(cloudClient(async()=>new Response('',{status:401}))),null);
    assert.equal(await storage.getItemAsync(),null);
  }
});
test('offline startup grants nothing and a different device cannot replace the session',async()=>{
  const {storage,store}=fixture();
  await store.save(user);
  await assert.rejects(store.restore(cloudClient(async()=>{throw Error('offline');})),/offline/);
  assert.ok(await storage.getItemAsync());
  assert.equal(await store.restore(cloudClient(async()=>new Response(JSON.stringify({...user,device:user.id})))),null);
  assert.equal(await storage.getItemAsync(),null);
});
