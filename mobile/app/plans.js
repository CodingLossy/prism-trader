// Shared product catalogue. Never accept a plan from a market snapshot or imported file.
const tiers = ['free', 'pro', 'custom'];
const plans = {
  free: { zh: '免费版', en: 'Free', monthly: 0, yearly: 0 },
  pro: { zh: '基础版', en: 'Pro', monthly: 39, yearly: 299 },
  custom: { zh: '定制版', en: 'Custom', monthly: 199, yearly: 1999, startingAt: true },
};

// IDs remain stable when labels change. A plan includes the tiers before it.
const features = [
  ['market.daily', 'free', 'available', '研究日报与榜单', 'Research summaries and rankings'],
  ['market.watch', 'free', 'available', '自选盯盘与公告', 'Watchlists and filings'],
  ['portfolio.local', 'free', 'available', '本机持仓、估值与组合备份', 'Local holdings, valuations and portfolio backups'],
  ['risk.local', 'free', 'available', '本地风险预算与熔断', 'Local risk budgets and safety limits'],
  ['research.backtest', 'free', 'available', '本地回测、模拟盘与样本外验证', 'Local backtests, paper trading and validation'],
  ['research.screen', 'free', 'available', '六因子筛选', 'Six-factor screening'],
  ['ai.local', 'free', 'available', '本地问答与只读 MCP', 'Local Q&A and read-only MCP'],
  ['journal.basic', 'free', 'available', '投资日记与手动复盘', 'Journal and manual reviews'],
  ['journal.backup', 'free', 'available', '日记备份与恢复', 'Journal backup and restore'],
  ['mobile.personal', 'free', 'available', '个人版离线导入与私人服务连接', 'Offline imports and private connections in Personal'],
  ['data.byok', 'free', 'available', '自带行情密钥、私人配对与快照同步', 'Bring your own data key, private pairing and snapshot sync'],
  ['deploy.local', 'free', 'available', 'Docker 演示与本地部署', 'Docker demo and local setup'],
  ['analog.basic', 'free', 'available', '相似走势与基础概率扇形图', 'Historical matches and basic fan charts'],
  ['market.regime', 'free', 'available', '基础市场环境指标', 'Basic market regime indicators'],
  ['study.local', 'free', 'available', '本地组合风险、事件与复盘摘要', 'Local risk, event and journal summaries'],
  ['analog.multifactor', 'pro', 'planned', '多维走势匹配与跨股检索', 'Multi-factor and cross-stock matching'],
  ['analog.simulation', 'pro', 'planned', '概率校准与情景模拟', 'Probability calibration and simulations'],
  ['risk.contribution', 'pro', 'planned', '多组合风险对比与相关性热图', 'Multi-portfolio risk comparisons and correlation maps'],
  ['risk.stress', 'pro', 'planned', '尾部风险与历史压力测试', 'Tail risk and historical stress tests'],
  ['market.regime_model', 'pro', 'planned', '市场状态模型', 'Market regime models'],
  ['ai.events', 'pro', 'planned', 'AI 事件影响与财报解读', 'AI event and earnings analysis'],
  ['journal.automated', 'pro', 'planned', '自动复盘与行为分析报告', 'Automated reviews and behavior reports'],
  ['sync.managed', 'pro', 'planned', '托管式多设备同步', 'Managed multi-device sync'],
  ['analog.weights', 'custom', 'planned', '自定义匹配模型与权重', 'Custom matching models and weights'],
  ['risk.scenarios', 'custom', 'planned', '定制压力测试场景', 'Custom stress scenarios'],
  ['ai.private', 'custom', 'planned', '私有模型与知识库集成', 'Private models and knowledge bases'],
  ['team.workflow', 'custom', 'planned', '团队协作与定制报告', 'Team workflows and tailored reports'],
  ['deploy.private', 'custom', 'planned', '专属部署与数据源适配', 'Managed private deployment and data integration'],
].map(([id, tier, status, zh, en]) => ({ id, tier, status, zh, en }));

function price(tier, cycle, language = 'zh') {
  if (!tiers.includes(tier) || !['monthly', 'yearly'].includes(cycle)) throw Error('Invalid plan or cycle');
  const plan = plans[tier];
  const amount = plan[cycle];
  const annual = cycle === 'yearly';
  if (language === 'en') {
    return (plan.startingAt ? 'From ' : '') + 'CNY ' + amount + (amount ? annual ? '/year' : '/month' : '');
  }
  return '¥' + amount + (plan.startingAt ? ' 起' : '') + (amount ? annual ? ' / 年' : ' / 月' : '');
}

// This is a client display decision, never a substitute for authorization on a paid API.
function entitlement(id, tier = 'free') {
  const feature = features.find(f => f.id === id);
  if (!feature) return { included: false, available: false };
  const level = Math.max(0, tiers.indexOf(tier));
  const required = tiers.indexOf(feature.tier);
  const included = required >= 0 && level >= required;
  return { included, available: included && feature.status === 'available' };
}

function additions(tier) {
  return features.filter(feature => feature.tier === tier)
    .map(feature => ({ ...feature, ...entitlement(feature.id, tier) }));
}

module.exports = { tiers, plans, features, price, entitlement, additions };
