# prism-trader 短线盯盘框架（Muse 个人空间部署指南）

本目录为在 **Muse 个人空间（Spaces 与云端持久化虚拟机）** 中运行 `prism-trader` 短线个股盯盘与多源实时新闻模块提供轻量入口、最小依赖清单、数据契约和安全边界说明。

## 1. 模块架构与轻量边界

短线盯盘包位于 `src/prism_trader/watch/`，已与全仓回测引擎（`nautilus-trader`、`duckdb`、`pandas`、`numpy`、`pyarrow`）完全解耦：

- `config/watch.toml`：首次部署从 config/watch.example.toml 复制并自行配置，已从版本控制排除。用户维护的关注标的、计划价位（低吸区间、突破位、止盈位、止损位）、盘中异动阈值与关键词配置。
- `src/prism_trader/watch/config.py`：读取与校验 `config/watch.toml`（纯标准库）。
- `src/prism_trader/watch/news.py`：聚合 5 个信息源并去重分类（长桥官方公告、东方财富 7×24 快讯、华尔街见闻 7×24 电报、东方财富个股搜索、Google News 中文 RSS；美股标的自动补充 Yahoo News）。
- `src/prism_trader/watch/monitor.py`：拉取长桥实时行情、分钟线技术指标（纯标准库 EMA5/EMA20/RSI14/量比）与盘中资金净流入，计算触价提醒与冷却去重，落盘至 `data/watch_state.json`。
- `src/prism_trader/watch/journal.py`：自动把每次新触发的提醒与突发新闻以 JSONL 持久化到 `data/watch_events.jsonl`，同时在 `data/watch_daily_closes.json` 维护轻量日线收盘缓存（零 DuckDB 依赖），在云端也能自动回填历史事件基准价并计算 +1/+3/+5 个交易日收益与胜率。
- `src/prism_trader/watch/__main__.py`：专供云端轻量环境与 AI Agent 调用的独立命令行入口，支持 JSON 与 Markdown 简报双格式输出。

## 2. 在 Muse 虚拟机中的快速初始化

要求 Python 3.12 及以上版本，无需安装重型回测依赖：

```bash
git clone https://github.com/CodingLossy/prism-trader.git
cd prism-trader
python3 -m venv .venv
source .venv/bin/activate
pip install -r muse/requirements-watch.txt
```

在项目根目录创建 `.env`（或通过 Muse 加密环境变量注入）：

```env
LONGBRIDGE_APP_KEY=...
LONGBRIDGE_APP_SECRET=...
LONGBRIDGE_ACCESS_TOKEN=...
LONGBRIDGE_LANGUAGE=zh-CN
# 若云端虚拟机限制 WebSocket 或要求统一走出口代理，只需增加下面两行，无需打代码补丁：
LONGBRIDGE_QUOTE_TRANSPORT=http
PRISM_NEWS_ALL_PROXY=system
```

说明：
- `LONGBRIDGE_QUOTE_TRANSPORT=http`（或 `PRISM_QUOTE_TRANSPORT=http`）：将长桥行情、K 线、资金流和公告全部切为纯 HTTPS REST 拉取，避免云端防火墙拦截 WebSocket 长连接。
- `PRISM_NEWS_ALL_PROXY=system`（或显式填 `http://127.0.0.1:7890`）：让东方财富、华尔街见闻、Google News 和 Yahoo 全部 5 个新闻通道统一跟随容器 `HTTP_PROXY`/`HTTPS_PROXY` 出口代理；也可按需用 `PRISM_DIRECT_NEWS_PROXY`（国内源）和 `PRISM_NEWS_PROXY`（海外源）分别指定。
- 若尚未填入长桥凭证，可先用 `--news-only` 参数验证新闻通道。

## 3. 安全与权限边界（硬性约定）

1. **只盯盘与提醒，不自动下单**：Muse 空间仅负责行情监控、新闻抓取、状态更新和向用户推送简报，不得在未获用户逐笔确认的情况下执行任何买入或卖出下单操作。
2. **最小凭证权限**：注入到 Muse 环境的 `LONGBRIDGE_*` 凭证只用于只读行情与公告查询（或模拟盘），禁止把具备实盘交易权限的凭证交由自动化循环任务调用。
3. **密钥脱敏**：`doctor` 命令仅返回凭证是否已配置的布尔值，日志、简报与空间卡片中严禁回显任何 API Key、Secret 或 Token。
4. **新闻可溯源**：每条播报给用户的新闻或公告都必须保留原始来源、发布时间（北京时间）和原文链接，不得编造或改写未出现的数据。

## 4. 常用命令（供 Muse Agent / Cron 直接调用）

所有命令均在仓库根目录运行（若已执行 `pip install --no-deps -e .`，可省略 `PYTHONPATH=src`）：

| 用途 | 命令 |
|---|---|
| 环境、配置与各新闻/行情接口自检（JSON） | `PYTHONPATH=src python -m prism_trader.watch doctor --check-network --json` |
| 查看当前 `config/watch.toml` 计划（JSON） | `PYTHONPATH=src python -m prism_trader.watch plan --json` |
| 安全修改或新增个股短线计划（支持同步真实持仓股数与成本价） | `PYTHONPATH=src python -m prism_trader.watch plan-set --symbol DEMO.US --holding-shares 10 --avg-cost 100 --buy-zone 95,99 --take-profit 115 --stop-loss 90 --json` |
| 安全移除个股短线计划 | `PYTHONPATH=src python -m prism_trader.watch plan-rm --symbol 2723.HK --json` |
| 执行一次完整扫描并输出 JSON | `PYTHONPATH=src python -m prism_trader.watch scan --json` |
| 执行一次完整扫描并输出 Markdown 简报 | `PYTHONPATH=src python -m prism_trader.watch scan --brief` |
| 零凭证纯新闻扫描测试（JSON） | `PYTHONPATH=src python -m prism_trader.watch scan --news-only --json` |
| 只读读取最近一次快照（不联网） | `PYTHONPATH=src python -m prism_trader.watch status --json` |
| 只读输出最新 Markdown 简报（不联网） | `PYTHONPATH=src python -m prism_trader.watch brief` |
| 事件复盘账本统计（JSON / Markdown） | `PYTHONPATH=src python -m prism_trader.watch review --json` |

## 5. `data/watch_state.json` 输出契约

每次运行 `scan` 后，结果会落盘到 `data/watch_state.json`，Muse 空间卡片可直接消费以下核心字段：

- `scan_at`：本次扫描的北京时间（`YYYY-MM-DD HH:MM:SS`）。
- `bar_period`：分钟 K 线技术指标周期（默认 `Min_15`）。
- `stocks[]`：每只标的的卡片对象：
  - 基本信息：`symbol`、`name`、`market`、`currency`、`lot_size`、`thesis`
  - 实时行情：`last_price`、`prev_close`、`open`、`high`、`low`、`chg_pct`、`volume`、`turnover`、`net_inflow`
  - 计划区间：`plan.buy_zone`、`plan.breakout`、`plan.take_profit`、`plan.stop_loss`、`plan.intraday_move_pct`、`plan.max_notional`、`plan.holding_shares`、`plan.avg_cost`
  - 真实持仓估值（有持仓时非空）：`holding.shares`、`holding.avg_cost`、`holding.cost_basis`、`holding.market_value`、`holding.unrealized_pnl`、`holding.unrealized_pnl_pct`
  - 判定结果：`zone_status`（`触发止损` / `到达止盈` / `突破关注位` / `进入低吸区` / `观察区间` / `无行情`）、`alerts[]`
  - 短线技术位：`technicals.trend`、`technicals.ema5`、`technicals.ema20`、`technicals.rsi14`、`technicals.vol_ratio`、`technicals.volume_spike`、`technicals.sparkline`
- `new_alerts[]`：本轮**首次触发或冷却到期后新产生**的提醒（已自动按 `alert_cooldown_minutes` 和已读新闻 ID 去重）。当该数组非空时才需要主动推送给用户。
- `active_alerts[]`：本轮处于激活状态的全部提醒。
- `news[]`：去重后按时间倒序排列的最新新闻与港交所公告列表，每条包含 `id`、`symbol`、`source`、`title`、`url`、`published_at`、`category`（`官方公告` / `7x24快讯` / `财经资讯`）、`sentiment`（`利好` / `利空` / `中性`）、`tags[]`、`summary`。
- `alert_history[]`：最近保留的 40 条历史提醒记录。

## 6. 建议的调度节奏与分级提醒规则

针对港股标的（`100.HK`、`9863.HK`、`2723.HK`），建议按北京时间（UTC+8）安排后台任务：

- **港股盘中（周一至周五 09:30–12:00、13:00–16:00）**：每 5 至 10 分钟运行一次 `scan --json`，若 `new_alerts` 非空则立即汇总推送。
- **盘前（08:45–09:25）与盘后（16:15–21:00）**：每 30 分钟运行一次，重点关注港交所盘后公告和突发 7×24 快讯。
- **优先级分层**：
  1. 最高优先级（立即提醒）：`kind` 为 `STOP_LOSS`、`TAKE_PROFIT`、`BREAKOUT`、`BUY_ZONE`、`NEW_FILING`。
  2. 次高优先级（即时简讯）：`kind` 为 `INTRADAY_MOVE`、`VOLUME_SPIKE` 或 `category == "7x24快讯"`。
  3. 汇总播报：其余利好/利空财经报道按盘前、午间、盘后合并展示在空间看板中。
