const {test} = require('node:test');
const assert = require('node:assert/strict');
const {connection} = require('../desk');
const {devices, pair, revokeDevice, storageScope} = require('../bridge');
const {bookStore, empty} = require('../portfolio');
const {journalStore, createEntry} = require('../journal');

const address = 'https://prism.example.invalid';
const valid = {session:'k'.repeat(43), account_id:'a'.repeat(32), device_id:'b'.repeat(32)};
const response = (status, data) => ({status, headers:{get:() => null}, text:async () => JSON.stringify(data)});

test('account invitation uses its own endpoint and requires valid account identity', async () => {
  const invite = connection(address, 'pt2_' + 'x'.repeat(32));
  const auth = await pair(async (url, options) => {
    assert.equal(url, address + '/v1/account/pair');
    assert.equal(options.headers.Authorization, 'Pair ' + invite.invite);
    assert.equal(options.credentials, 'omit');
    assert.equal(options.redirect, 'error');
    assert.deepEqual(JSON.parse(options.body), {device:'我的 iPhone'});
    return response(200, valid);
  }, invite, undefined, '我的 iPhone');
  assert.equal(auth.accountId, valid.account_id);
  assert.equal(auth.deviceId, valid.device_id);
  await assert.rejects(pair(async () => response(200, {session:valid.session}), invite, undefined, 'phone'), /pair/);
  await assert.rejects(pair(async () => { throw Error('unexpected request'); }, invite, undefined, '\n'), /device/);
});

test('portfolio and journal select separate stores for accounts on the same server', async () => {
  const data = new Map();
  const storage = {getItem: async k => data.get(k), setItem: async (k, v) => data.set(k, v)};
  const legacy = connection(address, 't'.repeat(40));
  const a = {...legacy, accountId:valid.account_id, deviceId:valid.device_id};
  const b = {...a, accountId:'c'.repeat(32)};
  assert.equal(storageScope(legacy), address + '/v1/summary');
  assert.equal(storageScope({...a, deviceId:'d'.repeat(32)}), storageScope(a));
  assert.equal(storageScope({offline:true}), undefined);
  assert.notEqual(storageScope({...a, endpoint:a.endpoint.replace('prism.', 'other.')}), storageScope(a));
  const observer = {
    getItem:async k => data.get(k) ?? null,
    setItem:async (k, v) => data.set(k, v),
  };
  const writeBook = bookStore(observer, storageScope(a));
  const watch = {...empty(), watch:['AAPL.US']};
  await writeBook.save(watch);
  const writeJournal = journalStore(observer, storageScope(a));
  const note = createEntry({symbol:'AAPL.US', thesis:'Research', counter:'Evidence needed'}, 1700000000000);
  await writeJournal.save([note]);
  assert.deepEqual((await writeBook.load()).watch, watch.watch);
  assert.deepEqual(await writeJournal.load(), [note]);
  for (const auth of [legacy, b]) {
    assert.deepEqual((await bookStore(observer, storageScope(auth)).load()).watch, []);
    assert.deepEqual(await journalStore(observer, storageScope(auth)).load(), []);
  }
});

test('requires the current device identity and scopes remote revoke to the one requested', async () => {
  const auth = {...connection(address, valid.session), accountId:valid.account_id, deviceId:valid.device_id};
  const device = {id:auth.deviceId, name:'iPhone', created:1700000000, expires:1700000300};
  const payload = {account:'alice', current_device:auth.deviceId, devices:[device]};
  assert.deepEqual(await devices(async () => response(200, payload), auth), payload);
  await assert.rejects(devices(async () => response(200, {...payload, current_device:'e'.repeat(32)}), auth), /devices/);
  await assert.rejects(devices(async () => response(401), auth), /auth/);
  await revokeDevice(async (url, options) => {
    assert.equal(url, address + '/v1/account/devices/' + auth.deviceId);
    assert.equal(options.method, 'DELETE');
    assert.equal(options.headers.Authorization, 'Bearer ' + valid.session);
    return response(200, {revoked:true});
  }, auth, auth.deviceId);
});
