const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createEntry, reviewEntry, report, journalStore, limit, backupSchema, exportBackup, mergeBackup } = require('../journal');

const fields = {symbol: ' orbit.us ', thesis: '订单增长', counter: '下一季度订单下降'};
const entry = createEntry(fields, 100);
const done = reviewEntry(entry, '反驳', '订单下降', 200);

test('original reasoning survives review and the distribution includes pending records', () => {
  assert.equal(entry.symbol, 'ORBIT.US');
  assert.equal(entry.review, null);
  assert.equal(done.counter, fields.counter);
  assert.equal(done.at, 100);
  assert.equal(done.review.at, 200);
  assert.deepEqual(report([entry, done, reviewEntry(entry, '证据不足', '未披露', 300)]), [1, 0, 1, 1]);
  assert.deepEqual(report([]), [0, 0, 0, 0]);
});

test('reject blank fields, invalid codes, unsupported or repeated reviews and reversed clocks', () => {
  for (const invalid of [{symbol:'ORBIT'}, {counter:'  '}, {thesis:'x'.repeat(501)}]) {
    assert.throws(() => createEntry({...fields, ...invalid}, 100));
  }
  assert.throws(() => reviewEntry(done, '支持', '证据', 301));
  assert.throws(() => reviewEntry(entry, '支持', '', 200));
  assert.throws(() => reviewEntry(entry, '盈利', '证据', 200));
  assert.throws(() => reviewEntry(entry, '支持', '证据', 99));
});

test('journal survives reopen, isolates services, removes empty records and serializes writes', async () => {
  const db = new Map();
  const storage = {
    getItem: key => db.get(key) ?? null,
    setItem: (key, value) => db.set(key, value),
    removeItem: key => db.delete(key),
  };
  const store = journalStore(storage, 'a');
  const saving = store.save([entry]);
  assert.deepEqual(await journalStore(storage, 'a').load(), [entry]);
  await saving;
  assert.deepEqual(await journalStore(storage, 'b').load(), []);
  await store.save([done]);
  await assert.rejects(store.save(Array(limit + 1).fill(entry)));
  assert.deepEqual(await store.load(), [done]);
  await store.save([]);
  assert.equal(db.size, 0);
});

test('bad storage and failed writes surface errors without silently resetting the journal', async () => {
  const broken = journalStore({
    getItem: () => '[{"invalid":true}]',
    setItem: () => { throw Error('full'); },
  }, 'a');
  await assert.rejects(broken.load());
  await assert.rejects(broken.save([done]), /full/);
});

test('backup export and merge deduplicate, upgrade reviewed records, and reject bad payloads', () => {
  const second = createEntry({ symbol: '700.HK', thesis: '现金流稳定', counter: '增速转负' }, 300);
  const exported = exportBackup([done, second]);
  const parsed = JSON.parse(exported);
  assert.equal(parsed.schema, backupSchema);
  assert.equal(parsed.entries.length, 2);

  // Merge into existing journal that only has an unreviewed copy of `entry`
  const merged = mergeBackup([entry], exported);
  assert.equal(merged.added, 1);
  assert.equal(merged.upgraded, 1);
  assert.equal(merged.skipped, 0);
  assert.equal(merged.entries.length, 2);
  assert.equal(merged.entries[0].symbol, '700.HK');
  assert.equal(merged.entries[1].review.outcome, '反驳');

  // Re-importing the same backup skips both without duplicating
  const repeat = mergeBackup(merged.entries, exported);
  assert.equal(repeat.added, 0);
  assert.equal(repeat.upgraded, 0);
  assert.equal(repeat.skipped, 2);

  assert.throws(() => mergeBackup([], ''));
  assert.throws(() => mergeBackup([], '{bad json'));
  assert.throws(() => mergeBackup([], JSON.stringify({ schema: 'other', entries: [] })));

  const full = Array.from({ length: limit }, (_, i) => createEntry(fields, 1000 + i));
  assert.throws(() => mergeBackup(full, exportBackup([second])), /上限/);
});
