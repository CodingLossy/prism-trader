const percent = n => (n * 100).toFixed(1) + '%';
const budget = n => [0, .5, 1].includes(n);
function day(value) {
  return typeof value === 'string' && /^\d{4}-\d\d-\d\d$/.test(value) &&
    Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0,10) === value;
}

// A past decision can be read after rankings expire. Never present it as a live signal.
function replayCard(daily, now) {
  const r = daily?.replay;
  const asOf = Date.parse(daily?.at);
  if (!r || !Number.isFinite(asOf) || asOf > now || !day(r.session) ||
      Date.parse(r.session) > asOf + 8*3600000 || !['US','HK'].includes(r.market) ||
      typeof r.synthetic !== 'boolean' || !Number.isSafeInteger(r.count) || r.count < 0 ||
      !budget(r.budget) || ![r.benchmark,r.breadth,r.cash].every(Number.isFinite) ||
      r.cash < 0 || r.cash > 1 || r.cash < 1-r.budget-1e-9 || r.breadth < 0 || r.breadth > 1 ||
      (r.budget === 0) !== (r.benchmark <= 0 || r.breadth < .4) ||
      (r.budget === 1 && r.breadth < .6)) return null;
  let change = '首次记录 · 预算 ' + percent(r.budget);
  if (r.previous !== undefined) {
    if (!day(r.previous) || r.previous >= r.session || !budget(r.prior_budget)) return null;
    change = '较 ' + r.previous + (r.prior_budget === r.budget ?
      ' 预算未变 ' : ' 预算从 ' + percent(r.prior_budget) + ' 调至 ') + percent(r.budget);
  }
  return {
    title: (r.synthetic ? '合成示例' : '历史回测 · 来源未核验') + ' / ' +
      (r.market === 'US' ? '美股' : '港股') + ' · ' + r.session,
    change: change + '，目标现金 ' + percent(r.cash),
    details: [
      '20 日基准涨跌 ' + percent(r.benchmark) + '，观察池上涨占比 ' + percent(r.breadth) + '。',
      '基准不涨或上涨占比低于 40% 时全现金。两项通过可用半预算，连续两次收盘基准上涨且上涨占比至少 60% 才恢复全预算。',
      '已满 20 日的非重叠区间共 ' + r.count + ' 段。' +
        (r.count < 12 ? '不足 12 段，证据不足。' : '可比较前后各 6 段，仍缺独立样本外验证。'),
    ],
  };
}
module.exports = {replayCard};
