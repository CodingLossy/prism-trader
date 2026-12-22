const assert = require('node:assert/strict');
const test = require('node:test');
const {activeRoute, destinations} = require('../navigation');

test('five primary routes stay distinct from account settings', () => {
  assert.deepEqual(destinations.map(d => d.label), ['今日','市场','策略','研究','资产']);
  assert.deepEqual(destinations.map(d => activeRoute(d.route)),[0,1,'strategy','study',2]);
  for (const route of ['settings','connection','account','plans','cloud','backup','health']) {
    assert.equal(activeRoute(route),null);
  }
});

test('secondary views retain the right navigation context', () => {
  assert.equal(activeRoute('history'),0);
  assert.equal(activeRoute('watch'),1);
  assert.equal(activeRoute('assistant'),'study');
  assert.equal(activeRoute('journal'),'study');
});
