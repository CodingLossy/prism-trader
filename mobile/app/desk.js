// Keep the demo independent of the collector, account and network.
function sample(now = Date.now()) {
  const at = new Date(now).toISOString();
  const expires_at = new Date(now + 3600000).toISOString();
  const watchExpiry = new Date(now + 900000).toISOString();
  const base = { status: 'ok', at, expires_at };
  const rows = [
    ['ORBIT.US', 87, 6.42, 108.62, 1.26, '订单增长', '估值偏高', '轨道科技公布季度订单数据'],
    ['BAY.US', 72, -2.16, 52.31, -0.84, '现金流稳定', '成本上升', '海湾能源更新年度资本预算'],
    ['00000.HK', 81, 3.78, 34.5, 0.32, '毛利率改善', '汇率波动', '云帆工业披露海外业务进展'],
  ].map(([symbol, score, change_20_pct, price, change_pct, strength, risk, event]) =>
    ({ symbol, score, change_20_pct, price, change_pct, strengths: [strength], risks: [risk], event }));
  return {
    schema: 'prism.desk.v1', generated: at, study: require('./study').demoStudy(at, expires_at),
    daily: { ...base, halted: false,
      replay: {session: at.slice(0,10), market: 'US', synthetic: true, count: 7,
        budget: 0, cash: 1, breadth: .2, benchmark: -.012},
      markets: {
      US: { status: 'ok', rows: rows.slice(0, 2).map((r, i) => ({...r, rank: i + 1})) },
      HK: { status: 'ok', rows: [{...rows[2], rank: 1}] },
    } },
    watch: { ...base, expires_at: watchExpiry,
      stocks: rows.map(r => ({ ...r, expires_at: watchExpiry, quote_at: at })),
      news: rows.map(r => ({ symbol: r.symbol, title: r.event, source: '虚构公告' })) },
    research: { ...base, total: 60, usable: 54, gaps: 6, blocked: 2 },
  };
}

// Only the visible demo gets a fictitious ledger. Never merge it into an import or a connection.
function demoDesk() {
  const data = sample();
  const updated = '2025-12-02T22:00:00Z';
  data.local_paper = [{
    id:'H000', updated, last_run:updated, pending:0, fill_count:1,
    cash:{US:8999, HK:0}, positions:[{symbol:'ORBIT.US',quantity:10,cost:100}],
    history:{US:[{date:'2025-12-01',equity:10000},{date:'2025-12-02',equity:10019}],HK:[]},
    fills:[{symbol:'ORBIT.US',side:'BUY',date:'2025-12-02',quantity:10,price:100,fee:1,
      signal:{date:'2025-12-01',reference:99,requested:10,rule:'ma_cross',fast:98,slow:96}}],
  }];
  return data;
}

function serviceOrigin(address) {
  const url = new URL(address.trim());
  if (url.protocol !== 'https:' || url.username || url.password || url.href !== url.origin + '/') {
    throw Error('origin');
  }
  return url.origin;
}

function connection(address, key) {
  const endpoint = serviceOrigin(address) + '/v1/summary';
  if (/^pt2_[A-Za-z0-9_-]{32}$/.test(key.trim())) {
    return {endpoint, invite: key.trim(), accountInvite: true};
  }
  if (/^pt1_[A-Za-z0-9_-]{22}$/.test(key.trim())) {
    return {endpoint, invite: key.trim()};
  }
  if (!/^[A-Za-z0-9_-]{32,128}$/.test(key.trim())) throw Error('token');
  return { endpoint, key: key.trim() };
}

function fresh(section, now) {
  return ['ok', 'partial'].includes(section?.status) && Date.parse(section.expires_at) > now;
}

function validate(data) {
  if (data?.schema !== 'prism.desk.v1' || !Number.isFinite(Date.parse(data.generated)) ||
      !data.daily || !data.watch || !data.research) throw Error('schema');
  for (const market of Object.values(data.daily.markets ?? {})) {
    for (const row of market.rows) {
      if (typeof row.symbol !== 'string' || !Number.isFinite(row.score) ||
          !Number.isFinite(row.change_20_pct) || !Array.isArray(row.strengths) ||
          !Array.isArray(row.risks)) throw Error('row');
    }
  }
  for (const list of [data.watch.stocks, data.watch.news]) {
    if (list != null && (!Array.isArray(list) || list.some(r => !r || typeof r !== 'object'))) {
      throw Error('watch');
    }
  }
  return data;
}

function breadth(daily, now, market) {
  if (!fresh(daily, now)) return null;
  const counts = [0, 0, 0];
  for (const key of ['US', 'HK']) {
    if (market !== '全部' && market !== key) continue;
    const group = daily.markets?.[key];
    if (group?.status !== 'ok') continue;
    for (const row of group.rows) counts[1 - Math.sign(row.change_20_pct)]++;
  }
  return counts.some(Boolean) ? counts : null;
}

function validBrief(row, generated) {
  const at = Date.parse(row?.at), end = Date.parse(row?.expires_at);
  return row?.status === 'ok' && typeof row.at === 'string' && typeof row.expires_at === 'string' &&
    at <= generated && end > at && end - at <= 18*3600000 &&
    typeof row.session === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(row.session) &&
    Date.parse(row.session+'T00:00:00Z') <= at && at - Date.parse(row.session+'T00:00:00Z') < 42*3600000 &&
    typeof row.source === 'string' && /^[A-Za-z0-9][A-Za-z0-9_.-]{0,47}$/.test(row.source) &&
    ['ratio','forward'].includes(row.adjust) && Number.isSafeInteger(row.total) && row.total > 0 &&
    [row.candidates,row.downside].every(n => Number.isInteger(n) && n >= 0 && n <= row.total) &&
    typeof row.trend_up === 'boolean' && typeof row.volatility_warning === 'boolean';
}

function closeBriefs(data, now, market = '全部') {
  const lines = [];
  for (const code of ['US','HK']) {
    const row = data.close_briefs?.[code];
    if (!row || (market !== '全部' && code !== market)) continue;
    const label = code === 'US' ? '美股' : '港股';
    if (!validBrief(row, Date.parse(data.generated)) || !fresh(row, now)) {
      lines.push(label+'收盘简报已过期或待核实。');
      continue;
    }
    const flags = [];
    if (!row.trend_up) flags.push('基准未确认上行');
    if (row.volatility_warning) flags.push('基准波动偏高或历史不足');
    if (row.downside) flags.push(row.downside+' 只的历史样本第 10 百分位收益低于 -10%');
    lines.push(label+' · '+row.session+' · '+row.source+' · '+(row.adjust === 'ratio' ? '等比前复权' : '供应商前复权'),
      '研究 '+row.total+' 只，'+(row.candidates ? row.candidates+' 只待复核' : '暂无候选，继续观望')+'。',
      ...flags);
  }
  return lines.join('\n');
}

module.exports = { demoDesk, sample, serviceOrigin, connection, fresh, validate, breadth, closeBriefs, validBrief };
