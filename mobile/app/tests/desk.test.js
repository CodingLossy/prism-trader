const { test } = require('node:test');
const assert = require('node:assert/strict');
const { sample, connection, fresh, validate, breadth } = require('../desk');
const key = 'a'.repeat(32);

test('accept only an HTTPS origin and a URL-safe token', () => {
  assert.equal(connection('https://example.org:8443/', key).endpoint, 'https://example.org:8443/v1/summary');
  for (const url of ['http://example.org', 'https://a@example.org', 'https://example.org/key',
    'https://example.org/?token=x', 'https://example.org/#x']) {
    assert.throws(() => connection(url, key));
  }
  assert.throws(() => connection('https://example.org', 'short'));
});

test('expiry and missing timestamps fail closed', () => {
  const data = validate(sample(0));
  assert.equal(fresh(data.daily, 3599999), true);
  assert.equal(fresh(data.daily, 3600000), false);
  assert.equal(fresh({status: 'ok'}, 0), false);
  assert.equal(fresh({...data.daily, status: 'invalid'}, 0), false);
});

test('reject incompatible summaries and malformed rows', () => {
  assert.throws(() => validate({}));
  const data = sample();
  data.daily.markets.US.rows[0].score = null;
  assert.throws(() => validate(data));
});

test('breadth respects filters, flat returns, paused markets and expiry', () => {
  const { daily } = sample(0);
  assert.deepEqual(breadth(daily, 0, '全部'), [2, 0, 1]);
  assert.deepEqual(breadth(daily, 0, 'US'), [1, 0, 1]);
  daily.markets.HK.rows[0].change_20_pct = 0;
  assert.deepEqual(breadth(daily, 0, 'HK'), [0, 1, 0]);
  daily.markets.HK.status = 'paused';
  assert.equal(breadth(daily, 0, 'HK'), null);
  assert.deepEqual(breadth(daily, 0, '全部'), [1, 0, 1]);
  assert.equal(breadth(daily, 3600000, '全部'), null);
});
