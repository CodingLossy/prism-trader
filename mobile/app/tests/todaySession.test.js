const test = require('node:test');
const assert = require('node:assert/strict');
const {advanceSession, eventKey, mark} = require('../todaySession');

test('keep two distinct versions per connection and reject rollback without refreshing expiry', () => {
  const data = n => ({generated:new Date(n).toISOString(), n});
  let s = {};
  for (const n of [1,2,3,3]) s = advanceSession(s,data(n),n+5);
  assert.deepEqual(s.snapshots.map(r=>r.data.n),[3,2]);
  assert.throws(()=>advanceSession(s,data(1),10),/rollback/);
  assert.equal(s.syncedAt,8);
  assert.equal(advanceSession({},data(1),10).snapshots.length,1);
});

test('feedback follows an event within one session only, toggles and stays bounded', () => {
  const data = {generated:new Date().toISOString()};
  const a = advanceSession({},data,1);
  const row = {text:'变化',at:1};
  mark(a.feedback,row,'有用');
  const b = advanceSession(a,data,2);
  assert.equal(b.feedback.get(eventKey({...row})),'有用');
  assert.equal(b.feedback.get(eventKey({...row,at:2})),undefined);
  assert.equal(advanceSession({},data,1).feedback.size,0);
  mark(b.feedback,row,'无关');
  mark(b.feedback,row,'无关');
  assert.equal(b.feedback.size,0);
  for(let at=1;at<=101;at++) mark(b.feedback,{...row,at},'有用');
  assert.equal(b.feedback.size,100);
  assert.ok(!b.feedback.has(eventKey(row)));
});
