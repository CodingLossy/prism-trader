const {test} = require('node:test');
const assert = require('node:assert/strict');
const {webcrypto} = require('node:crypto');
const {cloudClient, vaultCrypto, cloudProfile, loginEmail, cloudOverview} = require('../cloud');
const {empty} = require('../portfolio');

const auth = {id:'a6e67acf-d7dd-424e-9265-d36afa64d26f',device:'17870c14-2d69-41de-93a0-0e2ec346b37a',
  plan:'free', until:null, expires:Date.now()+3600000, token:'a'.repeat(64)};
const identity = auth.id + ':' + 'b'.repeat(32);
const sealed = 'a'.repeat(80);
const reply = (data, status=200) => new Response(JSON.stringify(data), {status});

test('vault access requires an enabled live paired account', () => {
  const session = {paired:true, accountId:'a'.repeat(32)};
  assert.equal(cloudProfile(true, session), session.accountId);
  assert.equal(cloudProfile(false, session), null);
  for (const other of [null, {paired:true}, {...session, offline:true}, {...session, paired:false}])
    assert.equal(cloudProfile(true, other), null);
  assert.equal(loginEmail(' Test+1@Example.invalid '), 'test+1@example.invalid');
  for (const invalid of ['a@', 'a b@example.invalid', 'a'.repeat(255)+'@example.invalid'])
    assert.equal(loginEmail(invalid), '');
});

test('cloud account works without pairing and never requests a private vault', async () => {
  const api = {me:async () => auth, devices:async () => [], vault:() => assert.fail('unexpected vault read')};
  for (const session of [null, {offline:true}, {paired:false}, {paired:true}]) {
    const result = await cloudOverview(api, auth, cloudProfile(true, session));
    assert.deepEqual(result, {user:auth, devices:[], vault:null});
  }
});

test('overview reads only account metadata, sessions and ciphertext, failing as a unit', async () => {
  const devices = [{device:auth.device, expires:auth.expires}];
  const vault = {version:2, sealed:null};
  const api = cloudClient(async (url, init) => {
    assert.equal(init.method, 'GET');
    return reply({me:auth, devices:{devices}, vault}[url.split('/').pop()]);
  });
  assert.deepEqual(await cloudOverview(api, auth, 'b'.repeat(32)), {user:auth, devices, vault});
  await assert.rejects(cloudOverview({...api, vault:async () => { throw Error('401'); }}, auth, 'b'.repeat(32)), /401/);
});

test('cloud test package stays separate from personal and preview builds', t => {
  const configure = require('../app.config');
  const config = require('../app.json').expo;
  const original = process.env;
  t.after(() => { process.env = original; });
  process.env = {...original, PRISM_VARIANT:'', EXPO_PUBLIC_PRISM_PREVIEW:'0'};
  const release = configure({config});
  assert.equal(release.android.package, 'com.codinglossy.prismtrader');
  assert.equal(release.android.allowBackup, false);
  process.env = {...original, PRISM_VARIANT:'cloudtest', EXPO_PUBLIC_PRISM_CLOUD:'1', EXPO_PUBLIC_PRISM_PREVIEW:'0'};
  const app = configure({config});
  assert.equal(app.android.package, config.android.package+'.cloudtest');
  assert.equal(app.android.allowBackup, false);
  process.env.EXPO_PUBLIC_PRISM_PREVIEW = '1';
  assert.throws(() => configure({config}), /cloudtest/);
  process.env.EXPO_PUBLIC_PRISM_PREVIEW = '0';
  process.env.EXPO_PUBLIC_PRISM_CLOUD = '0';
  assert.throws(() => configure({config}), /cloudtest/);
});

test('redeem only submits a voucher and accepts the current server identity', async () => {
  const voucher = 'PT-'+'A'.repeat(32);
  const pro = {...auth, plan:'pro', until:Date.now()+86400000};
  const api = cloudClient(async (url,init) => {
    assert.equal(url, 'https://prism-api.lossy.top/v1/redeem');
    assert.equal(init.headers.Authorization,'Bearer '+auth.token);
    assert.deepEqual(JSON.parse(init.body),{code:voucher});
    return reply(pro);
  });
  assert.deepEqual(await api.redeem(auth, voucher.toLowerCase()),pro);
  await assert.rejects(api.redeem(auth,'pro'), /voucher/);
  await assert.rejects(cloudClient(async () => reply({...pro,id:auth.device})).redeem(auth,voucher),/invalid/);
  await assert.rejects(cloudClient(async () => reply({},409)).redeem(auth,voucher),/409/);
});

test('login and device operations only use the cloud origin and the expected fields', async () => {
  const calls = [];
  const replies = [{sent:true},auth,auth,{devices:[auth]},{revoked:true}];
  const api = cloudClient(async (url,init) => {
    assert.equal(new URL(url).origin,'https://prism-api.lossy.top');
    assert.equal(init.redirect,'error');
    assert.equal(init.credentials,'omit');
    calls.push(init);
    return reply(replies.shift());
  });
  const email = 'sample@example.invalid';
  await api.send(email);
  const user = await api.login(email,'12345678');
  assert.deepEqual(await api.me(user),auth);
  assert.equal((await api.devices(user)).length,1);
  await api.revoke(user,user.device);
  assert.deepEqual(JSON.parse(calls[0].body),{email});
  assert.equal(calls[1].headers.Authorization,undefined);
  assert.equal(calls[2].headers.Authorization,'Bearer '+auth.token);
  assert.equal(calls[4].method,'DELETE');
  await assert.rejects(api.revoke(user,'../vault'),/invalid/);
  assert.equal(calls.length,5);
});

test('revision conflicts are surfaced, malformed plans and cleartext are rejected', async () => {
  const api = cloudClient(async () => reply({},409));
  await assert.rejects(api.write(auth,1,sealed),/409/);
  await assert.rejects(api.write(auth,1,JSON.stringify(empty())),/invalid/);
  await assert.rejects(cloudClient(async () => reply({...auth,plan:'owner'})).me(auth),/invalid/);
  await assert.rejects(cloudClient(async () => reply({version:1,sealed:'bad'})).vault(auth),/invalid/);
  await assert.rejects(cloudClient(async () => reply({},401)).devices(auth),/401/);
  const calls = [];
  const client = cloudClient(async (_,init) => {
    calls.push(JSON.parse(init.body));
    return reply({version:calls.length});
  });
  await client.write(auth,0,sealed);
  await client.write(auth,1,null);
  assert.deepEqual(calls,[{version:0,sealed},{version:1}]);
});

// Exercise the native adapter's wire format with independent Web Crypto primitives.
const aes = {
  AESKeySize:{AES256:256},
  AESEncryptionKey:{
    generate:async bits => ({encoded:() => Buffer.from(webcrypto.getRandomValues(new Uint8Array(bits/8))).toString('hex')}),
    import:(secret,format) => webcrypto.subtle.importKey('raw',Buffer.from(secret,format),'AES-GCM',false,['encrypt','decrypt']),
  },
  AESSealedData:{fromCombined:text => Buffer.from(text,'base64')},
  async aesEncryptAsync(plain,key,{additionalData}) {
    const iv = webcrypto.getRandomValues(new Uint8Array(12));
    const cipher = await webcrypto.subtle.encrypt({name:'AES-GCM',iv,additionalData},key,plain);
    return {combined:format => Buffer.concat([iv,Buffer.from(cipher)]).toString(format)};
  },
  aesDecryptAsync(data,key,{additionalData}) {
    return webcrypto.subtle.decrypt({name:'AES-GCM',iv:data.subarray(0,12),additionalData},key,data.subarray(12));
  },
};

test('backup is bound to both identities and revision, with unrelated secrets stripped', async () => {
  const cipher = vaultCrypto(aes);
  const secret = await cipher.generate();
  const book = {...empty(), watch:['AAPL.US']};
  const payload = {...book,apiKey:'secret',journal:'private'};
  const vault = {version:2,sealed:await cipher.encrypt(payload,secret,identity,2)};
  assert.deepEqual(await cipher.decrypt(vault,secret,identity),book);
  assert.notEqual(await cipher.encrypt(book,secret,identity,2),vault.sealed);
  await assert.rejects(cipher.decrypt(vault,await cipher.generate(),identity),/key/);
  await assert.rejects(cipher.decrypt(vault,secret,identity.replace(/^a/,'b')),/key/);
  await assert.rejects(cipher.decrypt(vault,secret,identity.slice(0,-1)+'c'),/key/);
  await assert.rejects(cipher.decrypt({...vault,version:3},secret,identity),/key/);
});
