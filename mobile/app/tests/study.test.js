const { test } = require('node:test');
const assert = require('node:assert/strict');
const { chart, demoStudy, usable, validateStudy } = require('../study');
const { snapshot, landingTab, requestSummary } = require('../bridge');

function fixture() {
  const generated = new Date(0).toISOString();
  return {schema:'prism.desk.v1', generated, daily:{status:'missing'}, watch:{status:'missing'},
    research:{status:'missing'}, study:demoStudy(generated, new Date(3600000).toISOString())};
}

test('study-only files land on research until expiry, old files remain readable', () => {
  const data = snapshot(JSON.stringify(fixture()), 0);
  assert.equal(landingTab(data, 0), 0);
  assert.equal(usable(data.study, 3600000), false);
  assert.equal(landingTab(data, 3600000), 'health');
  assert.equal(data.study.journal.total, 8);
  delete data.study;
  assert.equal(landingTab(snapshot(JSON.stringify(data), 0), 0), 'health');
});

test('daily provenance is optional but must describe one adjusted daily source', () => {
  const data = fixture();
  const daily = {frequency:'1d', kind:'csv', source:'fixture', adjust:'ratio'};
  data.study.daily = daily;
  assert.deepEqual(snapshot(JSON.stringify(data), 0).study.daily, daily);
  for (const invalid of [{adjust:'none'}, {frequency:'1m'}, {source:{}}, {kind:'unknown'}]) {
    data.study.daily = {...daily, ...invalid};
    assert.equal(snapshot(JSON.stringify(data), 0).study.status, 'invalid');
  }
  data.study.daily = daily;
  data.study.risk.daily = {...daily, adjust:'forward'};
  assert.equal(snapshot(JSON.stringify(data), 0).study.status, 'invalid');
});

test('reject inconsistent research data without discarding the base snapshot', () => {
  for (const change of [
    d => { d.stocks['ORBIT.US'].analog.analogs.fan.p10[4] = 1; },
    d => { d.stocks['ORBIT.US'].analog.baseline.n++; },
    d => { d.stocks['ORBIT.US'].events.groups['产品/合作'].windows[1].n = 1; },
    d => { d.risk.contribution['ORBIT.US'] = 'bad'; },
    d => { d.journal.due20 = [9]; },
    d => { d.expires_at = new Date(37*3600000).toISOString(); },
  ]) {
    const data = fixture();
    change(data.study);
    assert.throws(() => validateStudy(data.study, 0));
    const parsed = snapshot(JSON.stringify(data), 0);
    assert.equal(parsed.study.status, 'invalid');
    assert.equal(parsed.daily.status, 'missing');
  }
});

test('chart starts at zero and stays finite for zero dispersion', () => {
  const fan = fixture().study.stocks['ORBIT.US'].analog.baseline.fan;
  const g = chart(fan);
  assert.equal(g.median.split(' ').length, 21);
  assert.equal(g.outer.split(' ').length, 42);
  assert.ok(g.median.startsWith('0,' + g.zero.toFixed(2)));
  for (const series of Object.values(fan)) series.fill(0);
  assert.doesNotMatch(chart(fan).inner, /Infinity|NaN/);
});

test('network snapshots never import the offline journal report', async () => {
  const data = await requestSummary(async () => new Response(JSON.stringify(fixture())), {key:'test'});
  assert.equal(data.study.journal, undefined);
  assert.equal(data.study.risk.status, 'ok');
});
