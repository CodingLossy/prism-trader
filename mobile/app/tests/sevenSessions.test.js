const {test} = require('node:test');
const assert = require('node:assert/strict');
const {sample} = require('../desk');
const {snapshot} = require('../bridge');
const {advanceSession, eventKey, mark} = require('../todaySession');
const {todayBrief} = require('../today');
const {replayCard} = require('../replay');
const {answer} = require('../assistant');
const {quote} = require('../portfolio');

test('seven synthetic sessions separate quiet days, missing prices, halts and recovery', () => {
  const book = {positions:[{symbol:'ORBIT.US'}],watch:['ORBIT.US']};
  let session = {};
  function day(n, change) {
    const at = Date.parse('2026-01-'+String(n).padStart(2,'0')+'T16:00:00Z');
    const data = sample(at);
    if (change === null) data.watch = {status:'missing'};
    else data.watch.stocks[0].change_pct = change;
    if (n === 12) {
      data.daily.halted = true;
      Object.assign(data.daily.replay,{budget:1,benchmark:.03,breadth:.8,cash:.04,count:20});
    }
    const full = snapshot(JSON.stringify(data),at);
    session = advanceSession(session,full,at);
    const rows = todayBrief(full,book,at,false);
    assert.ok(rows.length <= 3 && session.snapshots.length <= 2);
    return {at,full,rows};
  }
  assert.match(day(5,.1).rows[0].text,/未达到/);
  const move = day(6,3);
  assert.equal(move.rows.length,1);
  mark(session.feedback,move.rows[0],'有用');
  const repeat = todayBrief(move.full,book,move.at+5000,false);
  assert.equal(session.feedback.get(eventKey(repeat[0])),'有用');
  const next = day(7,3);
  assert.equal(session.feedback.has(eventKey(next.rows[0])),false);
  const expired = day(8,-4);
  assert.equal(quote(expired.full,'ORBIT.US',expired.at+900000),null);
  assert.match(todayBrief(expired.full,book,expired.at+900000,false)[0].text,/缺有效报价/);
  assert.match(day(9,null).rows[0].text,/数据不全/);
  const halt = day(12,-3);
  assert.match(replayCard(halt.full.daily,halt.at).change,/100/);
  assert.match(answer('美股排名',halt.full,halt.at),/熔断/);
  const recovery = day(13,2);
  assert.match(recovery.rows[0].text,/上涨/);
  assert.doesNotMatch(answer('美股排名',recovery.full,recovery.at),/熔断/);
  assert.equal(session.snapshots[1].data.daily.halted,true);
});
