const outcomes = ['支持', '反驳', '证据不足'];
const limit = 200;

function validText(value, max = 500) {
  return typeof value === 'string' && value.trim().length > 0 && value.length <= max;
}

function createEntry({ symbol, thesis, counter }, now) {
  symbol = symbol.trim().toUpperCase();
  if (!/^[A-Z0-9][A-Z0-9.-]{0,21}\.(US|HK)$/.test(symbol)) {
    throw Error('请输入带 .US 或 .HK 的股票代码。');
  }
  if (!validText(thesis) || !validText(counter)) throw Error('请填写判断和反证条件，各限 500 字。');
  return { symbol, thesis: thesis.trim(), counter: counter.trim(), at: now, review: null };
}

function reviewEntry(entry, outcome, evidence, now) {
  if (entry.review) throw Error('该判断已复盘。');
  if (now < entry.at) throw Error('复盘时间早于记录时间，请检查设备时钟。');
  if (!outcomes.includes(outcome) || !validText(evidence)) throw Error('请选择结论并填写证据，限 500 字。');
  return { ...entry, review: { outcome, evidence: evidence.trim(), at: now } };
}

function report(entries) {
  const counts = [0, 0, 0, 0];
  for (const entry of entries) {
    counts[entry.review ? outcomes.indexOf(entry.review.outcome) + 1 : 0]++;
  }
  return counts;
}

function readEntries(raw) {
  if (raw === null) return [];
  const rows = JSON.parse(raw);
  if (!Array.isArray(rows) || rows.length > limit) throw Error('invalid journal');
  return rows.map(row => {
    if (!Number.isSafeInteger(row.at)) throw Error('invalid timestamp');
    const entry = createEntry(row, row.at);
    if (row.review === null) return entry;
    const { outcome, evidence, at } = row.review;
    if (!Number.isSafeInteger(at)) throw Error('invalid review timestamp');
    return reviewEntry(entry, outcome, evidence, at);
  });
}

// Sequence writes and subsequent reopens, even when the user changes tabs mid-save.
let queue = Promise.resolve();
function journalStore(storage, endpoint) {
  const key = 'prism.journal.v1:' + endpoint;
  function enqueue(job) {
    const next = queue.then(job);
    queue = next.catch(() => {});
    return next;
  }
  return {
    load: () => enqueue(async () => readEntries(await storage.getItem(key))),
    save: rows => enqueue(async () => {
      if (rows.length > limit) throw Error('limit');
      if (rows.length === 0) return storage.removeItem(key);
      await storage.setItem(key, JSON.stringify(rows));
    }),
  };
}

module.exports = { createEntry, reviewEntry, outcomes, report, journalStore, limit };
