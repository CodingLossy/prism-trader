const { test } = require('node:test');
const assert = require('node:assert/strict');
const { sample } = require('../desk');
const { snapshot, landingTab, diagnosis, requestSummary, readPickedFile, MAX_BYTES } = require('../bridge');

function source() {
  const data = sample(0);
  delete data.study; // Legacy snapshot without the optional research panels.
  data.watch.expires_at = new Date(900000).toISOString();
  for (const row of data.watch.stocks) row.expires_at = data.watch.expires_at;
  return data;
}

test('prefer fresh daily, then watch, otherwise route to source diagnostics', () => {
  const data = snapshot(JSON.stringify(source()), 0);
  assert.equal(landingTab(data, 0), 0);
  data.daily = {status: 'invalid', reason: 'brief_missing'};
  assert.match(diagnosis(data.daily, 0), /简报/);
  assert.equal(landingTab(data, 0), 'watch');
  assert.equal(landingTab(data, 900000), 'health');
  assert.match(diagnosis(data.watch, 900000), /过期/);
});

test('reject invalid types, future dates and extended validity', () => {
  for (const change of [
    d => { d.watch.stocks[0].price = {}; },
    d => { d.watch.news[0].title = {}; },
    d => { d.daily.markets.US.rows[0].strengths = [{}]; },
    d => { d.generated = new Date(61000).toISOString(); },
    d => { d.watch.expires_at = new Date(900001).toISOString(); },
    d => { d.watch.stocks[0].expires_at = new Date(900001).toISOString(); },
  ]) {
    const data = source();
    change(data);
    assert.throws(() => snapshot(JSON.stringify(data), 0));
  }
  assert.throws(() => snapshot('not JSON'), /snapshot/);
});

test('HTTPS errors distinguish authorization, service and size', async () => {
  const auth = {endpoint: 'https://example.org/v1/summary', key: 'a'.repeat(40)};
  for (const [status, reason] of [[401, 'auth'], [403, 'auth'], [404, 'http'], [200, 'size']]) {
    const respond = async (address, options) => {
      assert.equal(address, auth.endpoint);
      assert.equal(options.redirect, 'error');
      assert.equal(options.headers.Authorization, 'Bearer ' + auth.key);
      return new Response('', {status, headers: {'content-length': String(MAX_BYTES + 1)}});
    };
    await assert.rejects(requestSummary(respond, auth), {message: reason});
  }
});

test('only the picker cache copy is deleted, even on invalid content', async () => {
  const cache = 'file:///app/cache/';
  const name = 'phone.prism.json';
  let reads = 0, deletes = 0;
  const file = {
    uri: cache + 'DocumentPicker/abc-123.json', size: 1024,
    text: async () => { reads++; return JSON.stringify(source()); },
    delete: () => { deletes++; },
  };
  assert.deepEqual(await readPickedFile(file, cache, name), source());
  await assert.rejects(readPickedFile({...file, size: MAX_BYTES + 1}, cache, name));
  await assert.rejects(readPickedFile({...file, text: async () => '{}'}, cache, name));
  await assert.rejects(readPickedFile({...file, uri: 'file:///downloads/real.json'}, cache, name));
  assert.equal(reads, 1);
  assert.equal(deletes, 3);
});
