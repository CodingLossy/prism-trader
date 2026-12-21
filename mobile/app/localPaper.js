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
      new Date(f.date).toISOString().slice(0,10) === f.date)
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
module.exports = {validAccounts, marketView};
