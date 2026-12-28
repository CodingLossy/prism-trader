# <img src="src/prism_trader/dashboard/static/assets/prism.png" width="36" alt=""> Prism Trader

在电脑上验证美股和港股研究假设，在手机上看日报、自选动态和数据时效。可让 AI 通过只读 MCP 查询研究结果。

**每日研究代理** 用 `uv run prism-trader daily-agent --pool default --market US --preview` 预览本地研究库的候选清单、观望原因和历史验证结果。支持 CSV 和 Parquet，正式记录按市场和收盘日保存，不下单。[运行方法、筛选规则与局限](docs/daily-agent.md)

**代理模拟账户** 用 `uv run prism-trader agent-paper --market US` 只读查看模拟资金、持仓、交易和基准收益。显式加 `--settle` 才结算正式研究记录。美股与港股各自使用 100 万当地货币，支持导出离线 SVG 图表。[结算步骤、费用和限制](docs/agent-paper.md)

**策略验证与收益归因** 用 `uv run prism-trader agent-performance --market US` 核对已结算账户的风险、收益来源和成本。另可用 `agent-backtest` 分段回放历史策略，独立评估留出期。[回测命令、样本外验证和指标解释](docs/agent-validation.md)

**自动复盘** 用 `uv run prism-trader agent-review --market US` 对照原始预测和模拟平仓收益。查看近邻与基线误差、扣费后胜负和不同波动环境的表现。已连接 MCP 的 AI 客户端可用 `review_agent` 解读汇总。[使用说明与隐私范围](docs/agent-review.md)

**收盘任务与提醒** 可按美股、港股分别安排日线更新、决策、模拟结算、绩效统计和复盘。推送默认关闭。先按[调度说明](docs/agent-daily.md)配置，再用 `uv run prism-trader agent-daily --market US` 预览。

> **采集机升级前请备份**。本版停止跟踪 `config/watch.toml`。在每台旧机器拉取或切换分支前，先把该文件复制到仓库外的私人目录。更新后恢复到原路径，再启动盯盘和研究同步。旧版本切换回来时可能覆盖本地文件。历史提交仍包含旧配置。

## 版本与权益

当前所有已提供的本地功能继续免费，包括个人版连接、日记备份及恢复。打开手机或 Web 应用的「头像设置 → 会员权益」，可对比免费版、基础版和定制版。中英文首页也提供套餐对比。付费权益仍在规划，价格仅供讨论，不接受付款或开通试用。[权益配置与后续接入](docs/plans.md)

## 免账户体验

**个人行情与手机同步** 可在采集机使用自带的通用行情 API Key 或长桥个人凭据下载日线，通过一次性配对码让个人版 App 读取研究快照，并可用自托管账户管理设备。[接口格式、配对与更新步骤](docs/private-sync.md)

**可选云功能（开发中）** 个人版已支持云账户登录、查看会话与套餐、手动加密备份和恢复自选与持仓。默认关闭，依赖单独的云服务。原有自托管、离线和演示功能保持独立。[使用条件与密钥保管](docs/cloud-client.md)

**本地日频研究** 可用虚构数据试跑，也可用 `uv run prism-trader daily-check --daily-file data/bars.csv` 检查自己的复权日线。走势、雷达、组合风险、事件研究和日记复盘支持同一份 CSV 或 Parquet 文件。[文件格式、示例命令与数据完整性](docs/daily-research.md)

**手机研究面板** 在 App 的「今日 → 每日简报」中切换日报、雷达、走势、风险、事件和复盘。Web 及 Preview 使用虚构样本。个人版可用下方命令在采集机导出研究快照，再从「演示 · 连接」选择文件。请使用新的目标文件名，保管好明文文件。[更多选项及隐私范围](mobile/README.md#研究面板)

```sh
uv run python -m prism_trader.mobile_api --study AAPL.US --study 700.HK --form 10-Q --export-json research.prism.json
```

已有本地行情库时，可用 `uv run prism-trader analog AAPL.US` 查看本股历史基准、15 个相似片段、20 日收益分布与滚动误差。详见[计算口径和验证结果](research/analog_validation.md)。

**在线体验（免下载）** 直接在浏览器打开 [中文首页](https://prism.lossy.top/)、[English homepage](https://prism.lossy.top/en.html) 或 [交互演示](https://prism.lossy.top/demo)，无需安装环境或配置券商账户。

**Docker 快速体验** 在仓库根目录运行以下命令，然后打开[中文首页](http://127.0.0.1:8080/)、[English homepage](http://127.0.0.1:8080/en.html) 或[直接试用](http://127.0.0.1:8080/demo.html)。点「首页」中的「记录判断」试用决策日记，或在「AI 助手」查询榜单。演示只用虚构数据，刷新页面会清空演示日记。

```sh
docker compose up --build -d --wait
```

运行 `docker compose down` 停止演示。镜像仅包含静态网页，无需配置券商账户，不运行私人采集机。详见 [Docker 与 GitHub Pages 部署](mobile/app/README.md#部署静态演示)。

**浏览器预览** 在电脑上安装 Node.js 24，在仓库根目录运行以下命令。预览只展示虚构数据，无需券商密钥、Python 后端或手机。

```sh
cd mobile/app
npm ci
npm run web
```

**iOS 和 Android** 在上面的命令中将最后一行换为 `npm start`，用兼容 Expo SDK 58 的客户端扫码。详见[手机安装与私人连接](mobile/app/README.md)。

**Android 安装包** [下载与安装说明](docs/native-preview.md)。Prism Preview 只提供虚构数据。Prism Personal 首次打开也是演示，点右上角「演示 · 连接」，可[离线导入采集机快照](mobile/README.md#离线传到手机)或连接自己的 HTTPS 服务。iOS 现有下载包仅供模拟器演示。

## 授权与发布状态

原创软件代码采用 [Apache License 2.0](LICENSE)。行情、公告、新闻、研究样本及依赖的授权单独核实，详见[第三方说明](THIRD_PARTY.md)。当前仍为开发版本。正式分发前请阅读[发布检查和已知问题](SECURITY.md)及[隐私说明](PRIVACY.md)。

**电脑端** 在仓库根目录按[快速开始](#快速开始)运行演示回测。使用盯盘或研究同步前，将 [watch.example.toml](config/watch.example.toml) 复制为 `config/watch.toml` 并替换虚构标的。已有私人配置请保留。

[手机网页与只读 API](mobile/README.md) · [Muse 轻量部署](muse/README.md) · [研究假设](research/hypotheses)

## 记录并复盘判断

将手机导出的日记备份保存在本地 `data/` 目录，执行 `uv run prism-trader journal-review data/prism-journal-backup.json` 查看已到 20 日复盘期的记录序号和市场汇总。详见[本地复盘口径与隐私限制](research/journal_review_validation.md)。

在手机或 Web 演示的「今日」榜单点「记录判断」，写下依据和能推翻判断的条件。回到「研究 → 投资日记」选择「复盘」，补充实际证据。分布图会分别统计待复盘、支持、反驳和证据不足的条数。

演示日记仅在当前会话保留。私人服务日记保存在手机本地，未加密，不会发给 MCP 或采集机。详见[保存与删除规则](mobile/app/README.md#决策日记)。

## 市场环境雷达

运行 `uv run prism-trader radar` 查看美股和港股各自的趋势、波动分位、回撤和样本池广度。用 `--market HK` 或 `--market US` 单独查询。需要比较波动模型时再加 `--validate`。详见[雷达计算与验证](research/radar_validation.md)。

## 查看组合风险

运行 `uv run prism-trader portfolio-risk` 查看默认八资产等权组合的风险贡献、相关性与尾部损失。也可传入本地权重和假设冲击，详见[使用说明与验证](research/portfolio_risk_validation.md)。进阶只读对比与历史压力测试可使用 `uv run prism-trader portfolio-compare --portfolios portfolios.json` 与 `uv run prism-trader portfolio-stress`，跨股多维走势匹配与情景模拟可使用 `uv run prism-trader analog-pool AAPL.US`，一键导出本地只读综合研报可使用 `uv run prism-trader dossier --out results/dossier.md`。

## 事件影响研究

运行 `uv run prism-trader event-study AAPL.US` 核对本机首次发现后的市场反应。加 `--form 10-Q` 可单独复盘 SEC 历史申报。支持 MCP 的 AI 客户端可以选择 `review_event_study` 结合归档证据解读。详见[事件研究口径与样本限制](research/event_study_validation.md)。

## 用自己的数据提问

手机和浏览器演示打开「AI 助手」，尝试「美股有哪些风险」「港股排名」「榜单涨跌分布」。客户端在本地按关键词查询当前快照，无需模型密钥。浏览器演示只使用虚构数据。

需要 AI 解读时，在[已连接 MCP 的客户端](#只读-mcp-服务器让-ai-查数据看回测)选择 `review_research` 提示词，市场填 `US`、`HK` 或 `ALL`。也可直接提问「只用 research_brief 的 HK 日报，按股票解释评分、风险和缺失证据」。需要本地已经生成有效日报。生成式回答由所选 AI 客户端提供，工具返回的研究内容可能发送给其模型服务，请先确认数据处理设置。

## 系统与采集

美股和港股的量化研究系统。底座是 [NautilusTrader](https://nautilustrader.io)（Rust 核心的事件驱动交易引擎），
数据来自[长桥 OpenAPI](https://open.longbridge.com)，研究纪律参考了 [PrismQuant](https://github.com/Alan-su712/PrismQuant) 的思路。

> 当前已完成第四阶段及扩展能力：**数据层与 Yahoo/腾讯交叉核对、FRED 官方宏观通道、假设登记与样本外检验、只读本地看板、多假设独立模拟盘与硬风控/全局熔断开关、只读 MCP 服务器（20 个工具）、个股短线盯盘与真实持仓/事件复盘、多组合风险对比与历史压力测试、多维跨股相似走势与情景模拟、自动复盘行为分析，以及 Muse 轻量部署套件**。还没有实盘自动下单功能。

## 进阶文档导航

完整的数据采集、核验口径与日常运维命令已拆分为独立手册，便于按需查阅：

- [数据采集、核验与前瞻口径手册](docs/data-and-validation.md)：Windows 每日同步与前瞻结算、自选历史研究、手机研究页、分钟线采样与质量补采、事件样本库与分钟复盘、SEC 与港股财报核对、每日简报、新闻解读、买入风险预算、滚动样本外验证、盘后筛选、前瞻验证及盘中行情质量检查。
- [每日运维、复权方式与常用命令](docs/operations.md)：每日自动运行与模拟盘对账、等比复权说明、常用命令总表、腾讯备用数据源与交叉核对。
- [手机网页与只读 API](mobile/README.md) · [Android/iOS 客户端](docs/native-preview.md) · [Muse 轻量部署](muse/README.md)

## 设计原则

1. **防未来函数**
   - 日线时间戳记在当日收盘时刻（不是 0 点），策略收盘后才能看到当天K线
   - 收盘时产生的信号，**下一个交易日开盘**才成交，按开盘价成交
   - 有测试专门检查：所有成交都发生在开盘时刻
2. **数据可复现**
   - 本地库只追加不覆盖，重新拉取会生成新版本
   - `--as-of` 可以复现任意历史时刻手上的数据（前复权价格会随分红变化，这一点很重要）
   - 入库前做质量检查，坏数据不入库，问题单独记录
3. **先登记，再检验；不删失败记录**
   - 假设写成文件并登记，登记后内容被哈希锁定，不能事后改标准
   - 参数只在训练段上选，检验段只能跑一次
   - 所有登记、训练、检验都追加到台账，好坏都留，能看到总共试了多少次
4. **结果诚实**
   - 每次回测都同时给出"等权买入持有"基准
   - 默认资金等权满仓分配，和基准可以公平比较
   - 计入交易成本：美股 0.05%，港股 0.13%（含 0.1% 印花税），买卖双边都收

## 快速开始

需要 [uv](https://docs.astral.sh/uv/)（Python 包管理器）。

```bash
uv sync                 # 安装依赖（第一次会下载 NautilusTrader，约 100MB）
uv run pytest -q        # 跑测试
```

### 不用账户先跑通（演示数据）

```bash
uv run prism-trader demo-data --start 2016-01-01
uv run prism-trader backtest
```

⚠ 演示数据是随机生成的假行情，结果没有任何意义，只用来确认流程能跑。

### 用长桥真实数据

1. 在 [长桥开发者中心](https://open.longbridge.com) 创建应用，拿到 App Key、App Secret、Access Token
2. 复制 `.env.example` 为 `.env`，填入凭证（`.env` 不会被提交到 Git）
3. 拉数据、跑回测：

```bash
uv run prism-trader fetch --start 2016-01-01          # 默认股票池；拉不复权和前复权两份，并算出等比前复权
uv run prism-trader coverage --issues                 # 看看数据覆盖情况和质量问题
uv run prism-trader backtest                          # 默认均线 20/60
uv run prism-trader backtest --fast 10 --slow 50      # 换参数
uv run prism-trader runs                              # 看历次回测记录
```

长桥免费行情的历史K线**按账户等级每月限量**（100 到 3000 只股票），默认股票池 14 只，够用。

**第一次用真实数据时请检查**：`fetch` 如果提示"日线日期落在周末"，说明长桥返回的时间戳时区和预期不一样，
需要调整 `src/prism_trader/data/longbridge_source.py` 里的 `_trade_date`。

## 研究流程：假设登记与样本外检验

这是这个系统最重要的部分。直接在全部数据上反复调参，调出来的好成绩多半是过拟合。
正确的做法是先把"要验证什么、怎么算通过"写下来，再看结果。

**1. 写假设**：在 `research/hypotheses/` 下新建一个 TOML 文件，参考 `H001`、`H002` 两个示例。
要写清楚：

- 假设内容和用的策略、股票池
- 参数搜索范围 `param_grid`
- 训练段和检验段 `split`（训练段必须完全在检验段之前）
- 复权口径 `adjust = "ratio"`（新假设都应写上，见下文"复权方式"）
- 通过标准 `criteria`，每个市场都要满足全部标准
- `prior_exposure`：登记前是否已经看过相关结果，诚实写

可用的通过标准：

| 标准 | 含义 |
| --- | --- |
| `min_sharpe` | 夏普不低于 |
| `min_excess_cagr` | 年化收益减买入持有年化收益，不低于 |
| `min_return_ratio` | 总收益 / 买入持有总收益，不低于 |
| `max_drawdown_floor` | 最大回撤不比这个更差（负数，如 -0.25） |
| `min_drawdown_improvement` | 回撤比买入持有改善至少（如 0.05 = 5 个百分点） |
| `min_trades` | 成交笔数不少于 |

**2. 登记、训练、检验**：

```bash
uv run prism-trader hypo register H002   # 登记，锁定文件内容
git add research && git commit -m "登记假设 H002"   # 提交，让登记时间有据可查

uv run prism-trader hypo train H002      # 只用训练段选参数，可以反复跑
uv run prism-trader hypo test H002       # 用选出的参数在检验段跑一次，判定通过/失败
uv run prism-trader hypo list            # 台账总览：登记了几个、试了多少组、通过几个
```

规则：

- 登记后改了文件，训练和检验都会拒绝执行。要改就复制成新编号重新登记
- 检验段只能用一次。`--force` 可以重跑，但台账会标记为"重复检验"
- 台账 `research/ledger.jsonl` 只追加，**应该提交到 Git**

## 本地网页看板

```
uv run prism-trader dashboard --open
```

浏览器打开 http://127.0.0.1:8765 。看板是**只读**的：不写台账、不下单、不从长桥拉数据。

| 板块 | 内容 | 数据来源 |
| --- | --- | --- |
| 概览 | 最新收盘、涨跌分布、数据是否过期 | 本地行情库 |
| 今日信号 | 只来自**通过样本外检验**的假设，按最新收盘判断持有还是空仓 | 台账 + 行情库 |
| 检验表现 | 通过的假设在检验段的权益曲线，对比等权买入持有，可悬浮查看 | 重跑检验段（只读） |
| 假设台账 | 所有假设，失败的也保留，点开看标准、参数和逐条判定 | research/ledger.jsonl |
| 自选行情 | 股票池收益率、距一年高点，点表头排序 | 本地行情库 |
| 回测记录 | 命令行 backtest 的最近 10 次（探索性，未经检验） | results/runs.jsonl |
| 模拟盘风控 | 全局熔断开关状态、模拟盘持仓、风控阈值与近期审计日志（只读） | config/risk.toml + data/paper/ |
| 数据质量 | 覆盖范围、入库批次、被修正和被拒绝的K线 | 本地行情库 |

## 模拟盘、硬风控与全局熔断开关

第三阶段把通过样本外检验的假设接到模拟盘调仓流程，默认采用预演模式（不下单），必须经过全部硬风控校验才允许提交：

```bash
uv run prism-trader paper status                        # 查看熔断开关与模拟盘账户状态
uv run prism-trader paper plan --hypo H002              # 预演调仓并逐笔检查风控（不下单）
uv run prism-trader paper run --hypo H002 --execute     # 本地模拟盘提交风控通过的订单
uv run prism-trader paper halt --reason "盘中异常波动"   # 立即触发全局熔断（可加 --close-only 仅允许平仓）
uv run prism-trader paper resume --confirm              # 显式确认后解除全局熔断
uv run prism-trader paper check-longbridge              # 只读检查长桥模拟盘凭证（硬编码 enable_papertrading=True）
```

风控阈值统一配置在 `config/risk.toml`：
- 仅允许 `research/ledger.jsonl` 中通过样本外检验的假设驱动下单
- 行情过期检查、股票池白名单、港股整手校验、单笔金额上限、单标的最大权重、单日笔数与单日金额上限、同日幂等防重复下单
- 账户较峰值回撤触及阈值时自动触发全局熔断；每次预演、通过、拒绝与熔断操作都只追加写入 `data/paper/audit.jsonl`
- 长桥模拟盘通道（`--broker longbridge`）只读取 `.env` 里的 `LONGBRIDGE_PAPER_*` 专用凭证，**不会**用实盘的 `LONGBRIDGE_*` 凭证代替；并且在代码中硬编码 `enable_papertrading=True`，服务端还会再校验一次凭证是否属于模拟账户

**成交口径与回测一致**，模拟盘结果才能和样本外检验对照：

- 收盘后产生信号，订单在**下一个交易日开盘**成交。本地模拟盘提交后先进入"待开盘成交"队列，等行情库拉到下一交易日数据后，再运行一次 `paper run --execute` 按开盘价结算
- 开盘跳空高开导致现金不够时，按整手减量成交，不会透支
- 仓位规则和回测相同：每只股票的开仓金额 = 该市场起始资金 × 98% ÷ 该市场股票数；信号翻多且空仓时买入，信号翻空时全部卖出，中途不补仓
- 因此 `max_position_weight` 默认为 1.0（港股池只有盈富基金一只），以后上实盘再收紧

## 每日运维、复权方式与常用命令

每日自动运行（`prism-trader daily`、Windows 定时任务与模拟盘对账）、等比复权算法说明、完整 CLI 命令速查表以及腾讯备用数据源交叉核对规则已整理至 [docs/operations.md](docs/operations.md)。

## 只读 MCP 服务器（让 AI 查数据、看回测）

```
uv run prism-trader mcp
```

通过 MCP（stdio）把系统开放给支持 MCP 的 AI 客户端。**只读**：没有任何能下单、切换熔断、改台账、拉数据的工具，
行情库以只读方式打开；探索性回测在子进程里跑，不写回测记录。

| 工具 | 作用 |
| --- | --- |
| `overview` | 全局概况：股票池、数据覆盖、可疑数据数、台账统计、熔断状态、最近日报提醒 |
| `get_bars` | 日线（ratio / forward / none），附带区间内的可疑数据标记 |
| `data_quality` | 入库问题、交叉核对标记、最近一次核对汇总 |
| `hypotheses` / `hypothesis_detail` | 台账总览；单个假设的原文和全部事件 |
| `current_signals` | 通过检验的假设的当前信号 |
| `paper_status` | 模拟盘现金、持仓、挂单、熔断、风控阈值、审计日志 |
| `daily_report` | 每日任务报告 |
| `research_brief` | 读取指定市场的日报摘要，含有效期、入榜依据和风险。过期时隐藏排名，配合 `review_research` 解读 |
| `agent_review` | 汇总指定市场的模拟决策与预测质量，配合 `review_agent` 解读，不返回逐笔明细 |
| `recent_backtests` / `run_backtest` | 命令行回测记录；探索性双均线回测（未经检验，不能当结论） |
| `macro_indicators` | 美联储 FRED 官方宏观序列最新观测值与历史序列（只读） |
| `event_insights` | 从本地归档读取事件、来源证据和历史反应，配合 `explain_events` 提示词使用 |
| `event_study` | 统计首次发现后 1、5、20 日异常收益。指定 form 时只做 SEC 历史重建。 |
| `watch_snapshot` / `watch_review` | 个股短线盯盘最新快照（含真实持仓估值与多源新闻）及事件账本事后收益复盘（只读） |
| `portfolio_stress` / `portfolio_compare` | 历史极端窗口压力测试（滚动 5/20/60 日最差亏损与回本天数）及多组合风险对比与相关性（只读） |
| `analog_pool` | 多维特征跨股相似走势检索与确定性区块自助情景模拟（只读） |

**接入 AI 客户端**：先在 PowerShell 里运行 `where.exe uv` 找到 uv 的完整路径，然后在客户端的 MCP 配置文件里加入
（路径换成你自己的，反斜杠要写两个）：

```json
{
  "mcpServers": {
    "prism-trader": {
      "command": "C:\\Users\\你的用户名\\.local\\bin\\uv.exe",
      "args": ["--directory", "D:\\Projects\\prism-trader", "run", "prism-trader", "mcp"]
    }
  }
}
```

保存后重启客户端。之后可以直接问"我的模拟盘现在什么状态""H002 为什么通过""941.HK 有哪些可疑数据"。

注意：DuckDB 同一时间只允许一个程序写库。`daily`、`fetch` 或看板正在写入时，MCP 工具会提示稍后再试。

## 目录结构

```
config/pools.toml                      股票池定义
config/risk.toml                       模拟盘风控阈值与自动熔断配置
src/prism_trader/
  markets.py                           美股/港股的时区、开收盘时间、价格精度
  pools.py                             读取股票池
  cli.py                               命令行入口
  mcp_server.py                        只读 MCP 服务器
  mcp_backtest.py                      MCP 探索性回测的子进程
  data/
    store.py                           DuckDB 行情库：只追加、版本化、as-of 查询、质量检查
    longbridge_source.py               长桥日线拉取（分段请求、每手股数）
    tencent_source.py                  腾讯不复权日线拉取（备用数据源、核对源）
    adjust.py                          由不复权和前复权计算等比前复权
    xcheck.py                          长桥与腾讯不复权价格逐日交叉核对
    demo_source.py                     演示数据生成
  backtest/
    nautilus_bridge.py                 本地数据 -> Nautilus 的 Equity / TradeTick / Bar
    runner.py                          回测运行、指标预热、权益曲线、基准对比、运行记录
    metrics.py                         年化收益、夏普、最大回撤、等权买入持有曲线
    strategies/__init__.py             策略注册表
    strategies/ma_cross.py             示例策略：双均线（快线取 1 即为趋势过滤）
  research/
    hypothesis.py                      假设登记、训练、检验、台账
    analog.py / analog_pool.py         单股与多维跨股相似走势匹配、区块自助情景模拟
    portfolio.py                       单组合风险归因、多组合对比与历史压力测试
    radar.py                           市场趋势、广度、两状态 HMM 与综合市场状态模型
    event_study.py                     事件与财报异常收益研究及结构化影响摘要
    journal_review.py                  手机决策日记本地复盘与行为偏差分析
    dossier.py                         只读综合研究简报（Markdown / JSON）导出
  dashboard/
    server.py                          看板 HTTP 服务（标准库，只读）
    analytics.py                       看板数据组装
    static/                            前端页面
  paper/
    risk.py                            硬风控闸门、全局熔断开关、追加式审计日志
    broker.py                          本地模拟盘与长桥模拟盘（硬编码 enable_papertrading=True）
    engine.py                          通过检验的假设信号 -> 目标仓位 -> 风控 -> 执行
research/
  hypotheses/                          假设文件（H001 均线交叉，H002 趋势过滤）
  ledger.jsonl                         台账（登记后生成，提交到 Git）
tests/                                 测试
data/                                  本地行情库（不提交）
results/                               回测输出和运行记录（不提交）
```

## 已知限制

- **没有退市股票**：现在只适合固定股票池上的择时策略。做全市场选股前需要换带退市数据的数据源
- **股票池本身有一点后见之明**：默认池选的是"2015 年前后就是大公司"的股票，尽量减轻，但不可能完全消除
- **两个市场分开记账**：美元账户和港币账户的收益分开算，不做汇率换算
- **滑点只用固定费率近似**：按开盘价成交，额外成本统一算在手续费率里
- **买入金额按可用现金封顶**：之前亏损导致现金不足时，会少买一些，不会透支
- **复权价格不是当时真实价格**：适合算收益率，不适合做"股价低于 X 元"这类绝对价格的规则；需要真实价格时用 `adjust = "none"`
- **成交量没有复权**：拆股前后的成交量单位不同，目前的策略不用成交量

## 路线图

- [x] 第一阶段：数据层 + 示例回测
- [x] 第二阶段：假设登记、训练段选参、检验段一次性判定、台账
- [x] 本地网页看板：信号、检验表现、台账、行情、数据质量
- [x] 第三阶段：接长桥模拟盘，风控和全局熔断开关（本地多假设隔离模拟盘闭环 + 长桥模拟盘硬锁适配器）
- [x] 第四阶段：只读 MCP 服务器（20 个只读工具），让 AI 查数据、宏观、盯盘、组合压力与回测，但不能下单
- [x] 宏观与多资产扩展：接入美联储 FRED 官方宏观通道（强制 T+1 滞后），完成美股跨资产（`H010`）与港股低波防守（`H013`）样本外检验并接入独立模拟账本
- [x] 短线盯盘与轻量部署：`config/watch.toml` 个股计划与真实持仓浮盈亏跟踪、多源新闻与港交所/美股公告汇总、事件账本事后复盘（接入 `daily` 与看板）及 `muse/` 零重依赖套件
- [x] 本地进阶研究引擎收官：多组合风险对比与历史压力测试（`portfolio-compare` / `portfolio-stress`）、多维特征跨股走势匹配与区块自助情景模拟（`analog-pool`）、自动复盘行为偏差分析（`journal-review --behavior`）、综合市场状态模型（`radar --validate`）、冻结参数样本外评估（`paper.shadow.evaluate_oos`）、板块整股滚动样本外验证（`backtest.sector_lab.walk_forward_oos`）、财报事件影响结构化摘要（`research.event_study.summarize_earnings_impact`）及只读综合研报导出（`dossier`）

## 免责声明

本项目只用于学习和研究，不构成任何投资建议。实盘交易风险自负。
