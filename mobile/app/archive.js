const {fresh} = require('./desk');

function availability(part, now) {
  if (fresh(part, now)) return part.status === 'partial' ? '部分可用' : '有效';
  if (['expired','ok','partial'].includes(part.status)) return '已过期';
  return {missing:'未收录', invalid:'格式异常', unverified:'时间未核实'}[part.status] || '不可用';
}

// Historical display is a separate projection. Never modify the data used by live views.
function archive(data) {
  const text = (value, limit) => typeof value === 'string' ? value.slice(0,limit) : '';
  const daily = ['US','HK'].flatMap(market => data.daily.markets?.[market]?.rows ?? [])
    .filter(r => r && typeof r.symbol === 'string' && Number.isFinite(r.score))
    .map(r => ({symbol:text(r.symbol,32), score:r.score}));
  const stocks = (data.watch.stocks || []).filter(r => typeof r.symbol === 'string').map(r => ({
    symbol:text(r.symbol,32), price:Number.isFinite(r.price) ? r.price : null,
    at:typeof r.quote_at === 'string' && Number.isFinite(Date.parse(r.quote_at)) ? r.quote_at : null,
  }));
  const news = (data.watch.news || []).filter(r => typeof r.title === 'string')
    .map(r => ({symbol:text(r.symbol,32), title:text(r.title,240)}));
  return {daily, stocks, news};
}
module.exports = {archive, availability};
