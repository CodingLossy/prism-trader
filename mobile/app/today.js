const {fillExplanation} = require('./localPaper');
const {canonical, quote} = require('./portfolio');

// Never persist the brief. Re-evaluate prices on every dashboard clock tick.
function todayBrief(data, book, now, offline) {
  const accounts = data.local_paper || data.paired_paper || [];
  const focus = new Map();
  function add(raw, reason) {
    const symbol = canonical(raw);
    if (symbol && !focus.has(symbol)) focus.set(symbol,reason);
  }
  for (const p of book.positions) add(p.symbol,'你的持仓');
  for (const a of accounts) for (const p of a.positions) add(p.symbol,a.id+' 模拟持仓');
  for (const name of book.watch) add(name,'你的自选');
  if (!focus.size && !accounts.length) return [];
  const moves = [];
  let missing = 0, unknown = 0;
  for (const [symbol, reason] of focus) {
    const row = quote(data,symbol,now);
    const at = Date.parse(row?.quote_at);
    if (!row || !Number.isFinite(at) || at > now || now-at >= 900000) {
      missing++;
      continue;
    }
    if (!Number.isFinite(row.change_pct)) {
      unknown++;
      continue;
    }
    const delta = row.change_pct;
    if (Math.abs(delta) < 2) continue;
    moves.push({symbol, at, magnitude: Math.abs(delta),
      text:reason+' '+symbol+' 较昨收'+(delta>0?'上涨':'下跌')+Math.abs(delta).toFixed(2)+'%'});
  }
  moves.sort((a,b)=>b.magnitude-a.magnitude || b.at-a.at);
  const lines = [];
  if (missing || unknown) {
    const gaps = [missing && missing+' 只缺有效报价',unknown && unknown+' 只缺涨跌幅'].filter(Boolean);
    lines.push({text:focus.size+' 只关注标的中，'+gaps.join('，')+'。'+
      (offline?'离线文件不会自动更新。':'数据不全，无法判断全部走势。')});
  }
  if (focus.size && !lines.length && !moves.length) {
    lines.push({text:'关注的 '+focus.size+' 只标的中，报价较昨收涨跌均未达到 2%。'});
  }
  if (!moves.length && accounts.length) {
    const last = accounts.flatMap(a=>a.fills.map(f=>({...f,id:a.id})))
      .sort((a,b)=>b.date.localeCompare(a.date))[0];
    if (last) lines.push({text:'历史模拟 · '+last.date+' '+last.id+
      (last.side==='BUY'?' 买入 ':' 卖出 ')+last.symbol+' '+last.quantity+' 股。', explanation:fillExplanation(last)});
  }
  return [...lines,...moves].slice(0,3);
}
module.exports = {todayBrief};
