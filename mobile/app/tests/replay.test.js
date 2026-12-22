const test = require('node:test');
const assert = require('node:assert/strict');
const {replayCard} = require('../replay');
const {sample} = require('../desk');

test('historical review stays dated and separate from live rankings', () => {
  const {daily} = sample(0);
  const card = replayCard(daily, 7200000);
  assert.match(card.title, /合成示例.*1970-01-01/);
  assert.match(card.change, /现金 100/);
  assert.match(card.details[2], /证据不足/);
  Object.assign(daily.replay, {previous:'1969-12-01',prior_budget:1,count:12,synthetic:false});
  assert.match(replayCard(daily,0).change, /调至 0/);
  daily.replay.prior_budget = 0;
  assert.match(replayCard(daily,0).change, /预算未变/);
  assert.match(replayCard(daily,0).details[2], /样本外/);
  assert.match(replayCard(daily,0).title, /来源未核验/);
});

test('missing and malformed optional history is ignored', () => {
  const {daily} = sample(0);
  assert.equal(replayCard({},0), null);
  for (const patch of [{budget:1},{cash:.2},{benchmark:'bad'},{previous:'1970-01-01'},
    {count:-1},{session:'1970-01-02'},{session:'1969-02-30'},{market:'secret'}]) {
    assert.equal(replayCard({...daily,replay:{...daily.replay,...patch}},0),null);
  }
});
