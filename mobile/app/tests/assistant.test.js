const { test } = require('node:test');
const assert = require('node:assert/strict');
const { answer, examples } = require('../assistant');
const { sample } = require('../desk');

test('closing notes are market scoped and cannot renew an expired decision', () => {
  const {landingTab} = require('../bridge');
  const now = Date.parse('2026-12-11T22:00:00Z');
  const data = {generated:new Date(now).toISOString(), close_briefs:{US:{
    status:'ok', at:new Date(now).toISOString(), expires_at:new Date(now+3600000).toISOString(),
    session:'2026-12-11', source:'fixture', adjust:'ratio', total:5, candidates:1,
    downside:2, trend_up:true, volatility_warning:false,
  }}};
  assert.equal(landingTab(data,now),0);
  assert.match(answer('美股收盘简报',data,now),/1 只待复核[\s\S]*2 只的历史/);
  assert.doesNotMatch(answer('港股简报',data,now),/fixture/);
  assert.match(answer('收盘简报',data,now+3600000),/已过期/);
  data.close_briefs.US.candidates = 9;
  assert.doesNotMatch(answer('收盘简报',data,now),/fixture/);
});

test('shortcuts and single-symbol questions use only the selected records', () => {
  const data = sample(0);
  const replies = examples.map(q => answer(q, data, 0));
  assert.match(replies[0], /上涨 2、持平 0、下跌 1/);
  assert.match(replies[1], /成本上升/);
  assert.doesNotMatch(replies[1], /00000.HK/);
  assert.match(replies[2], /#1 00000.HK/);
  assert.match(replies[3], /研究同步 · 有效/);
  const one = answer('orbit.us 的风险？', data, 0);
  assert.match(one, /估值偏高/);
  assert.doesNotMatch(one, /BAY|成本上升/);
  assert.match(answer('XYZ.US 评分', data, 0), /没有该标的/);
  assert.match(answer('BAY.US 公告', data, 0), /海湾能源/);
});

test('expired, paused and halted sources are explicit', () => {
  const data = sample(0);
  data.daily.halted = true;
  data.daily.markets.HK.status = 'paused';
  const text = answer('港股排名', data, 0);
  assert.match(text, /熔断/);
  assert.match(text, /暂无有效排名/);
  assert.doesNotMatch(text, /00000.HK/);
  for (const q of ['排名', '公告', '涨跌', '数据状态']) {
    assert.match(answer(q, data, 3600000), /过期/);
    assert.doesNotMatch(answer(q, data, 3600000), /ORBIT|海湾能源/);
  }
});

test('unsupported questions do not default to listing the portfolio', () => {
  for (const q of ['买入哪只排名股', 'AAPL 风险', '天气如何', 'ORBIT.US 和 BAY.US 风险']) {
    assert.doesNotMatch(answer(q, sample(0), 0), /估值偏高|成本上升|#1/);
  }
});
