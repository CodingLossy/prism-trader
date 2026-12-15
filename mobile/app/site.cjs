const { sample } = require('./desk');
const { tiers, plans, price, additions } = require('./plans');

const repo = 'https://github.com/CodingLossy/prism-trader';
const content = {
  'zh-CN': {
    other: 'English', workflow: '研究流程', support: '技术服务', source: '查看源码',
    title: '记录判断，<br>用证据复盘。',
    intro: '在同一个工作台查看美港股研究榜单、跟踪公告，记下什么情况会推翻你的判断。',
    demo: '打开演示', note: '无需注册 · 虚构数据 · 日记刷新后清空',
    sheet: '市场手记', sample: '虚构样本', score: '研究评分', move: '20 日涨跌', symbol: '标的',
    question: '什么情况会推翻判断？', counter: '如果下季度订单同比下降，就重新审视增长假设。',
    steps: [
      ['看入榜依据', '切换美股和港股，对照评分、风险与公告。评分不代表胜率。'],
      ['写下反证条件', '从榜单选择「记录判断」，把当时的理由和可能推翻它的证据写在一起。'],
      ['回看结果', '在「我的 → 投资日记」里补充证据，将结果标为支持、反驳或证据不足。原始判断保留。'],
    ],
    setup: '在本机运行', setupText: '安装 Docker Compose，在仓库根目录运行下面的命令。浏览器打开 127.0.0.1:8080 即可体验虚构数据。',
    guide: '安装与手机端指南', ai: '使用 MCP 查询研究数据',
    serviceTitle: '需要部署或定制？',
    serviceText: '正在收集私有部署、数据接口适配和团队工作流程的需求。尚未开放付费订购。',
    public: 'GitHub 议题对所有人公开。请勿填写联系方式、密钥、持仓或私人数据。',
    inquiry: '在 GitHub 起草需求', subject: '技术服务需求', template: '希望解决的问题（仅公开信息）\n\n使用环境\n\n预期效果',
    disclaimer: '仅供研究，不提供投资建议或实盘下单。',
  },
  en: {
    other: '中文', workflow: 'Workflow', support: 'Services', source: 'View source',
    title: 'Write it down.<br>Test it later.',
    intro: 'Explore US and Hong Kong stocks, follow company filings and record what would change your mind.',
    demo: 'Try the Chinese demo', note: 'No signup · Fictional data · Notes clear on reload',
    sheet: 'Market notes', sample: 'Fictional data', score: 'Score', move: '20-day change', symbol: 'Symbol',
    question: 'What would change my mind?', counter: 'Revisit the growth thesis if orders fall year over year next quarter.',
    steps: [
      ['Read the evidence', 'Compare the scores, risks and announcements for each market. Scores do not measure the probability of a gain.'],
      ['Record a thesis', 'Select 记录判断 next to a symbol. Write down why you hold a view and what evidence would challenge it.'],
      ['Review the outcome', 'Open 我的 → 投资日记 and record whether the evidence supports or contradicts your thesis, or remains inconclusive. Your original note stays intact.'],
    ],
    setup: 'Run it locally', setupText: 'Install Docker Compose, then run this command from the repository root. Visit 127.0.0.1:8080 to explore the demo with fictional data.',
    guide: 'Installation and mobile guide (Chinese)', ai: 'MCP guide (Chinese)',
    serviceTitle: 'Need help with setup?',
    serviceText: 'We’re collecting requests for private deployments, data integrations and team workflows. Paid plans are not available yet.',
    public: 'GitHub issues are public. Leave out contact details, credentials, holdings and private data.',
    inquiry: 'Draft a public GitHub issue', subject: 'Technical services request', template: 'Problem to solve (public details only)\n\nEnvironment\n\nDesired outcome',
    disclaimer: 'Research only. No investment advice or live order execution.',
  },
};

function renderPlans(lang) {
  const en = lang === 'en';
  const locale = en ? 'en' : 'zh';
  const notes = en
    ? ['Available across the project. Some tools require desktop or Personal.', 'Includes Free. Additional tools are planned.', 'Includes Pro. Bespoke development quoted separately.']
    : ['覆盖整个项目，部分功能需电脑端或个人版。', '包含免费版，以下为新增功能规划。', '包含基础版，独立定制开发另行报价。'];
  return `<section id="plans" aria-labelledby="plans-heading">
    <h2 id="plans-heading">${en ? 'Compare plans' : '版本与权益'}</h2>
    <p>${en ? 'Local tools remain free. Pro and Custom prices are indicative only. No subscriptions or payments are available.'
      : '现有本地功能继续免费。基础版与定制版仅展示参考价格，暂未开放订阅和支付。'}</p>
    <div class="tiers">${tiers.map((id, i) => {
      const free = id === 'free';
      const items = additions(id);
      const label = free ? (en ? 'Available' : '当前可用') : (en ? 'Planned' : '规划中');
      return `<div class="tier">
        <h3>${plans[id][locale]} <small>${label}</small></h3>
        <strong>${price(id, 'monthly', locale)}</strong>
        ${free ? '' : `<small>${price(id, 'yearly', locale)}</small>`}
        <p>${notes[i]}</p>
        <details>
          <summary>${en ? 'View features' : '查看权益'} (${items.length})</summary>
          <ul>${items.map(item => `<li>${item[locale]}${free && !item.available ?
            (en ? ' (planned)' : '（规划中）') : ''}</li>`).join('')}</ul>
        </details>
        ${free ? `<a href="demo.html">${content[lang].demo} →</a>` :
          `<a href="#services">${en ? 'Share a request' : '反馈需求'} ↓</a>`}
      </div>`;
    }).join('')}</div>
  </section>`;
}

function renderSite(lang, icon) {
  const t = content[lang];
  const other = lang === 'en' ? 'index.html' : 'en.html';
  const params = new URLSearchParams({title: t.subject, body: t.public + '\n\n' + t.template});
  const groups = sample(0).daily.markets;
  const rows = Object.values(groups).flatMap(group => group.rows);
  const lines = rows.map(({symbol, score, change_20_pct: move}) => `
    <tr><th scope="row">${symbol}</th>
    <td><meter min="0" max="100" value="${score}" aria-hidden="true"></meter>${score}</td>
    <td class="${move < 0 ? 'down' : 'up'}">${move > 0 ? '+' : ''}${move.toFixed(2)}%</td></tr>`).join('');
  return `<!doctype html>
<html lang="${lang}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self'; style-src 'self'; connect-src 'none'; base-uri 'none'; form-action 'none'">
  <meta name="referrer" content="no-referrer">
  <meta name="description" content="${t.intro}">
  <title>Prism Trader · ${t.sheet}</title>
  <link rel="stylesheet" href="site.css">
  <link rel="icon" href="${icon}">
  <link rel="alternate" hreflang="zh-CN" href="index.html">
  <link rel="alternate" hreflang="en" href="en.html">
</head>
<body>
  <header><strong><img src="${icon}" width="36" height="36" alt="">Prism Trader</strong>
    <nav><a href="#workflow">${t.workflow}</a><a href="#plans">${lang === 'en' ? 'Plans' : '套餐'}</a><a href="#services">${t.support}</a>
      <a href="${other}" lang="${lang === 'en' ? 'zh-CN' : 'en'}">${t.other}</a></nav>
  </header>
  <main>
    <section class="hero">
      <div>
        <p class="kicker">US &nbsp; / &nbsp; HK &nbsp; · &nbsp; PRISM TRADER</p>
        <h1>${t.title}</h1>
        <p class="intro">${t.intro}</p>
        <div class="actions"><a class="primary" href="demo.html">${t.demo} <span aria-hidden="true">→</span></a>
        <a href="${repo}">${t.source} ↗</a></div>
        <small>${t.note}</small>
      </div>
      <article>
        <div class="mast"><h2>${t.sheet}</h2><span>${t.sample}</span></div>
        <table><thead><tr><th>${t.symbol}</th><th>${t.score}</th><th>${t.move}</th></tr></thead>
          <tbody>${lines}</tbody></table>
        <div class="note"><strong>ORBIT.US &nbsp; / &nbsp; ${t.question}</strong><p>${t.counter}</p></div>
      </article>
    </section>
    <section id="workflow" aria-label="${t.workflow}">
      ${t.steps.map(([title, description], i) => `<div><b>0${i+1}</b><h2>${title}</h2><p>${description}</p></div>`).join('')}
    </section>
    ${renderPlans(lang)}
    <section class="bottom">
      <div><h2>${t.setup}</h2><p>${t.setupText}</p>
        <code>docker compose up --build -d --wait</code>
        <a href="${repo}/blob/main/mobile/app/README.md">${t.guide} ↗</a><br>
        <a href="${repo}#只读-mcp-服务器让-ai-查数据看回测">${t.ai} ↗</a>
      </div>
      <div id="services"><h2>${t.serviceTitle}</h2><p>${t.serviceText}</p>
        <small>${t.public}</small>
        <a href="${repo}/issues/new?${params.toString().replaceAll('&', '&amp;')}">${t.inquiry} ↗</a>
      </div>
    </section>
  </main>
  <footer>Prism Trader &nbsp; · &nbsp; ${t.disclaimer}</footer>
</body></html>`;
}

module.exports = { renderSite };
