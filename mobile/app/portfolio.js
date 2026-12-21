const { fresh } = require('./desk');
const { usable } = require('./study');

const schema = 'prism.portfolio.backup.v1';
const empty = () => ({schema, watch: [], positions: []});
const limit = 100;

function code(input) {
  const s = typeof input === 'string' ? input.trim().toUpperCase() : '';
  if (/^\d{1,5}\.HK$/.test(s)) return s === '00000.HK' ? s : Number(s.split('.')[0]) + '.HK';
  if (/^[A-Z][A-Z0-9.-]{0,20}\.US$/.test(s)) return s;
  throw Error('请输入完整代码，例如 AAPL.US 或 700.HK。');
}

function checkBook(input) {
  if (input?.schema !== schema || !Array.isArray(input.watch) || !Array.isArray(input.positions)) {
    throw Error('请选择自选与持仓备份，不支持行情快照或日记。');
  }
  if (input.watch.length > limit || input.positions.length > limit) throw Error('自选和持仓各限 100 只。');
  const watch = input.watch.map(code);
  const positions = input.positions.map(p => {
    const symbol = code(p?.symbol);
    if (![p.shares, p.cost].every(n => Number.isFinite(n) && n > 0 && n <= 1e12)) {
      throw Error('股数和单位成本必须为正数。');
    }
    if (p.target !== null && !(Number.isFinite(p.target) && p.target >= 0 && p.target <= 100)) {
      throw Error('目标权重需在 0% 至 100% 之间，或留空。');
    }
    return {symbol, shares:p.shares, cost:p.cost, target:p.target};
  });
  if (new Set(watch).size !== watch.length || new Set(positions.map(p => p.symbol)).size !== positions.length) {
    throw Error('股票代码重复，请编辑已有记录。');
  }
  for (const market of ['US','HK']) {
    const sum = positions.filter(p => p.symbol.endsWith('.'+market)).reduce((n,p) => n + (p.target ?? 0), 0);
    if (sum > 100 + 1e-8) throw Error('同一市场目标权重合计不能超过 100%。');
  }
  return {schema, watch, positions};
}

function parseBackup(value) {
  if (typeof value !== 'string' || value.length > 100000) throw Error('备份内容过大。');
  let parsed;
  try { parsed = JSON.parse(value); } catch { throw Error('无法解析 JSON，请检查备份是否完整。'); }
  return checkBook(parsed);
}

function change(book, op) {
  if (op.type === 'restore') return checkBook(op.book);
  const symbol = code(op.symbol);
  let watch = book.watch.slice(), positions = book.positions.slice();
  const i = watch.indexOf(symbol);
  switch (op.type) {
    case 'watch':
      if (i < 0) watch.push(symbol);
      break;
    case 'unwatch':
      watch = watch.filter(s => s !== symbol);
      break;
    case 'up':
    case 'down': {
      const j = i + (op.type === 'up' ? -1 : 1);
      if (i >= 0 && j >= 0 && j < watch.length) [watch[i], watch[j]] = [watch[j], watch[i]];
      break;
    }
    case 'remove':
      positions = positions.filter(p => p.symbol !== symbol);
      break;
    case 'save': {
      const idx = positions.findIndex(p => p.symbol === symbol);
      if (idx >= 0 && !op.edit) throw Error('已有该持仓，请从持仓列表进入编辑。');
      if (idx < 0 && op.edit) throw Error('找不到要编辑的记录。');
      const number = v => /^\d+(?:\.\d+)?$/.test(v.trim()) ? Number(v) : NaN;
      const entry = {symbol, shares:number(op.shares), cost:number(op.cost),
        target:op.target.trim() ? number(op.target) : null};
      positions[idx < 0 ? positions.length : idx] = entry;
      break;
    }
    default: throw Error('未知操作');
  }
  return checkBook({schema, watch, positions});
}

function canonical(symbol) {
  try { return code(symbol); } catch { return null; }
}

function studySymbol(data, symbol, now) {
  return usable(data.study, now) &&
    Object.keys(data.study.stocks).find(name => canonical(name) === symbol);
}

function quote(data, symbol, now) {
  const live = data.quotes?.stocks?.find(r => r.symbol === symbol);
  if (live) return live.status === 'ok' && Date.parse(live.expires_at)>now ? live : null;
  if (!fresh(data.watch, now)) return null;
  const row = data.watch.stocks?.find(r => canonical(r.symbol) === symbol);
  return Number.isFinite(row?.price) && row.price > 0 && Date.parse(row.expires_at) > now ? row : null;
}

function universe(data, book, now) {
  const symbols = new Set([...book.watch, ...book.positions.map(p => p.symbol)]);
  for (const row of data.quotes?.stocks || []) symbols.add(row.symbol);
  if (fresh(data.watch, now)) for (const row of data.watch.stocks || []) symbols.add(canonical(row.symbol));
  if (fresh(data.daily, now)) for (const g of Object.values(data.daily.markets || {})) {
    if (g.status === 'ok') for (const row of g.rows) symbols.add(canonical(row.symbol));
  }
  if (usable(data.study, now)) for (const name of Object.keys(data.study.stocks)) symbols.add(canonical(name));
  return [...symbols].filter(Boolean);
}

function allocation(book, data, market, now) {
  const rows = book.positions.filter(p => p.symbol.endsWith('.'+market)).map(p => {
    const price = quote(data,p.symbol,now)?.price;
    const amount = price * p.shares;
    return {...p, basis:p.cost*p.shares, amount:Number.isFinite(amount) ? amount : null};
  });
  const missing = rows.filter(p => p.amount == null).length;
  const total = missing ? null : rows.reduce((sum,p) => sum+p.amount,0);
  const basis = rows.reduce((sum,p) => sum+p.basis,0);
  return {rows: rows.map(p => ({...p, weight: total ? p.amount/total : null})),
    missing, total, basis, currency:market === 'US' ? 'USD' : 'HKD'};
}

// Serialize a pending save and any subsequent re-open for the same app process.
let tail = Promise.resolve();
function bookStore(storage, scope) {
  const key = 'prism.local-book.v1:' + scope;
  function enqueue(fn) {
    const job = tail.then(fn);
    tail = job.catch(() => {});
    return job;
  }
  return {
    load: () => enqueue(async () => {
      const raw = await storage.getItem(key);
      return raw === null ? empty() : parseBackup(raw);
    }),
    save: next => enqueue(() => storage.setItem(key, JSON.stringify(checkBook(next)))),
  };
}

function paperChart(rows, generated, length) {
  if (!Array.isArray(rows) || !rows.length || rows.length > 61 || ![5,20,60].includes(length)) return null;
  for (const [i, row] of rows.entries()) {
    if (!Array.isArray(row) || row.length !== 3 || typeof row[0] !== 'string' ||
        !/^\d{4}-\d{2}-\d{2}$/.test(row[0]) || (i && row[0] <= rows[i-1][0]) ||
        !(Date.parse(row[0]) <= Date.parse(generated)) || new Date(row[0]).toISOString().slice(0,10) !== row[0] ||
        !row.slice(1).every(v => Number.isFinite(v) && v > -1)) return null;
  }
  const period = rows.slice(-length);
  const base = rows[rows.length-period.length-1] || [null,0,0];
  const series = [1,2].map(k => [0,...period.map(r => (1+r[k])/(1+base[k])-1)]);
  const min = Math.min(...series.flat()), max = Math.max(...series.flat());
  if (!Number.isFinite((max-min)*100)) return null;
  const y = v => max === min ? 70 : 10 + (max-v)/(max-min)*120;
  const paths = series.map(values => values.map((v,i) => (300*i/period.length)+','+y(v)).join(' '));
  const [strategy, benchmark] = series.map(v => v[v.length-1]);
  return {start:period[0][0], end:period[period.length-1][0], count:period.length,
    paths, zero:y(0), strategy, benchmark, excess:strategy-benchmark};
}

module.exports = { empty, code, canonical, studySymbol, checkBook, parseBackup, change, quote, universe, allocation, bookStore, paperChart };
