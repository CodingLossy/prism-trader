const { breadth, fresh, closeBriefs } = require('./desk');

const examples = ['榜单涨跌分布', '美股有哪些风险', '港股排名', '数据状态', '收盘简报'];
const help = '可以查询榜单涨跌、排名、风险、资讯和数据状态。查询单股请写完整代码，例如 ORBIT.US 的风险。';

// Derive every reply from the current snapshot so expiry and refresh also apply to answers.
function answer(question, data, now) {
  const q = question.trim().toUpperCase();
  if (!q || /买入|卖出|下单|推荐|预测|目标价|明天|明日|该买|能买|止损|止盈/.test(q)) return help;
  const symbols = [...new Set(q.match(/[A-Z0-9.-]+\.(?:US|HK)\b/g) || [])];
  const [symbol] = symbols;
  if (!symbol && /[A-Z]|\d{3,}/.test(q)) return help;
  const us = q.includes('美股') || symbol?.endsWith('.US');
  const hk = q.includes('港股') || symbol?.endsWith('.HK');
  if (symbols.length > 1 || (us && hk && symbol)) return '请每次查询一个股票代码，并核对所属市场。';
  const market = us && !hk ? 'US' : hk && !us ? 'HK' : '全部';
  const matches = code => symbol ? code === symbol :
    market === '全部' || String(code).endsWith('.' + market);
  const { daily, watch, research } = data;
  if (!symbol && /简报|收盘复核|观望原因/.test(q)) {
    return closeBriefs(data, now, market) || '暂无收盘简报，请同步已完成的节点研究。';
  }
  if (/数据状态|过期|同步|时效/.test(q)) {
    return [daily, watch, research].map((part, i) => {
      const status = fresh(part, now) ? (part.status === 'ok' ? '有效' : '部分可用') : '不可用或已过期';
      return ['每日研究', '盯盘', '研究同步'][i] + ' · ' + status +
        (part?.at ? '  ' + part.at : '');
    }).join('\n');
  }
  if (/新闻|公告|资讯/.test(q)) {
    if (!fresh(watch, now)) return '盯盘快照缺失或过期，无法展示资讯。';
    const items = (watch.news || []).filter(item => matches(item.symbol)).slice(0, 3);
    if (items.length && /解读/.test(q)) {
      const prompts = items.map(item => {
        const focus = /订单|合同/.test(item.title) ? '核对合同金额、履约时间和收入确认条件' :
          /资本预算|投资|扩产/.test(item.title) ? '核对资金来源、支出计划和现金流影响' :
          /业绩|财报|季度/.test(item.title) ? '区分经常性利润与一次性项目，核对同比口径' :
          '核对公告原文、生效日期和影响范围';
        return [item.symbol, item.source, item.title, '核查提示 · ' + focus].filter(Boolean).join(' · ');
      });
      return ['盯盘快照 · ' + watch.at, '仅按标题匹配，未读取公告原文。', ...prompts].join('\n');
    }
    return ['盯盘快照 · ' + watch.at, ...(items.length ? items.map(item =>
      [item.symbol, item.source, item.published_at, item.title].filter(Boolean).join(' · ')) :
      ['快照中未找到匹配资讯。'])].join('\n');
  }
  if (!/排名|榜单|风险|涨跌|涨幅|跌幅|评分|优势|入榜/.test(q)) return help;
  if (!fresh(daily, now)) return '日报缺失或过期，无法展示榜单。';
  const lines = ['每日研究 · ' + daily.at];
  if (daily.halted) lines.push('模拟盘熔断，暂停候选。');
  if (daily.status === 'partial') lines.push('日报仅部分可用。');
  if (!symbol && /涨跌|分布/.test(q)) {
    const counts = breadth(daily, now, market);
    lines.push(counts ? market + '榜单近 20 个交易日上涨 ' + counts[0] +
      '、持平 ' + counts[1] + '、下跌 ' + counts[2] + '。仅统计有效入榜记录。' : '没有有效排名。');
  } else {
    for (const key of ['US', 'HK']) {
      if (market !== '全部' && key !== market) continue;
      const group = daily.markets?.[key];
      const label = key === 'US' ? '美股' : '港股';
      if (group?.status !== 'ok') {
        lines.push(label + '暂无有效排名。');
        continue;
      }
      const rows = group.rows.filter(row => matches(row.symbol));
      lines.push([label, group.session].filter(Boolean).join(' · '));
      if (!rows.length) lines.push('当前榜单没有该标的。');
      for (const row of rows) {
        lines.push((row.rank ? '#' + row.rank + ' ' : '') + row.symbol + ' · ' +
          row.score + ' 分 · 20 日涨跌 ' + row.change_20_pct.toFixed(2) + '%');
        if (symbol || /优势|入榜/.test(q)) lines.push('优势 · ' + (row.strengths.join('、') || '未列出'));
        if (symbol || /风险|入榜/.test(q)) lines.push('风险 · ' + (row.risks.join('、') || '未列出'));
      }
    }
  }
  return lines.join('\n');
}

module.exports = { answer, examples };
