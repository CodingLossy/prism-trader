/* Prism Trader 前端渲染与交互逻辑（只读看板） */

let dashboardData = null;
let watchData = null;
let currentWatchNewsFilter = "ALL";
let currentMarketFilter = "ALL";
let watchSort = { key: null, dir: -1 };

const MARKET_LABEL = { US: "美股", HK: "港股" };
const CURVE_COLORS = { strategy: "#a7f3d0", bh: "#bae6fd" };

function newsUrl(value) {
  if (typeof value !== "string" || !/^https?:\/\//i.test(value)) return "";
  try {
    const url = new URL(value);
    return url.username || url.password ? "" : url.href;
  } catch {
    return "";
  }
}

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

/* 后端传来的收益率都是小数（0.0156 = 1.56%） */
function fmtPct(v, digits = 2) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
  const num = Number(v) * 100;
  const sign = num > 0 ? "+" : "";
  return `${sign}${num.toFixed(digits)}%`;
}

function fmtPrice(v, currency) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
  const prefix = currency === "HKD" ? "HK$" : "$";
  return `${prefix}${Number(v).toFixed(2)}`;
}

function toneClass(v) {
  const num = Number(v);
  if (num > 0) return "tone-up";
  if (num < 0) return "tone-down";
  return "tone-flat";
}

function buildSparkline(values) {
  const vals = (values || []).filter((v) => v !== null);
  if (vals.length < 2) return "";
  const w = 120;
  const h = 28;
  const min = Math.min(...vals);
  const max = Math.max(...vals);
  const span = max - min || 1;
  const points = vals
    .map((v, i) => `${((i / (vals.length - 1)) * w).toFixed(1)},${(h - 3 - ((v - min) / span) * (h - 6)).toFixed(1)}`)
    .join(" ");
  const stroke = vals[vals.length - 1] >= vals[0] ? "#a7f3d0" : "#fca5a5";
  return `<svg class="sparkline-svg" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true">
    <polyline fill="none" stroke="${stroke}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" points="${points}" />
  </svg>`;
}

function emptyState(text) {
  return `<div class="empty-state">${esc(text)}</div>`;
}

/* ------------------------------------------------------------ 顶部与概览 */

function renderHeader(data) {
  const ov = data.overview;
  document.getElementById("desk-title").textContent = data.meta.title;
  document.getElementById("trade-date-pill").textContent = data.meta.latest_close
    ? `最新收盘 ${data.meta.latest_close}`
    : "本地库无数据";
  document.getElementById("generated-at").textContent = `读取于 ${data.meta.generated_at}`;

  const parts = ov.index_moves.map((m) => `${m.name} ${fmtPct(m.chg_1d)}`);
  ov.markets.forEach((m) => parts.push(`${MARKET_LABEL[m.market]} ${m.up}/${m.total} 上涨`));
  document.getElementById("market-oneliner").textContent = parts.join(" · ") || "本地行情库暂无数据";

  const notices = [];
  if (ov.demo_data) notices.push("当前股票池包含合成的演示数据（source=demo），所有数字都没有参考价值，只用于验证流程。");
  ov.markets
    .filter((m) => m.stale)
    .forEach((m) =>
      notices.push(`${MARKET_LABEL[m.market]}最新数据是 ${m.last_date}，已经 ${m.days_since} 天没更新。请在命令行运行 prism-trader fetch 拉取新数据。`)
    );
  const banner = document.getElementById("global-notice");
  banner.hidden = notices.length === 0;
  banner.innerHTML = notices.map((n) => `<div>${esc(n)}</div>`).join("");
}

function renderOverview(data) {
  const ov = data.overview;
  const lg = data.ledger;
  const tiles = ov.markets.map(
    (m) => `
    <div class="kpi-tile">
      <div class="kpi-label">${MARKET_LABEL[m.market]}上涨 · ${esc(m.last_date)}</div>
      <div class="kpi-value">${m.up} / ${m.total}</div>
      <div class="kpi-sub ${toneClass(m.avg_chg)}">平均 ${fmtPct(m.avg_chg)}</div>
    </div>`
  );
  tiles.push(`
    <div class="kpi-tile">
      <div class="kpi-label">通过检验的假设</div>
      <div class="kpi-value">${lg.passed} / ${lg.hypotheses.length}</div>
      <div class="kpi-sub">累计试验 ${lg.total_trials} 组参数</div>
    </div>`);
  const signalCount = data.signals.reduce((n, g) => n + g.items.filter((i) => i.changed).length, 0);
  tiles.push(`
    <div class="kpi-tile">
      <div class="kpi-label">今日状态变化</div>
      <div class="kpi-value ${signalCount ? "tone-up" : ""}">${signalCount} 个</div>
      <div class="kpi-sub">下一交易日开盘执行</div>
    </div>`);
  document.getElementById("overview-kpis").innerHTML = tiles.join("");

  document.getElementById("index-moves").innerHTML = ov.index_moves
    .map(
      (m) => `
      <div class="index-chip">
        <span class="stock-title">${esc(m.name)}</span>
        <span class="price-num">${fmtPrice(m.last_close, m.currency)}</span>
        <span class="${toneClass(m.chg_1d)}">${fmtPct(m.chg_1d)}</span>
      </div>`
    )
    .join("");

  const macroEl = document.getElementById("macro-moves");
  if (macroEl) {
    const macroList = ov.macro || [];
    macroEl.hidden = !macroList.length;
    macroEl.innerHTML = macroList
      .map((m) => {
        const valTxt = m.value === null ? "—" : `${Number(m.value).toFixed(2)}${m.unit === "%" ? "%" : ""}`;
        const chgTxt = m.chg === null ? "" : `${m.chg >= 0 ? "+" : ""}${Number(m.chg).toFixed(2)}`;
        return `
        <div class="index-chip" title="FRED ${esc(m.series_id)} · ${esc(m.obs_date)}">
          <span class="stock-title">${esc(m.name)}</span>
          <span class="price-num">${esc(valTxt)}</span>
          <span class="stock-code">${esc(chgTxt)} · ${esc(m.obs_date)}</span>
        </div>`;
      })
      .join("");
  }

  document.getElementById("overview-footnote").innerHTML = `
    <span>来源：data/market.duckdb（${esc(ov.data_sources.join(", ") || "无")}）· 股票池 ${esc(data.meta.pool)}</span>`;
}

/* ------------------------------------------------------------ 今日信号 */

function renderSignals(groups) {
  const stack = document.getElementById("signals-stack");
  if (!groups.length) {
    stack.innerHTML = emptyState(
      "台账里还没有通过样本外检验的假设，所以没有可用的信号。按 README 的研究流程登记并检验一个假设后，这里才会出现信号。"
    );
    return;
  }
  stack.innerHTML = groups
    .map((g) => {
      const head = `
        <div class="edition-header">
          <div class="edition-title-wrap">
            <h3 class="edition-title">${esc(g.id)} · ${esc(g.strategy)}</h3>
            <span class="edition-badge">检验通过 ${esc(g.tested_range[0])} ~ ${esc(g.tested_range[1])}</span>
            ${g.demo_data ? `<span class="edition-badge badge-warn">检验用的是演示数据</span>` : ""}
          </div>
          <span class="edition-focus">${esc(g.title)}</span>
        </div>`;
      if (g.unsupported) return `<div class="edition-block">${head}${emptyState(g.unsupported)}</div>`;
      const isGlobalTsmom = g.strategy_kind === "global_tsmom";
      const isLowVol = g.strategy_kind === "low_vol_defense";
      const displayItems = isLowVol
        ? g.items.filter((s) => (s.target_weight || 0) > 0 || s.in_basket)
        : g.items;
      const cards = displayItems
        .map((s) => {
          if (isLowVol) {
            const wPct = s.target_weight ? `${(s.target_weight * 100).toFixed(1)}%` : "0.0%";
            const pillTxt = s.target_weight > 0 ? `配置 ${wPct}` : "现金防守";
            const pillCls = s.target_weight > 0 ? "action-buy" : "action-watch";
            const volVal = s.realized_vol !== null && s.realized_vol !== undefined ? `${(s.realized_vol * 100).toFixed(1)}%` : "—";
            const gapVal = s.gap_to_trend !== null && s.gap_to_trend !== undefined ? fmtPct(s.gap_to_trend, 1) : "—";
            return `
            <article class="rec-card ${s.changed ? "is-pinned" : ""}">
              <div class="rec-card-top">
                <div class="rec-stock-info">
                  <span class="stock-title">${esc(s.name)}</span>
                  <span class="stock-code">${esc(s.symbol)}</span>
                  ${s.vol_rank ? `<span class="pin-tag">低波 #${s.vol_rank}</span>` : ""}
                </div>
                <span class="action-pill ${pillCls}">${esc(pillTxt)}</span>
              </div>
              <div class="rec-levels">
                <div class="level-cell"><span class="level-k">最新收盘</span><span class="level-v">${fmtPrice(s.last_close, s.currency)}</span></div>
                <div class="level-cell"><span class="level-k">目标权重</span><span class="level-v">${esc(wPct)}</span></div>
                <div class="level-cell"><span class="level-k">${esc(g.params.vol_window)}日波动</span><span class="level-v">${esc(volVal)}</span></div>
                <div class="level-cell"><span class="level-k">距${esc(g.params.trend_days)}日线</span><span class="level-v ${toneClass(s.gap_to_trend)}">${esc(gapVal)}</span></div>
              </div>
              <p class="rec-note">${
                s.next_action ? `<strong>${esc(s.next_action)}</strong> · ` : ""
              }基于 ${esc(s.last_date)} 收盘</p>
            </article>`;
          }
          if (isGlobalTsmom) {
            const wPct = s.target_weight === null || s.target_weight === undefined ? "0.0%" : `${(s.target_weight * 100).toFixed(1)}%`;
            const pillTxt = s.target_weight > 0 ? (s.is_defensive ? `防守 ${wPct}` : `配置 ${wPct}`) : "空仓";
            const pillCls = s.target_weight > 0 ? (s.is_defensive ? "action-watch" : "action-buy") : "action-watch";
            const exVal = s.is_defensive ? "无风险底仓" : fmtPct(s.excess_ret, 1);
            const volVal = s.is_defensive ? "月频调仓" : (s.vol_60d !== null && s.vol_60d !== undefined ? `${(s.vol_60d * 100).toFixed(1)}%` : "—");
            return `
            <article class="rec-card ${s.changed ? "is-pinned" : ""}">
              <div class="rec-card-top">
                <div class="rec-stock-info">
                  <span class="stock-title">${esc(s.name)}</span>
                  <span class="stock-code">${esc(s.symbol)}</span>
                  ${s.rebalance_day ? `<span class="pin-tag">月初调仓日</span>` : (s.changed ? `<span class="pin-tag">权重变动</span>` : "")}
                </div>
                <span class="action-pill ${pillCls}">${esc(pillTxt)}</span>
              </div>
              <div class="rec-levels">
                <div class="level-cell"><span class="level-k">最新收盘</span><span class="level-v">${fmtPrice(s.last_close, s.currency)}</span></div>
                <div class="level-cell"><span class="level-k">目标权重</span><span class="level-v">${esc(wPct)}</span></div>
                <div class="level-cell"><span class="level-k">${esc(g.params.lookback_days)}日超额</span><span class="level-v ${s.is_defensive ? "" : toneClass(s.excess_ret)}">${esc(exVal)}</span></div>
                <div class="level-cell"><span class="level-k">${esc(g.params.vol_window)}日波动</span><span class="level-v">${esc(volVal)}</span></div>
              </div>
              <p class="rec-note">${
                s.next_action ? `<strong>${esc(s.next_action)}</strong> · ` : ""
              }基于 ${esc(s.last_date)} 收盘</p>
            </article>`;
          }
          return `
          <article class="rec-card ${s.changed ? "is-pinned" : ""}">
            <div class="rec-card-top">
              <div class="rec-stock-info">
                <span class="stock-title">${esc(s.name)}</span>
                <span class="stock-code">${esc(s.symbol)}</span>
                ${s.changed ? `<span class="pin-tag">今日变化</span>` : ""}
              </div>
              <span class="action-pill ${s.state === "持有" ? "action-buy" : "action-watch"}">${esc(s.state)}</span>
            </div>
            <div class="rec-levels">
              <div class="level-cell"><span class="level-k">最新收盘</span><span class="level-v">${fmtPrice(s.last_close, s.currency)}</span></div>
              <div class="level-cell"><span class="level-k">${esc(g.params.slow_period)} 日均线</span><span class="level-v">${fmtPrice(s.slow_ma, s.currency)}</span></div>
              <div class="level-cell"><span class="level-k">距均线</span><span class="level-v ${toneClass(s.gap_to_slow)}">${fmtPct(s.gap_to_slow)}</span></div>
              <div class="level-cell"><span class="level-k">已持续</span><span class="level-v">${s.days_in_state} 个交易日</span></div>
            </div>
            <p class="rec-note">${
              s.next_action
                ? `<strong class="${s.state === "持有" ? "tone-up" : "tone-down"}">${esc(s.next_action)}</strong> · `
                : ""
            }基于 ${esc(s.last_date)} 收盘</p>
          </article>`;
        })
        .join("");
      return `<div class="edition-block">${head}<div class="rec-cards-grid">${cards}</div></div>`;
    })
    .join("");
}

/* ------------------------------------------------------------ 检验表现（权益曲线） */

const chartRegistry = new Map();

function buildEquityChart(id, strat, bh) {
  const W = 560;
  const H = 220;
  const pad = { l: 44, r: 12, t: 12, b: 24 };
  const vals = strat.map((p) => p[1]).concat(bh.map((p) => p[1])).filter((v) => v !== null);
  if (strat.length < 2 || !vals.length) return emptyState("数据不足，画不出曲线");
  let min = Math.min(...vals);
  let max = Math.max(...vals);
  const span = max - min || 1;
  min -= span * 0.05;
  max += span * 0.05;
  const n = strat.length;
  const x = (i) => pad.l + (i / (n - 1)) * (W - pad.l - pad.r);
  const y = (v) => pad.t + (1 - (v - min) / (max - min)) * (H - pad.t - pad.b);
  const line = (pts) => pts.map((p, i) => (p[1] === null ? null : `${x(i).toFixed(1)},${y(p[1]).toFixed(1)}`)).filter(Boolean).join(" ");

  const ticks = 4;
  let grid = "";
  for (let k = 0; k <= ticks; k++) {
    const v = min + ((max - min) * k) / ticks;
    grid += `<line class="chart-grid" x1="${pad.l}" x2="${W - pad.r}" y1="${y(v).toFixed(1)}" y2="${y(v).toFixed(1)}" />
      <text class="chart-axis" x="${pad.l - 6}" y="${(y(v) + 3).toFixed(1)}" text-anchor="end">${v.toFixed(2)}</text>`;
  }
  const baseY = y(1);
  const years = [];
  strat.forEach((p, i) => {
    const yr = p[0].slice(0, 4);
    if (!years.length || years[years.length - 1].yr !== yr) years.push({ yr, i });
  });
  const xLabels = years
    .map((o) => `<text class="chart-axis" x="${x(o.i).toFixed(1)}" y="${H - 6}" text-anchor="middle">${o.yr}</text>`)
    .join("");

  chartRegistry.set(id, { strat, bh, x, n, pad, W, H, y });
  return `
    <svg class="equity-svg" id="${id}" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="权益曲线">
      ${grid}
      <line class="chart-base" x1="${pad.l}" x2="${W - pad.r}" y1="${baseY.toFixed(1)}" y2="${baseY.toFixed(1)}" />
      ${xLabels}
      <polyline class="curve-bh" fill="none" stroke="${CURVE_COLORS.bh}" points="${line(bh)}" />
      <polyline class="curve-strat" fill="none" stroke="${CURVE_COLORS.strategy}" points="${line(strat)}" />
      <line class="chart-cursor" x1="0" x2="0" y1="${pad.t}" y2="${H - pad.b}" visibility="hidden" />
      <rect class="chart-hit" x="${pad.l}" y="${pad.t}" width="${W - pad.l - pad.r}" height="${H - pad.t - pad.b}" fill="transparent" />
    </svg>`;
}

function metricRow(label, a, b, fmt, higherIsBetter = true) {
  const better = a !== null && b !== null && (higherIsBetter ? a > b : a < b);
  return `<tr><td class="col-left">${label}</td>
    <td class="col-num ${better ? "tone-up" : ""}">${fmt(a)}</td>
    <td class="col-num">${fmt(b)}</td></tr>`;
}

function renderPerformance(items) {
  const stack = document.getElementById("performance-stack");
  chartRegistry.clear();
  if (!items.length) {
    stack.innerHTML = emptyState("还没有通过检验的假设。");
    return;
  }
  stack.innerHTML = items
    .map((h) => {
      if (h.error) return `<div class="edition-block">${emptyState(`${h.id} 重跑检验段失败：${h.error}`)}</div>`;
      const blocks = h.markets
        .map((m, idx) => {
          const id = `chart-${h.id}-${m.market}`;
          const k = m.metrics;
          const num = (v) => (v === null ? "—" : Number(v).toFixed(2));
          return `
          <div class="sub-glass perf-box">
            <div class="sub-header">
              <h3 class="sub-title">${MARKET_LABEL[m.market]}</h3>
              <div class="chart-legend">
                <span><i style="background:${CURVE_COLORS.strategy}"></i>策略</span>
                <span><i style="background:${CURVE_COLORS.bh}"></i>等权买入持有</span>
              </div>
            </div>
            ${buildEquityChart(id, m.strategy_curve, m.bh_curve)}
            <table class="data-table compact metrics-table">
              <thead><tr><th class="col-left">指标</th><th class="col-num">策略</th><th class="col-num">买入持有</th></tr></thead>
              <tbody>
                ${metricRow("总收益", k.total_return, k.bh_total_return, (v) => fmtPct(v, 1))}
                ${metricRow("年化收益", k.cagr, k.bh_cagr, (v) => fmtPct(v, 1))}
                ${metricRow("夏普", k.sharpe, k.bh_sharpe, num)}
                ${metricRow("最大回撤", k.max_drawdown, k.bh_max_drawdown, (v) => fmtPct(v, 1))}
                <tr><td class="col-left">成交笔数</td><td class="col-num">${k.trades}</td><td class="col-num">—</td></tr>
              </tbody>
            </table>
          </div>`;
        })
        .join("");
      return `
        <div class="edition-block">
          <div class="edition-header">
            <div class="edition-title-wrap">
              <h3 class="edition-title">${esc(h.id)} · ${esc(h.strategy)}</h3>
              <span class="edition-badge">检验段 ${esc(h.range[0])} ~ ${esc(h.range[1])}</span>
              ${h.demo_data ? `<span class="edition-badge badge-warn">演示数据</span>` : ""}
            </div>
            <span class="edition-focus">${esc(h.title)}</span>
          </div>
          <div class="flows-grid">${blocks}</div>
        </div>`;
    })
    .join("");
}

function setupChartHover() {
  const tip = document.getElementById("chart-tooltip");
  document.getElementById("performance-stack").addEventListener("mousemove", (e) => {
    const svg = e.target.closest(".equity-svg");
    if (!svg || !chartRegistry.has(svg.id)) {
      tip.hidden = true;
      return;
    }
    const c = chartRegistry.get(svg.id);
    const rect = svg.getBoundingClientRect();
    const sx = ((e.clientX - rect.left) / rect.width) * c.W;
    const i = Math.max(0, Math.min(c.n - 1, Math.round(((sx - c.pad.l) / (c.W - c.pad.l - c.pad.r)) * (c.n - 1))));
    const cursor = svg.querySelector(".chart-cursor");
    cursor.setAttribute("x1", c.x(i));
    cursor.setAttribute("x2", c.x(i));
    cursor.setAttribute("visibility", "visible");
    const s = c.strat[i];
    const b = c.bh[i];
    tip.innerHTML = `<div class="tip-date">${esc(s[0])}</div>
      <div><i style="background:${CURVE_COLORS.strategy}"></i>策略 ${s[1] === null ? "—" : fmtPct(s[1] - 1, 1)}</div>
      <div><i style="background:${CURVE_COLORS.bh}"></i>买入持有 ${b && b[1] !== null ? fmtPct(b[1] - 1, 1) : "—"}</div>`;
    tip.hidden = false;
    tip.style.left = `${Math.min(e.clientX + 14, window.innerWidth - 180)}px`;
    tip.style.top = `${e.clientY + 14}px`;
  });
  document.getElementById("performance-stack").addEventListener("mouseleave", () => {
    tip.hidden = true;
    document.querySelectorAll(".chart-cursor").forEach((el) => el.setAttribute("visibility", "hidden"));
  });
}

/* ------------------------------------------------------------ 假设台账 */

const CRITERIA_FORMAT = {
  min_sharpe: (v) => `夏普不低于 ${v}`,
  min_excess_cagr: (v) => `年化收益比买入持有高至少 ${fmtPct(v, 1)}`,
  min_return_ratio: (v) => `总收益至少是买入持有的 ${Math.round(v * 100)}%`,
  max_drawdown_floor: (v) => `最大回撤不差于 ${fmtPct(v, 0)}`,
  min_drawdown_improvement: (v) => `回撤比买入持有改善至少 ${Math.round(v * 100)} 个百分点`,
  min_trades: (v) => `成交笔数不少于 ${v}`,
};

function fmtParams(params) {
  return Object.entries(params || {})
    .map(([k, v]) => `${k.replace("_period", "")}=${v}`)
    .join(", ");
}

function statusPill(status) {
  const cls = status === "通过" ? "action-buy" : status === "失败" ? "action-trim" : "action-watch";
  return `<span class="action-pill ${cls}">${esc(status)}</span>`;
}

function renderLedger(lg) {
  document.getElementById("ledger-kpis").innerHTML = `
    <div class="kpi-tile"><div class="kpi-label">登记</div><div class="kpi-value">${lg.hypotheses.length}</div></div>
    <div class="kpi-tile"><div class="kpi-label">已检验</div><div class="kpi-value">${lg.tested}</div></div>
    <div class="kpi-tile"><div class="kpi-label">通过</div><div class="kpi-value tone-up">${lg.passed}</div></div>
    <div class="kpi-tile"><div class="kpi-label">累计试验参数组</div><div class="kpi-value">${lg.total_trials}</div>
      <div class="kpi-sub">试得越多，碰巧通过的概率越大</div></div>`;

  const list = document.getElementById("ledger-list");
  if (!lg.hypotheses.length) {
    list.innerHTML = emptyState("台账是空的。在 research/hypotheses 下写假设文件，然后运行 prism-trader hypo register <编号>。");
    return;
  }
  list.innerHTML = lg.hypotheses
    .map((r) => {
      const d = lg.details[r.id];
      const criteria = Object.entries(d.criteria)
        .map(([k, v]) => `<li>${esc(CRITERIA_FORMAT[k] ? CRITERIA_FORMAT[k](v) : `${k} ${v}`)}</li>`)
        .join("");
      const trials = d.trials
        .map(
          (t) =>
            `<li class="${JSON.stringify(t.params) === JSON.stringify(d.chosen_params) ? "tone-up" : ""}">${esc(
              fmtParams(t.params)
            )} → 得分 ${t.score}</li>`
        )
        .join("");
      const test = d.last_test
        ? [...d.last_test.markets]
            .sort((a, b) => ["US", "HK"].indexOf(a.market) - ["US", "HK"].indexOf(b.market))
            .map(
              (m) => `
              <div class="check-block">
                <div>${MARKET_LABEL[m.market]} ${statusPill(m.passed ? "通过" : "失败")}</div>
                <ul>${m.checks.map((c) => `<li class="${c.passed ? "tone-up" : "tone-down"}">${c.passed ? "✓" : "✗"} ${esc(c.detail)}</li>`).join("")}</ul>
              </div>`
            )
            .join("")
        : `<p class="sub-disclaimer">还没有检验。</p>`;
      return `
        <details class="ledger-item">
          <summary>
            <span class="ledger-id">${esc(r.id)}</span>
            ${statusPill(r.status)}
            <span class="ledger-title">${esc(r.title)}</span>
            <span class="ledger-meta">登记 ${esc(r.registered)} · 试验 ${r.trials} 组${r.retests ? ` · <span class="tone-down">重复检验 ${r.retests} 次</span>` : ""}${r.notes ? ` · 备注 ${r.notes} 条` : ""}${r.demo_data ? " · 演示数据" : ""}</span>
          </summary>
          <div class="ledger-detail">
            <p>${esc(d.statement)}</p>
            ${d.prior_exposure ? `<p class="sub-disclaimer">登记前已知情况：${esc(d.prior_exposure)}</p>` : ""}
            ${(d.notes || [])
              .map((n) => `<div class="notice-banner is-warning ledger-note"><strong>备注 ${esc(n.at)}</strong>：${esc(n.text)}</div>`)
              .join("")}
            <div class="ledger-grid">
              <div><h4>设定</h4><ul>
                <li>股票池 ${esc(d.pool)}${d.pool_symbols ? `（已锁定：${esc(d.pool_symbols.join("、"))}）` : "（未锁定）"}</li>
                <li>训练段 ${esc(d.train[0])} ~ ${esc(d.train[1])}</li>
                <li>检验段 ${esc(d.test[0])} ~ ${esc(d.test[1])}</li>
              </ul><h4>通过标准（每个市场都要满足）</h4><ul>${criteria}</ul></div>
              <div><h4>训练段参数（绿色为选中）</h4><ul>${trials || "<li>还没训练</li>"}</ul></div>
              <div><h4>检验结果${d.last_test && d.last_test.retest ? "（重复检验）" : ""}</h4>${test}</div>
            </div>
          </div>
        </details>`;
    })
    .join("");
}

/* ------------------------------------------------------------ 自选行情 */

function renderWatchlist(rows) {
  let list = rows.filter((s) => currentMarketFilter === "ALL" || s.market === currentMarketFilter);
  if (watchSort.key) {
    const k = watchSort.key;
    list = [...list].sort((a, b) => {
      const va = a[k];
      const vb = b[k];
      if (va === null || va === undefined) return 1;
      if (vb === null || vb === undefined) return -1;
      if (typeof va === "string") return va.localeCompare(vb, "zh") * watchSort.dir;
      return (va - vb) * watchSort.dir;
    });
  }
  document.querySelectorAll("#watchlist-table th.sortable").forEach((th) => {
    th.classList.toggle("sorted-asc", th.dataset.sort === watchSort.key && watchSort.dir === 1);
    th.classList.toggle("sorted-desc", th.dataset.sort === watchSort.key && watchSort.dir === -1);
  });
  document.getElementById("watchlist-tbody").innerHTML = list.length
    ? list
        .map(
          (s) => `
      <tr>
        <td class="col-left"><span>${esc(s.display_code)}</span><span class="market-tag">${esc(s.market)}</span></td>
        <td class="col-left">${esc(s.name)}</td>
        <td class="col-num" title="${esc(s.last_date)} 收盘">${fmtPrice(s.last_close, s.currency)}<div class="cell-sub">${esc(s.last_date.slice(5))}</div></td>
        <td class="col-num ${toneClass(s.chg_1d)}">${fmtPct(s.chg_1d)}</td>
        <td class="col-num ${toneClass(s.ret_20d)}">${fmtPct(s.ret_20d, 1)}</td>
        <td class="col-num ${toneClass(s.ret_60d)}">${fmtPct(s.ret_60d, 1)}</td>
        <td class="col-num ${toneClass(s.ret_250d)}">${fmtPct(s.ret_250d, 1)}</td>
        <td class="col-num ${toneClass(s.from_high_250d)}">${fmtPct(s.from_high_250d, 1)}</td>
        <td class="col-center">${buildSparkline(s.sparkline)}</td>
      </tr>`
        )
        .join("")
    : `<tr><td colspan="9">${emptyState("没有数据")}</td></tr>`;
}

/* ------------------------------------------------------------ 回测记录 */

function renderRuns(runs) {
  const cell = (r, code) => {
    const m = r.markets.find((x) => x.market === code);
    if (!m) return "—";
    return `<span class="${m.total_return > m.bh_return ? "tone-up" : ""}">${fmtPct(m.total_return, 1)}</span> / ${fmtPct(m.bh_return, 1)}`;
  };
  document.getElementById("runs-tbody").innerHTML = runs.length
    ? runs
        .map(
          (r) => `
      <tr>
        <td class="col-left">${esc(r.run_at)}</td>
        <td class="col-left">${esc(r.pool)}</td>
        <td class="col-left">${esc(r.strategy)}${r.demo_data ? ` <span class="market-tag">演示</span>` : ""}</td>
        <td class="col-left">${esc(r.range[0])} ~ ${esc(r.range[1])}</td>
        <td class="col-num">${cell(r, "US")}</td>
        <td class="col-num">${cell(r, "HK")}</td>
      </tr>`
        )
        .join("")
    : `<tr><td colspan="6">${emptyState("还没有回测记录。运行 prism-trader backtest 后会出现在这里。")}</td></tr>`;
}

/* ------------------------------------------------------------ 模拟盘与风控（只读） */

function renderPaper(paper) {
  if (!paper) return;
  const ks = paper.kill_switch;
  const acc = paper.local_account;
  const hypoAccts = paper.hypothesis_accounts || {};
  const hypoIds = Object.keys(hypoAccts).sort();
  const lim = paper.limits;
  const ksLabel = !ks.active ? "正常（未触发）" : ks.mode === "close_only" ? "仅允许平仓" : "已熔断停机";
  const ksTone = !ks.active ? "tone-up" : "tone-down";
  const ksSub = ks.active ? ks.reason : "可通过 paper halt 手动熔断";

  const kpiTiles = [
    `<div class="kpi-tile">
      <div class="kpi-label">全局熔断开关</div>
      <div class="kpi-value ${ksTone}">${esc(ksLabel)}</div>
      <div class="kpi-sub">${esc(ksSub)}</div>
    </div>`,
  ];

  if (hypoIds.length) {
    hypoIds.forEach((hid) => {
      const sub = hypoAccts[hid];
      const hasHkPos = (sub.positions || []).some((p) => p.market === "HK") || (sub.pending_orders || []).some((o) => o.market === "HK");
      const usTxt = `$${Number(sub.equity.US).toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
      const subParts = [`现金 $${Number(sub.cash.US).toLocaleString("en-US", { maximumFractionDigits: 0 })}`, `回撤 ${fmtPct(sub.drawdown.US, 1)}`];
      if (hasHkPos || sub.equity.HK !== 800000) {
        subParts.push(`港股 HK$${Number(sub.equity.HK).toLocaleString("en-US", { maximumFractionDigits: 0 })}`);
      }
      kpiTiles.push(`
      <div class="kpi-tile">
        <div class="kpi-label">独立模拟盘 · ${esc(hid)}</div>
        <div class="kpi-value">${usTxt}</div>
        <div class="kpi-sub">${esc(subParts.join(" · "))}</div>
      </div>`);
    });
  } else {
    kpiTiles.push(`
    <div class="kpi-tile">
      <div class="kpi-label">模拟盘美股权益</div>
      <div class="kpi-value">$${Number(acc.equity.US).toLocaleString("en-US", { maximumFractionDigits: 0 })}</div>
      <div class="kpi-sub">现金 $${Number(acc.cash.US).toLocaleString("en-US", { maximumFractionDigits: 0 })} · 回撤 ${fmtPct(acc.drawdown.US, 1)}</div>
    </div>
    <div class="kpi-tile">
      <div class="kpi-label">模拟盘港股权益</div>
      <div class="kpi-value">HK$${Number(acc.equity.HK).toLocaleString("en-US", { maximumFractionDigits: 0 })}</div>
      <div class="kpi-sub">现金 HK$${Number(acc.cash.HK).toLocaleString("en-US", { maximumFractionDigits: 0 })} · 回撤 ${fmtPct(acc.drawdown.HK, 1)}</div>
    </div>`);
  }

  kpiTiles.push(`
    <div class="kpi-tile">
      <div class="kpi-label">回撤自动熔断线</div>
      <div class="kpi-value">${fmtPct(lim.max_drawdown_halt, 0)}</div>
      <div class="kpi-sub">触发后切换为 ${esc(lim.auto_halt_mode)}</div>
    </div>`);
  document.getElementById("paper-kpis").innerHTML = kpiTiles.join("");

  const posTbody = document.getElementById("paper-positions-tbody");
  const sources = hypoIds.length
    ? hypoIds.map((hid) => ({ tag: hid, data: hypoAccts[hid] }))
    : [{ tag: "", data: acc }];
  const posRows = [];
  const pendingRows = [];
  sources.forEach(({ tag, data }) => {
    const tagBadge = tag ? `<span class="market-tag">${esc(tag)}</span> ` : "";
    (data.positions || []).forEach((p) => {
      posRows.push(`<tr>
            <td class="col-left">${tagBadge}${esc(p.symbol)}</td>
            <td class="col-num">${p.quantity}</td>
            <td class="col-num">${fmtPrice(p.avg_cost, p.currency)}</td>
            <td class="col-num">${fmtPrice(p.market_value, p.currency)}</td>
          </tr>`);
    });
    (data.pending_orders || []).forEach((o) => {
      pendingRows.push(`<tr>
            <td class="col-left">${tagBadge}${esc(o.symbol)} <span class="market-tag">待开盘${o.side === "BUY" ? "买入" : "卖出"}</span></td>
            <td class="col-num">${o.quantity}</td>
            <td class="col-num" title="信号日收盘价，实际按下一交易日开盘价成交">参考 ${fmtPrice(o.ref_price, o.currency)}</td>
            <td class="col-num">信号日 ${esc(o.trade_date)}</td>
          </tr>`);
    });
  });
  posTbody.innerHTML = posRows.length || pendingRows.length
    ? posRows.concat(pendingRows).join("")
    : `<tr><td colspan="4">${emptyState("当前空仓。运行 prism-trader daily 或 paper run --hypo H010 启动前瞻模拟。")}</td></tr>`;

  document.getElementById("paper-limits-list").innerHTML = [
    ["仅允许通过检验的假设", lim.require_passed_hypothesis ? "开启" : "关闭"],
    ["行情最大滞后天数", `${lim.max_data_age_days} 天`],
    ["单标的最大权重", `${Math.round(Number(lim.max_position_weight) * 100)}%`],
    ["单笔金额上限", `US $${Number(lim.max_order_notional.US).toLocaleString()} / HK HK$${Number(lim.max_order_notional.HK).toLocaleString()}`],
    ["单日笔数上限", `${lim.max_daily_orders} 笔`],
    ["单日金额上限", `US $${Number(lim.max_daily_notional.US).toLocaleString()} / HK HK$${Number(lim.max_daily_notional.HK).toLocaleString()}`],
  ]
    .map(([k, v]) => `<div class="limit-row"><span class="limit-k">${esc(k)}</span><span class="limit-v">${esc(v)}</span></div>`)
    .join("");

  const audits = paper.recent_audit || [];
  document.getElementById("paper-audit-badge").textContent = `最近 ${audits.length} 条`;
  const evtLabel = {
    dry_run: "预演",
    paper_run: "例行执行",
    order_submitted: "已提交",
    order_filled: "开盘成交",
    order_cancelled: "未成交",
    order_rejected: "风控拒绝",
    kill_switch_trip: "触发熔断",
    kill_switch_resume: "解除熔断",
    watch_manual_preview: "短线预演",
    watch_manual_order: "短线确认单",
  };
  document.getElementById("paper-audit-list").innerHTML = audits.length
    ? audits
        .map((a) => {
          const isBad = ["order_rejected", "order_cancelled", "kill_switch_trip"].includes(a.event);
          const summary =
            a.event === "dry_run"
              ? `${a.hypothesis_id} (${a.broker}) 计划 ${a.proposed} 笔 · 通过 ${a.approved} / 拒绝 ${a.rejected}`
              : a.event === "paper_run"
              ? `${a.hypothesis_id} (${a.broker}) 信号日 ${a.signal_date || "—"} · 结算 ${a.settled || 0} 笔 / 计划 ${a.proposed || 0} 笔`
              : a.event === "order_submitted"
              ? `${a.side} ${a.symbol} ${a.quantity} 股，参考价 ${a.ref_price}，${a.status === "PENDING_NEXT_OPEN" ? "等待下一交易日开盘成交" : a.status} (${a.order_id})`
              : a.event === "order_filled"
              ? `${a.side} ${a.symbol} ${a.quantity} 股 @ ${a.price}（${a.fill_date} 开盘）${a.status === "PARTIALLY_FILLED" ? " · 现金不足部分成交" : ""}`
              : a.event === "order_cancelled"
              ? `${a.side} ${a.symbol} 未成交：${a.note || ""}`
              : a.event === "order_rejected"
              ? `${a.side} ${a.symbol} ${a.quantity} 股 — ${(a.reasons || []).join("；")}`
              : a.event === "kill_switch_trip"
              ? `模式 ${a.mode} — ${a.reason}`
              : a.event === "watch_manual_preview" || a.event === "watch_manual_order"
              ? `${a.side} ${a.symbol} ${a.quantity} 股 @ ${a.ref_price} (${a.broker})`
              : `已解除熔断（原模式 ${a.prev_mode || "normal"}）`;
          return `<div class="issue-row ${isBad ? "is-rejected" : ""}">
            <span class="stock-code">${esc(evtLabel[a.event] || a.event)}</span>
            <span>${esc((a.at || "").slice(0, 16).replace("T", " "))}</span>
            <span>${esc(summary)}</span>
          </div>`;
        })
        .join("")
    : emptyState("暂无模拟盘或风控审计记录。运行 prism-trader paper plan --hypo H002 后会追加记录。");

  document.getElementById("paper-source-note").textContent = `来源：${paper.sources.risk_config} 与 ${paper.sources.state_dir}`;
}

/* ------------------------------------------------------------ 每日任务与对账 */

function renderDaily(daily) {
  const box = document.getElementById("daily-box");
  const badge = document.getElementById("daily-badge");
  if (!box) return;
  if (!daily) {
    badge.textContent = "未运行";
    box.innerHTML = emptyState("还没有每日任务记录。运行 prism-trader daily，或用 scripts\\register-daily-task.ps1 注册定时任务。");
    return;
  }
  badge.textContent = daily.run_at;
  const recon = (daily.reconcile || [])
    .map((r) =>
      r.message
        ? `<div class="issue-row"><span class="stock-code">对账</span><span>${esc(r.hypothesis_id)}</span><span>${esc(r.message)}</span></div>`
        : `<div class="issue-row ${r.mismatched ? "is-rejected" : ""}"><span class="stock-code">对账</span><span>${esc(r.hypothesis_id)}</span>
           <span>${esc(r.start_date)} 起：一致 ${r.matched} 笔，不一致 ${r.mismatched} 笔 · ${Object.entries(r.equity || {})
             .map(([m, e]) => `${MARKET_LABEL[m] || m}权益差 ${fmtPct(e.diff_pct)}`)
             .join("，")}</span></div>`
    )
    .join("");
  const alerts = (daily.alerts || [])
    .map(
      (a) => `<div class="issue-row ${a.level === "提示" ? "" : "is-rejected"}">
        <span class="stock-code">${esc(a.level)}</span><span>${esc(a.step)}</span><span>${esc(a.message)}</span></div>`
    )
    .join("");
  box.innerHTML =
    `<div class="issue-list">${recon}${alerts || `<div class="issue-row"><span class="stock-code">正常</span><span></span><span>没有需要处理的提醒</span></div>`}</div>`;
}

/* ------------------------------------------------------------ 数据质量 */

function renderDataQuality(dq) {
  const c = dq.issue_counts;
  document.getElementById("data-kpis").innerHTML = `
    <div class="kpi-tile"><div class="kpi-label">股票数</div><div class="kpi-value">${dq.coverage.length}</div></div>
    <div class="kpi-tile"><div class="kpi-label">数据问题（全部批次）</div><div class="kpi-value">${c.total}</div></div>
    <div class="kpi-tile"><div class="kpi-label">小偏差已修正</div><div class="kpi-value">${c.fixed}</div></div>
    <div class="kpi-tile"><div class="kpi-label">拒绝入库</div><div class="kpi-value ${c.rejected ? "tone-down" : ""}">${c.rejected}</div></div>`;

  document.getElementById("coverage-tbody").innerHTML = dq.coverage
    .map(
      (r) => `<tr>
        <td class="col-left">${esc(r.symbol)}</td><td class="col-left">${esc(r.name)}</td>
        <td class="col-num">${r.bars}</td><td class="col-left">${esc(r.first_date)} ~ ${esc(r.last_date)}</td>
        <td class="col-num">${r.batches}</td></tr>`
    )
    .join("");

  document.getElementById("batches-tbody").innerHTML = dq.batches
    .map(
      (b) => `<tr>
        <td class="col-left">${esc(b.ingested_at)}</td>
        <td class="col-left">${esc(b.source)}${b.source === "demo" ? ` <span class="market-tag">假数据</span>` : ""}</td>
        <td class="col-num">${b.rows_written}</td>
        <td class="col-num ${b.rows_rejected ? "tone-down" : ""}">${b.rows_rejected}</td></tr>`
    )
    .join("");

  document.getElementById("issues-badge").textContent = `最近 ${dq.recent_issues.length} 条`;
  document.getElementById("issue-list").innerHTML = dq.recent_issues.length
    ? dq.recent_issues
        .map(
          (i) => `<div class="issue-row ${i.issue.includes("已修正") ? "" : "is-rejected"}">
            <span class="stock-code">${esc(i.symbol)}</span>
            <span>${esc(i.trade_date || "")}</span>
            <span>${esc(i.issue)}</span></div>`
        )
        .join("")
    : emptyState("没有数据问题记录。");

  const flags = dq.flags || [];
  document.getElementById("flags-badge").textContent = `${dq.flag_count || 0} 条`;
  document.getElementById("flag-list").innerHTML = flags.length
    ? flags
        .map(
          (f) => `<div class="issue-row ${f.kind === "长桥缺失" ? "is-rejected" : ""}">
            <span class="stock-code">${esc(f.symbol)}</span>
            <span>${esc(f.trade_date)}</span>
            <span>${esc(f.kind)}：${esc(f.detail)}</span></div>`
        )
        .join("")
    : emptyState("没有可疑数据标记。运行 prism-trader xcheck 用腾讯数据核对。");
}

/* ------------------------------------------------------------ 加载与交互 */

function renderAll(data) {
  dashboardData = data;
  renderHeader(data);
  renderOverview(data);
  renderSignals(data.signals);
  renderPerformance(data.performance);
  renderLedger(data.ledger);
  renderWatchlist(data.watchlist);
  renderRuns(data.runs);
  renderPaper(data.paper);
  renderDaily(data.daily);
  renderDataQuality(data.data_quality);
}

async function fetchDashboard(refresh = false) {
  const res = await fetch(refresh ? "/api/dashboard?refresh=1" : "/api/dashboard", { cache: "no-store" });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error || `HTTP ${res.status}`);
  return body;
}

function setupInteractions() {
  // 1. 板块折叠
  document.querySelectorAll("[data-collapsible]").forEach((panel) => {
    const header = panel.querySelector(".panel-header");
    if (!header) return;
    header.addEventListener("click", () => {
      const collapsed = panel.classList.toggle("is-collapsed");
      header.setAttribute("aria-expanded", String(!collapsed));
    });
  });

  // 2. 自选行情市场切换
  document.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      currentMarketFilter = btn.dataset.market || "ALL";
      document.querySelectorAll(".seg-btn").forEach((b) => {
        const active = b === btn;
        b.classList.toggle("active", active);
        b.setAttribute("aria-selected", String(active));
      });
      if (dashboardData) renderWatchlist(dashboardData.watchlist);
    });
  });

  // 3. 自选行情表头排序（再点一次反向）
  document.querySelectorAll("#watchlist-table th.sortable").forEach((th) => {
    th.addEventListener("click", () => {
      const key = th.dataset.sort;
      watchSort = watchSort.key === key ? { key, dir: -watchSort.dir } : { key, dir: -1 };
      if (dashboardData) renderWatchlist(dashboardData.watchlist);
    });
  });

  // 4. 重新读取本地库
  const refreshBtn = document.getElementById("refresh-all-btn");
  const refreshLabel = refreshBtn.querySelector("span");
  refreshBtn.addEventListener("click", async () => {
    refreshBtn.disabled = true;
    refreshLabel.textContent = "读取中...";
    try {
      renderAll(await fetchDashboard(true));
      await refreshWatchPanel();
      refreshLabel.textContent = "已更新";
    } catch (err) {
      console.error(err);
      refreshLabel.textContent = "读取失败";
    } finally {
      setTimeout(() => {
        refreshLabel.textContent = "重新读取本地库";
        refreshBtn.disabled = false;
      }, 1200);
    }
  });

  // 5. 导航：点击时展开已折叠的目标板块，滚动时高亮当前板块
  const navLinks = Array.from(document.querySelectorAll(".nav-link"));
  navLinks.forEach((link) => {
    link.addEventListener("click", () => {
      navLinks.forEach((l) => l.classList.toggle("active", l === link));
      const panel = document.getElementById(link.dataset.target);
      if (panel && panel.classList.contains("is-collapsed")) {
        panel.classList.remove("is-collapsed");
        panel.querySelector(".panel-header")?.setAttribute("aria-expanded", "true");
      }
    });
  });
  const sections = Array.from(document.querySelectorAll("section.panel"));
  const updateActiveNav = () => {
    let activeId = sections[0]?.id;
    if (window.scrollY > 80) {
      for (const sec of sections) if (sec.getBoundingClientRect().top <= 140) activeId = sec.id;
    }
    navLinks.forEach((l) => l.classList.toggle("active", l.dataset.target === activeId));
  };
  updateActiveNav();

  // 6. 返回顶部
  const backBtn = document.getElementById("back-to-top");
  window.addEventListener(
    "scroll",
    () => {
      backBtn.classList.toggle("visible", window.scrollY > 300);
      updateActiveNav();
    },
    { passive: true }
  );
  backBtn.addEventListener("click", () => window.scrollTo({ top: 0, behavior: "smooth" }));

  // 7. 权益曲线悬浮查看
  setupChartHover();

  // 8. 短线盯盘手动刷新
  const watchRefreshBtn = document.getElementById("refresh-watch-btn");
  if (watchRefreshBtn) {
    watchRefreshBtn.addEventListener("click", async () => {
      watchRefreshBtn.disabled = true;
      watchRefreshBtn.textContent = "读取中...";
      try {
        await refreshWatchPanel();
      } finally {
        watchRefreshBtn.textContent = "刷新盯盘状态";
        watchRefreshBtn.disabled = false;
      }
    });
  }
}

/* ------------------------------------------------------------ 短线盯盘与实时新闻 */

async function fetchWatch() {
  const res = await fetch("/api/watch", { cache: "no-store" });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

async function fetchWatchReview() {
  const res = await fetch("/api/watch/review", { cache: "no-store" });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

function fmtInflow(v, currency) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
  const num = Number(v);
  const abs = Math.abs(num);
  const sign = num > 0 ? "+" : "";
  const unit = currency === "HKD" ? "HK$" : "$";
  if (abs >= 1e8) return `${sign}${unit}${(num / 1e8).toFixed(2)}亿`;
  if (abs >= 1e4) return `${sign}${unit}${(num / 1e4).toFixed(0)}万`;
  return `${sign}${unit}${num.toFixed(0)}`;
}

function watchStatusBadge(status) {
  if (status === "触发止损") return `<span class="w-badge is-danger">${esc(status)}</span>`;
  if (status === "落入低吸区间" || status === "突破关注位" || status === "到达止盈") {
    return `<span class="w-badge is-good">${esc(status)}</span>`;
  }
  return `<span class="w-badge is-neutral">${esc(status || "观察区间")}</span>`;
}

function renderPriceGauge(stock) {
  const p = stock.plan || {};
  const px = stock.last_price;
  const pts = [p.stop_loss, p.buy_zone?.[0], p.buy_zone?.[1], p.breakout, p.take_profit, px].filter(
    (x) => x !== null && x !== undefined && Number.isFinite(Number(x))
  );
  if (pts.length < 2) return "";
  const lo = Math.min(...pts) * 0.98;
  const hi = Math.max(...pts) * 1.02;
  const pos = (v) => `${Math.max(0, Math.min(100, ((v - lo) / (hi - lo || 1)) * 100)).toFixed(1)}%`;

  const buyBand =
    p.buy_zone && p.buy_zone.length === 2
      ? `<div class="gauge-buyzone" style="left:${pos(p.buy_zone[0])};width:${Math.max(2, ((p.buy_zone[1] - p.buy_zone[0]) / (hi - lo || 1)) * 100).toFixed(1)}%" title="低吸区间 ${p.buy_zone[0]} - ${p.buy_zone[1]}"></div>`
      : "";
  const pin = (val, cls, label) =>
    val ? `<span class="gauge-pin ${cls}" style="left:${pos(val)}" title="${label} ${val}"></span>` : "";

  return `
    <div class="watch-gauge-wrap">
      <div class="watch-gauge-track">
        ${buyBand}
        ${pin(p.stop_loss, "pin-stop", "止损")}
        ${pin(p.breakout, "pin-break", "突破")}
        ${pin(p.take_profit, "pin-tp", "止盈")}
        ${pin(px, "pin-now", "当前价")}
      </div>
      <div class="watch-plan-levels">
        <span>止损 <b>${p.stop_loss ?? "—"}</b></span>
        <span>低吸 <b>${p.buy_zone ? `${p.buy_zone[0]}~${p.buy_zone[1]}` : "—"}</b></span>
        <span>突破 <b>${p.breakout ?? "—"}</b></span>
        <span>止盈 <b>${p.take_profit ?? "—"}</b></span>
      </div>
    </div>`;
}

function renderWatchNewsList(w) {
  const listEl = document.getElementById("watch-news-list");
  const filterEl = document.getElementById("watch-news-filters");
  if (!listEl || !filterEl) return;

  const syms = ["ALL", ...(w.stocks || []).map((s) => s.symbol)];
  filterEl.innerHTML = syms
    .map((s) => {
      const label = s === "ALL" ? "全部" : s;
      const active = currentWatchNewsFilter === s ? "active" : "";
      return `<button type="button" class="watch-filter-btn ${active}" data-sym="${esc(s)}">${esc(label)}</button>`;
    })
    .join("");
  filterEl.querySelectorAll(".watch-filter-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      currentWatchNewsFilter = btn.dataset.sym || "ALL";
      renderWatchNewsList(w);
    });
  });

  const news = (w.news || []).filter(
    (n) => currentWatchNewsFilter === "ALL" || n.symbol === currentWatchNewsFilter
  );
  if (!news.length) {
    listEl.innerHTML = emptyState("暂无新闻记录。运行 `uv run prism-trader watch --once` 即可拉取实时新闻与港交所公告。");
    return;
  }

  listEl.innerHTML = news
    .slice(0, 24)
    .map((n) => {
      const sentCls = n.sentiment === "利好" ? "is-good" : n.sentiment === "利空" ? "is-danger" : "is-neutral";
      const catCls = n.category === "官方公告" ? "is-filing" : n.category === "7x24快讯" ? "is-flash" : "is-neutral";
      const tags = (n.tags || [])
        .map((t) => `<span class="news-tag">#${esc(t)}</span>`)
        .join("");
      const url = newsUrl(n.url);
      const titleHtml = url
        ? `<a class="news-headline" href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(n.title)}</a>`
        : `<span class="news-headline">${esc(n.title)}</span>`;
      return `
        <article class="watch-news-item">
          <div class="news-meta-row">
            <span class="news-sym">${esc(n.symbol)}</span>
            <span class="w-badge ${catCls}">${esc(n.category)}</span>
            <span class="w-badge ${sentCls}">${esc(n.sentiment)}</span>
            <span class="news-source">${esc(n.source)}</span>
            <span class="news-time">${esc(n.published_at)}</span>
          </div>
          ${titleHtml}
          ${n.summary ? `<div class="news-summary">${esc(n.summary)}</div>` : ""}
          ${tags ? `<div class="news-tags-row">${tags}</div>` : ""}
        </article>`;
    })
    .join("");
}

function renderWatchHolding(s) {
  const h = s.holding;
  if (!h || !h.shares) return "";
  const prefix = s.currency === "HKD" ? "HK$" : "$";
  const fmtAmt = (val) => `${prefix}${Number(val).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  const costTxt = h.avg_cost !== null && h.avg_cost !== undefined ? fmtPrice(h.avg_cost, s.currency) : "—";
  const mvTxt = h.market_value !== null && h.market_value !== undefined ? fmtAmt(h.market_value) : "—";
  const hasPnl = h.unrealized_pnl !== null && h.unrealized_pnl !== undefined && h.unrealized_pnl_pct !== null && h.unrealized_pnl_pct !== undefined;
  const pnlSign = hasPnl && Number(h.unrealized_pnl) > 0 ? "+" : (hasPnl && Number(h.unrealized_pnl) < 0 ? "-" : "");
  const pnlTxt = hasPnl ? `${pnlSign}${fmtAmt(Math.abs(Number(h.unrealized_pnl)))} (${fmtPct(h.unrealized_pnl_pct, 1)})` : "—";
  return `
    <div class="watch-holding-strip">
      <span>真实持仓 <b>${Number(h.shares).toLocaleString()} 股</b></span>
      <span>成本 <b>${costTxt}</b></span>
      <span>市值 <b>${mvTxt}</b></span>
      <span>浮盈亏 <b class="${hasPnl ? toneClass(h.unrealized_pnl) : ""}">${pnlTxt}</b></span>
    </div>`;
}

function renderLiveWatch(w) {
  watchData = w;
  const metaEl = document.getElementById("watch-scan-meta");
  const alertsEl = document.getElementById("watch-alerts-box");
  const gridEl = document.getElementById("watch-cards-grid");
  if (!metaEl || !gridEl) return;

  if (!w || (!w.stocks?.length && !w.scan_at)) {
    metaEl.textContent = "尚未配置 config/watch.toml";
    gridEl.innerHTML = emptyState("请在 config/watch.toml 配置关注标的并运行 `uv run prism-trader watch --once`。");
    return;
  }

  metaEl.textContent = w.scan_at
    ? `最近扫描 ${w.scan_at} · 分钟周期 ${w.bar_period || "Min_15"} · 监控 ${(w.stocks || []).length} 只`
    : `已加载 ${(w.stocks || []).length} 只计划标的（尚未执行首次扫描，请运行 uv run prism-trader watch --once）`;

  const alerts = w.active_alerts || [];
  if (alerts.length) {
    alertsEl.hidden = false;
    alertsEl.innerHTML =
      `<div class="watch-alerts-title">当前活跃提醒（${alerts.length}）</div>` +
      alerts
        .slice(0, 8)
        .map((a) => {
          const cls = a.level === "紧急" ? "is-danger" : a.level === "机会" ? "is-good" : "is-warn";
          const url = newsUrl(a.url);
          const link = url ? ` <a href="${esc(url)}" target="_blank" rel="noopener noreferrer">原文 ↗</a>` : "";
          return `<div class="watch-alert-row"><span class="w-badge ${cls}">${esc(a.level)}</span> <b>${esc(a.symbol)}</b> ${esc(a.message)}${link}</div>`;
        })
        .join("");
  } else {
    alertsEl.hidden = true;
    alertsEl.innerHTML = "";
  }

  gridEl.innerHTML = (w.stocks || [])
    .map((s) => {
      const chgVal = s.chg_pct !== null && s.chg_pct !== undefined ? Number(s.chg_pct) / 100 : null;
      const tech = s.technicals || {};
      const spark = buildSparkline(tech.sparkline || []);
      const flowClass = toneClass(s.net_inflow);
      return `
        <div class="watch-card">
          <div class="watch-card-top">
            <div>
              <div class="watch-sym-line">
                <span class="watch-code">${esc(s.symbol)}</span>
                <span class="watch-name">${esc(s.name)}</span>
              </div>
              <div class="watch-sub-line">每手 ${s.lot_size} 股 · 上限 ${Number(s.plan?.max_notional || 0).toLocaleString()} ${esc(s.currency)}</div>
            </div>
            ${watchStatusBadge(s.zone_status)}
          </div>
          <div class="watch-price-row">
            <span class="watch-price">${fmtPrice(s.last_price, s.currency)}</span>
            <span class="watch-chg ${toneClass(chgVal)}">${chgVal !== null ? fmtPct(chgVal) : "—"}</span>
            <div class="watch-spark">${spark}</div>
          </div>
          ${renderWatchHolding(s)}
          <div class="watch-metrics-grid">
            <div><span>${esc(tech.bar_period || "15m")}趋势</span><b>${esc(tech.trend || "—")}</b></div>
            <div><span>RSI14</span><b>${tech.rsi14 ?? "—"}</b></div>
            <div><span>量比</span><b>${tech.vol_ratio ? `${tech.vol_ratio}x` : "—"}</b></div>
            <div><span>盘中净流入</span><b class="${flowClass}">${fmtInflow(s.net_inflow, s.currency)}</b></div>
          </div>
          ${renderPriceGauge(s)}
          ${s.thesis ? `<div class="watch-thesis">${esc(s.thesis)}</div>` : ""}
        </div>`;
    })
    .join("");

  renderWatchNewsList(w);
}

function renderWatchReview(rev) {
  const metaEl = document.getElementById("watch-review-meta");
  const bodyEl = document.getElementById("watch-review-body");
  if (!metaEl || !bodyEl) return;

  if (!rev || !rev.total_events) {
    metaEl.textContent = "总记录 0 条";
    bodyEl.innerHTML = emptyState("暂无事件账本记录。运行短线扫描触发提醒后会自动落盘到 data/watch_events.jsonl。");
    return;
  }

  metaEl.textContent = `总记录 ${rev.total_events} 条 · 已结算 ${rev.evaluated_events} 条 · 待验证 ${rev.pending_events} 条`;
  const kindLabel = {
    STOP_LOSS: "触发止损",
    TAKE_PROFIT: "到达止盈",
    BREAKOUT: "突破关注位",
    BUY_ZONE: "进入低吸区",
    INTRADAY_MOVE: "盘中大涨/大跌",
    VOLUME_SPIKE: "分钟线放量",
    NEW_FILING: "官方公告",
    NEW_NEWS: "新闻/快讯",
  };
  const cell = (avg, wr, n) => {
    if (avg === null || avg === undefined || !n) return `<td class="col-num">—</td>`;
    const wrTxt = wr !== null && wr !== undefined ? `${Math.round(Number(wr) * 100)}%` : "—";
    return `<td class="col-num ${toneClass(avg)}">${fmtPct(avg, 1)}<div class="cell-sub">胜率 ${wrTxt} (n=${n})</div></td>`;
  };
  const rows = Object.entries(rev.by_kind || {})
    .map(
      ([kind, st]) => `
      <tr>
        <td class="col-left">${esc(kindLabel[kind] || kind)} <span class="stock-code">${esc(kind)}</span></td>
        <td class="col-num">${st.events}</td>
        ${cell(st.avg_1d, st.win_rate_1d, st.n_1d)}
        ${cell(st.avg_3d, st.win_rate_3d, st.n_3d)}
        ${cell(st.avg_5d, st.win_rate_5d, st.n_5d)}
      </tr>`
    )
    .join("");
  bodyEl.innerHTML = `
    <table class="data-table compact">
      <thead>
        <tr>
          <th class="col-left">提醒类型</th>
          <th class="col-num">条数</th>
          <th class="col-num">+1 交易日</th>
          <th class="col-num">+3 交易日</th>
          <th class="col-num">+5 交易日</th>
        </tr>
      </thead>
      <tbody>${rows}</tbody>
    </table>`;
}

async function refreshWatchPanel() {
  try {
    renderLiveWatch(await fetchWatch());
  } catch (err) {
    console.warn("读取 /api/watch 失败:", err);
  }
  try {
    renderWatchReview(await fetchWatchReview());
  } catch (err) {
    console.warn("读取 /api/watch/review 失败:", err);
  }
}

async function init() {
  setupInteractions();
  try {
    renderAll(await fetchDashboard(false));
  } catch (err) {
    document.getElementById("market-oneliner").textContent = `读取本地数据失败：${err.message}`;
  }
  await refreshWatchPanel();
  setInterval(refreshWatchPanel, 30000);
}

document.addEventListener("DOMContentLoaded", init);
