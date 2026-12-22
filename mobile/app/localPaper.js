const {allocation, code} = require('./portfolio');

const amount = v => Number.isFinite(v) && v >= 0 && v <= 1e15;
const count = v => Number.isSafeInteger(v) && v >= 0;
const symbol = v => typeof v === 'string' && /^(?:[A-Z][A-Z0-9.-]{0,19}\.US|\d{1,5}\.HK)$/.test(v);
const shares = r => symbol(r?.symbol) && count(r.quantity) && r.quantity > 0;

function validHistory(series, generated) {
  return Array.isArray(series) && series.length <= 61 && series.every((p,i) =>
    typeof p?.date === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(p.date) &&
    Date.parse(p.date+'T00:00:00+08:00') <= generated && new Date(p.date).toISOString().slice(0,10) === p.date &&
    amount(p.equity) && p.equity > 0 && (!i || p.date > series[i-1].date));
}

function validSignal(f) {
  const x = f.signal;
  if (x === undefined) return true;
  if (typeof x?.date !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(x.date) ||
      !Number.isFinite(Date.parse(x.date)) || new Date(x.date).toISOString().slice(0,10) !== x.date ||
      x.date >= f.date || !amount(x.reference) || x.reference <= 0 ||
      !count(x.requested) || x.requested < f.quantity) return false;
  if (x.rule === undefined) return true;
  if (x.rule === 'ma_cross') return amount(x.fast) && amount(x.slow) && x.fast > 0 && x.slow > 0 &&
    (f.side === 'BUY' ? x.fast >= x.slow : x.fast <= x.slow);
  return ['global_tsmom','low_vol_defense'].includes(x.rule) && amount(x.weight) && x.weight <= 1;
}

function fillExplanation(f) {
  const x = f.signal;
  if (!x) return '旧记录缺少信号依据，无法还原决策。';
  const currency = f.symbol.endsWith('.US') ? 'USD' : 'HKD';
  let rule = '未记录策略条件。';
  if (x.rule === 'ma_cross') {
    const relation = x.fast === x.slow ? '（显示精度下相同）' : x.fast > x.slow ? ' 高于 ' : ' 低于 ';
    rule = '双均线信号：快线 '+x.fast+relation+'慢线 '+x.slow+'。';
  } else if (x.rule) {
    rule = (x.rule === 'global_tsmom' ? '全球动量' : '低波防守')+
      '调仓时，该标的目标占比为 '+(x.weight*100).toFixed(2)+'%。';
  }
  const partial = x.requested > f.quantity ? '计划 '+x.requested+' 股，仅成交 '+f.quantity+' 股。' : '';
  return x.date+' 收盘参考价 '+x.reference+' '+currency+'。'+rule+
    f.date+' 开盘模拟成交价 '+f.price+' '+currency+'。'+partial;
}

function validAccounts(accounts, generated) {
  const time = v => typeof v === 'string' && /T.*(Z|[+-]\d\d:\d\d)$/.test(v) && Date.parse(v) <= generated;
  if (!Array.isArray(accounts) || !accounts.length || accounts.length > 10) return false;
  return accounts.every(a =>
    typeof a?.id === 'string' && /^H\d{3,6}$/.test(a.id) && time(a.updated) &&
    (a.last_run === null || time(a.last_run)) && amount(a.cash?.US) && amount(a.cash?.HK) &&
    (a.history === undefined || ['US','HK'].every(m => validHistory(a.history?.[m],generated))) &&
    count(a.pending) && count(a.fill_count) &&
    Array.isArray(a.positions) && a.positions.length <= 100 &&
    a.positions.every(p => shares(p) && amount(p.cost)) &&
    new Set(a.positions.map(p => code(p.symbol))).size === a.positions.length &&
    Array.isArray(a.fills) && a.fills.length === Math.min(30,a.fill_count) &&
    a.fills.every(f => shares(f) && ['BUY','SELL'].includes(f.side) &&
      amount(f.price) && amount(f.fee) && typeof f.date === 'string' &&
      /^\d{4}-\d{2}-\d{2}$/.test(f.date) && Date.parse(f.date+'T00:00:00+08:00') <= generated &&
      new Date(f.date).toISOString().slice(0,10) === f.date && validSignal(f))
  ) && new Set(accounts.map(a => a.id)).size === accounts.length;
}

function marketView(account, data, market, now) {
  const positions = account.positions.map(p => ({
    symbol:code(p.symbol), cost:p.cost, shares:p.quantity,
  }));
  const view = allocation({positions},data,market,now);
  const cash = account.cash[market];
  return {...view, cash, equity:view.total == null ? null : cash + view.total};
}
function linkedAccounts(data, symbol) {
  return (data.local_paper || data.paired_paper || []).filter(account =>
    account.positions.some(p => code(p.symbol) === symbol) ||
    account.fills.some(f => code(f.symbol) === symbol)).map(a => a.id);
}
module.exports = {linkedAccounts, validAccounts, marketView, fillExplanation};
