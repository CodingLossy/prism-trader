// Keep the demo independent of the collector, account and network.
function sample(now = Date.now()) {
  const at = new Date(now).toISOString();
  const expires_at = new Date(now + 3600000).toISOString();
  const base = { status: 'ok', at, expires_at };
  const rows = [
    ['ORBIT.US', 87, 6.42, 108.62, 1.26, '订单增长', '估值偏高', '轨道科技公布季度订单数据'],
    ['BAY.US', 72, -2.16, 52.31, -0.84, '现金流稳定', '成本上升', '海湾能源更新年度资本预算'],
    ['00000.HK', 81, 3.78, 34.5, 0.32, '毛利率改善', '汇率波动', '云帆工业披露海外业务进展'],
  ].map(([symbol, score, change_20_pct, price, change_pct, strength, risk, event]) =>
    ({ symbol, score, change_20_pct, price, change_pct, strengths: [strength], risks: [risk], event }));
  return {
    schema: 'prism.desk.v1', generated: at, study: require('./study').demoStudy(at, expires_at),
    daily: { ...base, halted: false, markets: {
      US: { status: 'ok', rows: rows.slice(0, 2).map((r, i) => ({...r, rank: i + 1})) },
      HK: { status: 'ok', rows: [{...rows[2], rank: 1}] },
    } },
    watch: { ...base, stocks: rows.map(r => ({ ...r, expires_at, quote_at: at })),
      news: rows.map(r => ({ symbol: r.symbol, title: r.event, source: '虚构公告' })) },
    research: { ...base, total: 60, usable: 54, gaps: 6, blocked: 2 },
  };
}

function connection(address, key) {
  const url = new URL(address.trim());
  if (url.protocol !== 'https:' || url.username || url.password || url.href !== url.origin + '/') {
    throw Error('origin');
  }
  if (/^pt2_[A-Za-z0-9_-]{32}$/.test(key.trim())) {
    return {endpoint: url.origin + '/v1/summary', invite: key.trim(), accountInvite: true};
  }
  if (/^pt1_[A-Za-z0-9_-]{22}$/.test(key.trim())) {
    return {endpoint: url.origin + '/v1/summary', invite: key.trim()};
  }
  if (!/^[A-Za-z0-9_-]{32,128}$/.test(key.trim())) throw Error('token');
  return { endpoint: url.origin + '/v1/summary', key: key.trim() };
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

module.exports = { sample, connection, fresh, validate, breadth };
