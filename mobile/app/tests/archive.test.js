const {test} = require('node:test');
const assert = require('node:assert/strict');
const {archive, availability} = require('../archive');
const {fresh, sample} = require('../desk');
const {landingTab} = require('../bridge');

test('offline history retains expired rows without renewing the snapshot', () => {
  const data = sample();
  const raw = JSON.stringify(data);
  const later = Date.now()+48*3600000;
  assert.equal(availability(data.watch, later),'已过期');
  const rows = archive(data);
  assert.deepEqual([rows.daily.length, rows.stocks.length, rows.news.length],[3,3,3]);
  assert.equal(fresh(data.watch,later),false);
  assert.equal(landingTab(data,later),'health');
  assert.equal(JSON.stringify(data),raw);
});

test('missing and stripped records do not become prices or recommendations', () => {
  const data = {daily:{status:'missing'},watch:{status:'expired',stocks:[{symbol:'XX.US'}]}};
  assert.equal(availability(data.daily,0),'未收录');
  assert.deepEqual(archive(data),{daily:[], news:[], stocks:[{symbol:'XX.US',price:null,at:null}]});
});
