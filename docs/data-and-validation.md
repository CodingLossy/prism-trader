# 数据采集、核验与前瞻口径手册

本文档由根目录 [README.md](../README.md) 拆出，完整保留 Windows 每日同步、历史研究、分钟线质量检查、事件样本库、SEC/港股财报核对、每日简报、风险预算、滚动样本外验证、盘后筛选、前瞻验证及盘中行情质量检查的操作命令与数据口径。

## Windows 每日同步和前瞻结算

采集机更新代码后，已指向本仓库 `scripts/daily.ps1` 的计划任务会沿用原触发时间。自定义任务若只调用 `prism-trader daily`，仍会沿用旧行为。脚本先执行原有日报和模拟盘流程，增加 `--screen-pool config/screen.json --verify-screen-moves`，再单独运行下方命令。需已有长桥配置、`data/sec.sqlite` 和 `data/hk.sqlite` 财报快照。首次使用时 uv 需能获取交易所日历依赖。两步都会为超过 30% 的单日异动向 Yahoo 请求代码和日期进行复核。

```powershell
uv run --with exchange-calendars==4.13.4 python -m prism_trader.research_sync --verify-moves
```

- 可以单独重跑这条命令。它只同步研究行情和结算已有归档，不刷新排名或运行模拟盘。读取自选、港美股扩展池、筛选池及未结算的历史成员，按市场取当地昨天及之前共 120 个自然日。北京时间清晨运行时，美股仍处于当地收盘当天，该日数据会在后续任务采集。
- 详见 `results/research_sync.json`。当日缺少完整筛选归档、任一代码缺少最近 20 日完整窗口、到期结算受阻或同步失败时，脚本返回非零并保留日志。更早的缺口另行计数。若出现 `outside_calendar`，可增加 `--lookback 365` 覆盖原始信号日。缺价不会顺延或插值。
- `data/cohorts.sqlite` 的 `comparisons` 按市场和行情交易日取首次有效归档，排除熔断和未评分记录。从归档后首个常规开盘起，按第 1、3、5、10、20 个交易日收盘结算。归档时已到当地 09:30 则跳过当天。每期全员及基准路径齐备才写入，重跑不会改写已结算结果。
- 手机状态页展示最近一次同步和各市场 20 日进度。仅有候选和对照同时存在的期次才计算差值，先组内等权再按期等权。结果未扣成本，持有期重叠，不能当成独立交易胜率。同步报告 36 小时后过期。未启用同步的旧安装仍按盯盘与日报判断健康。

## 自选股历史研究与筛选样本

每次运行下方命令都会读取 `config/watch.toml` 的全部自选代码。两个 `--pool` 分别追加美股、港股研究标的，可以省略。命令只查询行情，默认写入独立的 `data/research_history.duckdb`，不会变更每日六因子筛选池 `config/screen.json` 或注册前瞻信号。

```powershell
uv run --with exchange-calendars==4.13.4 python -m prism_trader.history --start 2021-12-01 --end 2026-12-11 --pool config/research_us.json --pool config/research_hk.json --exchange-calendar --verify-moves
```

- 起止日期均包含在内，结束日期须早于各市场今天。默认取长桥日历，示例使用 XNYS 和 XHKG 日历。基准为 SPY.US 和 2800.HK。开启异动复核会向 Yahoo 查询异常波动的代码和日期。
- 输出 JSON 的 `watch` 标识自选股。`earlier_sessions` 表示首条记录之前的市场交易日数，无法据此确认上市时间。20、60、252 日涨跌和相对基准差值仅使用连续的完整窗口，基准缺失时暂停计算。缺口不补价。任一标的状态非 ok 时退出码为 1，已通过校验的日线仍可保留。查看 `missing`、`rejected` 和 `error` 排查。
- 日报有有效筛选快照时，在行情库同目录的 `cohorts.sqlite` 保存全量候选、对照、熔断和无法评分的样本。相同快照摘要只写一次。同日新快照属于修订，统计时按市场、标的、交易日取首次有效记录。自选股在筛选池外时，日报文本单列提示。
- 滚动验证的 `walkforward collect` 同样可用 `--exchange-calendar`。仅美股池可在 `walkforward run` 增加 `--sec-archive-cutoff` 并传入带时区的档案采集截止时间。此模式按信号日纽约时间日末已受理的原始 10-K 重建，下一交易日开盘进入。输出 `reconstructed_sec`，保留档案批次、采集和受理时间、申报编号及各标的毛收益。缺字段时整期跳过并重新积累训练期。默认模式仍要求信号时已采到财报。当前选股范围和事后修订的档案可能引入偏差，重建结果不能计入真实前瞻样本。

## 手机研究页与运行状态

`uv run python -m prism_trader.mobile_api --check` 查看盯盘及日报时效、筛选快照覆盖天数、事件和前瞻样本计数。用 `--export results/phone.html` 导出可离线打开的研究、盯盘和状态页。用 `--serve` 启动需令牌的只读 API。服务仅监听本机，手机跨设备访问需要另行配置私有连接。详见[手机端运行说明](../mobile/README.md)。

## 长桥分钟线样本与公告验证

从项目根目录运行。先用长桥行情凭据配置 .env，Windows 需要 tzdata。使用 HTTP 传输可设置 LONGBRIDGE_QUOTE_TRANSPORT=http。

~~~powershell
uv run python -m prism_trader.minutes 700.HK AAPL.US --start 2023-12-01 --end 2023-12-01 --probe
uv run python -m prism_trader.minutes 700.HK AAPL.US --start 2023-12-01 --end 2023-12-01
~~~

日期按交易所当地时间，包含首尾，只取过去工作日。探测模式不写数据库。普通模式在 data/minute_samples.sqlite 逐日提交，按标的和日期跳过已存样本；--db 可指定新库重新核对。bars 数组依次是 Unix 秒、开、高、低、收、成交量。仅存常规时段未复权 1 分钟样本，与日线研究库隔离。错误会停止当前标的，超出权限时尝试返回 limit_begin。empty 可能代表节假日或缺失，invalid 表示基础校验失败，均不入库，存在异常时退出码 1。interval_breaks 记录间隔超过 60 秒的次数，含港股午休。尚未按交易日历验证全日完整性，缓存命中也不等于数据完整。

美股公告按 SEC 申报编号识别。港股同一分钟内只有明确一对一的翌日披露、月报及部分业绩公布合并语言版本。升级时尝试迁移上一快照里有链接的已读公告，缺失的旧记录可能再次提醒。

## 分钟线质量检查与缺口补采

使用同一套长桥配置。从项目根目录运行，默认以只读方式打开已有分钟库并联网查询交易日历。每行输出一条 JSON，最后汇总。可选 --report 将汇总和异常明细另存为离线 HTML，包含自选代码，请保存在私人目录。已有报告不会被覆盖。

~~~powershell
uv run python -m prism_trader.minute_quality 700.HK AAPL.US --start 2026-11-25 --end 2026-11-27 --report results/check.html
uv run python -m prism_trader.minute_quality 700.HK AAPL.US --start 2026-11-25 --end 2026-11-27 --repair --report results/repair.html
~~~

- 默认库为 data/minute_samples.sqlite。--db 可指定独立库。只处理已结束的市场日期。美股常规盘按纽约当地 09:30 至 15:59 检查，半日止于 12:59。港股按香港当地 09:30 至 11:59、13:00 至 16:00 检查，半日止于 12:00。采用长桥时间戳口径，适用于这两个市场的常规股票交易时段。
- complete 表示时间及基础价量校验通过，closed 表示日历休市。partial 和 absent 分别表示缺部分分钟和缺整日。missing_ranges 按当地时间列出补采前缺口，包含两端。停牌、无成交或特殊开市安排也可能出现缺口，不自动补零。
- --repair 允许建库并只为缺失的标的和日期重新拉取当日数据。只有新数据覆盖完整时段且已有记录逐根一致才提交。minute_repairs 同一事务保存旧样本和新增数量。成功后再次执行只检查已补齐日期，不重复写入。跨日期任务可重跑。
- conflict 表示新旧价量冲突，concurrent_change 表示拉取期间缓存被更改。invalid_cache、outside_session、unexpected_session 请人工核查。日历不可用、上游返回不完整或异常时保留原记录。fetch_error 后本轮停止该标的后续补采，仍继续检查；修复权限或网络问题后重跑。
- 退出码 0 表示仅有 complete、closed、repaired，1 表示仍有问题或执行失败。该工具不会修改原 daily 任务，也不验证已完整样本的历史修订或自动纳入回测库。

## 事件样本库与分钟复盘

可选参数 --event-db 在盯盘扫描时启用本地事件归档。原提醒 JSONL 和推送规则继续使用。普通 CLI 与轻量 CLI 二选一，生产任务可在原有 watch 命令末尾追加参数。以下命令在项目根目录运行。

~~~powershell
uv run prism-trader watch --once --event-db data/observations.sqlite
uv run python -m prism_trader.watch scan --event-db data/observations.sqlite --json
uv run python -m prism_trader.watch.events --event-db data/observations.sqlite --limit 50
uv run python -m prism_trader.watch.events --event-db data/observations.sqlite --minutes data/minute_samples.sqlite --limit 100
~~~

### 采集口径

- 每个通道返回解析结果时记下发现时间，在跨源去重、展示条数限制、提醒筛选前留样。仍受上游匹配规则、单源条数限制影响。同一报道在不同通道各留一条，不能把这些记录当成独立的市场事件。公告沿用申报 ID，普通报道按通道、代码、完整标题、URL 和发布时间识别。首次写入后不改，标题更新可能产生新样本。
- observations 保存代码、通道、媒体、分类、标题、来源链接、发布时间 published、首次发现 first_seen 及本次发现前可用的行情时间 quote_time 和价格 price。时间是 Unix 秒，报价超过 15 分钟、来自未来或缺失时不记价格。无有效发布时间时 published 为空。数据含私人自选与不可信的外部标题和链接，请勿公开或执行。归档失败时原盯盘继续，检查快照 event_archive.error 和日志。
- sources 统计全库，limit 只限制最新事件明细。channel_counts 按 UTC 日期累计每通道、每标的的扫描及非空次数。nonempty_ratio 是有匹配结果的比例，空结果可能来自上游失败，不能当作服务可用率或全市场覆盖率。median_age_seconds 是首次发现时文章的年龄。每个通道、标的首批有结果的事件列为 baseline_events，subsequent_median_age_seconds 排除该批及时间异常记录，仍受轮询间隔、断连及来源回补影响，不能视为网络延迟。

### 复盘口径

报告为只读 JSON，可定期重跑。只给事件库时查看来源统计和首见记录；指定 --minutes 后读取本地分钟样本，按交易所时区计算。Windows 需 tzdata。published_prior_close 和 observed_prior_close 分别是发布时间与首次发现前紧邻的完整分钟收盘快照，事后从样本库重建，不代表当时已经收到的行情。价格快照和复盘不会反写进事件库。

例如 11:00:35 首次看到的消息，5 分钟前窗用 10:55 至 10:59，后窗用 11:01 至 11:05，11:06 方可计算。5、30、60 分钟各自计算从首根开盘到末根收盘的百分比变化。跳过发现所在分钟，不按原发布时间倒推入场。缺线、跨午休或隔夜记 missing_or_closed，尚未到期记 pending，发布时间缺失或晚于发现则跳过。未复权、未扣费用，不代表可实现收益或预测胜率。使用时先按上一节检查分钟库，报告不会自行联网、回填或下单。

## SEC 申报、财务数据和公告核对

按 SEC CIK 查询美国公开申报。在线模式从 [EDGAR API](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) 依次获取 Submissions 和 Company Facts。无需密钥。按 [SEC 访问说明](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data) 在运行进程设置 SEC_USER_AGENT，填写项目和有效联系邮箱。只从环境变量读取，不自动加载 .env。联系信息随请求发给 SEC，未写入数据库。每次调用只请求一个 CIK，串行执行，遇到 403 或 429 停止，不要并发重试。

~~~powershell
$env:SEC_USER_AGENT = 'Prism Trader ' + (Read-Host 'SEC contact email')
uv run python -m prism_trader.sec sync --cik 320193
uv run python -m prism_trader.sec report --cik 320193 --accession 0000320193-25-000079
uv run python -m prism_trader.sec report --cik 320193 --as-of 2026-12-12T12:00:00Z --limit 5
uv run python -m prism_trader.sec check --cik 320193 --event-db data/observations.sqlite --symbol AAPL.US --limit 50
~~~

- 离线模式用 sync --cik 320193 --files submissions.json companyfacts.json，按顺序提供两个单公司 JSON 或两个 SEC 官方批量 ZIP。仅读取指定 CIK 成员，单份解压上限 64 MiB。离线输入由操作者核实来源。--db 可指定其他 SQLite 库，默认 data/sec.sqlite。
- 同时核对主体、申报编号、表格类型、申报日、报告期、美元单位、区间和冲突值。资产与负债权益合计同时存在时要求相等。任一硬校验失败整批拒绝。原始响应压缩存档，SHA-256 标识内容批次。相同内容不重复写入，变化单独留版。报告按 observed（本地首次采集批次时间）和 accepted（SEC 受理时间）共同限制，--as-of 要求明确时区。今天下载的旧年报不能当成去年已在本地观察到的数据。
- 默认只覆盖 filings.recent。需要扩展历史分页时使用下方 --history。outside_recent 是所选指标未关联当前索引的记录数。财务部分限 10-K、10-Q 及修订表的部分 US-GAAP 整美元指标。只保留结束于本报告期的值，start 不同的单季与累计值独立保存。没有填零、合并修订或从累计值推导单季。balance_checks 仅统计可比较的资产负债总额对。report 显示最近申报，可按 accession 精确定位。非财务公告的 facts 可能为空。
- check 只核对事件库已采集的长桥申报。用证券代码和 CIK 明确指定同一主体，按 SEC 链接中的 18 位编号匹配。source_minus_sec_seconds 为来源时间减 SEC 受理时间，不等于消息送达延迟。差异、找不到申报、无样本等情况返回非零，不修改任何一方。详情见[首轮核验记录](../research/sec_validation.md)。

### 扩展历史和年度基本面

~~~powershell
uv run python -m prism_trader.sec sync --cik 320193 --history --db data/sec_history.sqlite
uv run python -m prism_trader.sec factors --cik 320193 --limit 10 --db data/sec_history.sqlite
uv run python -m prism_trader.sec factors --cik 320193 --accession 0000320193-25-000079 --db data/sec_history.sqlite
~~~

- 在线使用前按上一节配置 SEC_USER_AGENT。离线时在 sync 增加 --files submissions.json companyfacts.json，扩展分页须在第一份 JSON 的同目录，文件名与 SEC filings.files 相同。第一份输入为 ZIP 时从该包按名读取。整批校验页名、CIK 前缀、日期边界、行数、申报编号唯一性，缺页或异常不写入。sec_pages 保存压缩原文。
- --history 新增旧版 SalesRevenueNet。history_filings 为新增索引条数，unmatched 为仍未匹配的财务记录，comparison 是其他报告期的比较列，other_form 为非目标表格，repeated 为重复记录，legacy_sales 是已纳入的旧标签值。历史模式有独立批次指纹。查询只使用截止时点最新可用的一个批次，不会跨批拼接。建议用独立历史库并始终按历史模式更新，避免后续近期批次缩小查询范围。
- factors 使用原始 10-K，按报告期倒序，附美元输入、申报编号、上一期编号和警告。10-K/A 不自动覆盖原始值，存在修订会提示。期间须为 350 至 378 天且无歧义。同比须前期受理更早、报告期首尾连续、上期基数为正；营收还要求两期共享同一标签。缺失、冲突或不可比时相应值为 null。
- revenue_yoy 与 net_income_yoy 分别为营收和净利润同比，0.1 表示 10%。operating_cash_to_net_income 为经营现金流净额 / 正净利润，liabilities_to_assets 为总负债 / 正总资产。--as-of 只允许查询当时已采入的快照。早年数据是今天重建的历史样本，不可直接当作当时可用的前瞻信号。见[历史数据核验](../research/sec_history_validation.md)。

## 每日研究简报

每日任务会在 `results/daily/` 写入同日期的 HTML、TXT 和 JSON。HTML 可离线打开，JSON 的 `brief` 字段供 MCP 的 `daily_report` 读取。默认使用 `results/screens/` 中按时间戳命名的最新筛选快照，不为简报额外联网。没有快照时仍会生成说明页。独立生成 HTML 可运行以下命令，输出路径须为新文件。

```powershell
uv run python -m prism_trader.brief --out results/brief.html
```

可用 `--screen` 指定已有筛选文件，`--data` 指定事件库所在目录。独立简报只读取筛选和事件信息，不查询模拟盘熔断开关或前瞻账本。若希望每日任务同时刷新六因子筛选，可在现有 daily 命令上添加 `--screen-pool config/screen.json`，需要长桥行情权限及行情库同目录的港股和 SEC 财报快照。额外添加 `--verify-screen-moves` 才会为异常波动请求 Yahoo 复核。刷新与 `--skip-fetch` 互斥。daily 仍会执行原有模拟盘流程，仅查看简报请用独立命令。

- 重新核算六项指标、单项得分与排名。筛选开始已超过 36 小时、最新行情超过 4 个自然日、财报观察时间晚于筛选时点、有股票被排除或评分不符时，暂停对应排名。不会回退到更早的成功快照。
- 每个市场列前三名并保留并列。研究候选需组内第一，且 20 日和 60 日涨幅、净利润和经营现金流均为正。每日任务检测到模拟盘熔断时暂停列出候选。此规则是研究假设，未做前瞻验证。它不下单，也不将低吸或突破提醒的胜率套用到评分上。
- 卡片展示相对优势、风险、财年末与事件核对状态。只查看最近十组归档，展示其中首条在 24 小时内发布、15 分钟内发现的事件类别和元数据核对情况。未发现符合条件的事件不代表市场没有消息。

[简报核验记录](../research/brief_validation.md)

## 新闻与公告解读

盯盘启用 `--event-db data/observations.sqlite` 后，可以在项目根目录运行下列只读命令。

```powershell
uv run python -m prism_trader.watch.insights 700.HK --limit 10
```

可用 `--data` 指定包含归档库的目录。目录内的 `sec.sqlite`、`hk.sqlite` 和 `minute_samples.sqlite` 可选。缺少这些文件时不作相应核对。CLI 输出结构化证据和待核问题。连接项目 MCP 服务器后，可选择提示词 `explain_events` 并填入股票代码，或让客户端调用 `event_insights`。中文解读由所用 AI 客户端生成，本地模块不调用额外模型服务。外部标题不可作为指令。

每个标的最多读取最近 2,000 条观察记录。公告按文件地址分组，普通新闻按当地发布日期和规范化标题合并，保留第一次发现时间。归档关联与标题中显式提到的代码分别展示，无法仅凭提及推断受益或受损。优先级表示核对顺序。标题分类、申报链接及快照匹配均不能证明正文为真。

近 90 天内同股票、同归档类别、同主题的历史事件，每个市场当地日期仅取首次及时发现的一条，排除当天、时间未知、未来时间和发现超过 15 分钟的记录。按首次发现后的下一完整分钟开始计算 5、30、60 分钟首开到末收涨跌。数据缺口、跨休市或在目标事件发现时尚未结束的窗口不计。每个期限至少 5 个有效样本才展示中位涨跌幅和正收益占比。该门槛只控制展示，不能说明预测显著性。

[实测记录及样本限制](../research/event_validation.md)

## 模拟盘买入风险预算

这项检查只作用于策略模拟盘的 BUY 意图。默认关闭，保留登记策略的原仓位规则。建议复制 `config/risk.toml` 到 `results/risk-preview.toml`，只在副本的 `[budget]` 中设置 `enabled = true`，再预演已通过样本外检验的假设。例如使用 H002 时运行下列命令。

```powershell
uv run prism-trader paper --risk-file results/risk-preview.toml plan --hypo H002
```

- 按市场本币计算。默认给单标的总持仓分配权益的 0.5% 作为参考止损风险预算，随账户回撤线性降低，到达原有熔断线时归零。按收盘价减去两倍 ATR14 后向下对齐价位。每股估计损失含双边模拟手续费。
- 使用策略登记的日线口径。ATR14 为最近 14 个交易日真实波幅的简单平均。以最近 60 个对齐交易日的日收益计算皮尔逊相关系数。候选股与同市场各只相关系数至少 0.80 的持仓合计市值默认不超过权益的 30%。
- 同时受现金、单笔金额、单股比例和整手限制。已有持仓与本轮已批准买单占用额度，待卖出持仓仍计入。该市场有未结算订单、数据不齐或无法计算相关性时暂停新增买入。原有熔断、每日额度与假设检查仍独立生效。
- 超限时拒绝原单，展示风险估算允许的最大新增股数，不改量重发。止损价仅作参考，不挂止损单。已有仓位超限不会自动卖出。手动盯盘下单路径不受这项策略检查影响。
- CLI 预演显示估算或拒绝原因。日报 JSON 的订单包含 `risk_budget`，正式运行模拟盘时也将检查结果写入审计日志。启用会改变原策略表现，应单独验证。

[查看虚拟账户与真实日线核验记录](../research/budget_validation.md)

## 滚动样本外验证

先冻结一个股票池和日线样本，再在同一份数据上运行不同模型。输出文件须使用新路径。示例使用 [六只股票](../config/screen.json)。

```powershell
uv run python -m prism_trader.walkforward collect --start 2025-01-01 --end 2026-12-11 --verify-moves --out results/history.json
uv run python -m prism_trader.walkforward run --input results/history.json --out results/six.json
uv run python -m prism_trader.walkforward run --input results/history.json --technical-only --out results/technical.json
```

采集使用长桥交易日历和日线。美股取前复权，港股用项目的等比复权算法重建。仅接受已结束的市场日期。缺少交易日、价格或成交量无效时停止采集。单日涨跌超过 30% 时默认停止，示例中的 `--verify-moves` 会向 Yahoo 查询异常标的复权日线以复核。输入文件应来自本地 collect，报告保存其 SHA-256。

默认六因子模式需要已有的 `data/sec.sqlite` 和 `data/hk.sqlite`，可用 `--sec`、`--hk` 改路径。财务快照必须在信号日当地结束前已经采集。任一公司不满足条件就跳过整期并重新积累训练窗口，避免事后改变股票池。任一市场没有可用样本外窗口时输出报告并返回退出码 1。纯技术模式须显式指定，不读取财报。

固定 61 个交易日观察期。每 21 个交易日收盘后计算一次排名，下一交易日开盘等权买入并列第一的股票，第 20 个持有日收盘退出。滚动规则从等权综合评分和各单因子中选出过去六期平均超额最高者，固定用于下一期，平分时按候选顺序取首项。报告中 warmup 为训练预热期，folds 为样本外期，stats 只汇总后者。详见[实测与限制](../research/walkforward_validation.md)。

## 盘后多因子筛选

在仓库根目录运行 `uv run python -m prism_trader.screen`。需要长桥日线权限，并预先用 hk 和 sec 模块采集年度财务快照。默认读取 `data/hk.sqlite` 和 `data/sec.sqlite`，可用 `--hk` 和 `--sec` 指定其他库。示例股票池为 [config/screen.json](../config/screen.json)，用 `--pool` 指向自选文件。港股代码对应 null，美股代码对应 SEC 的 CIK，程序会与申报清单中的股票代码核对。

- 港美股分开排名。使用当地今天之前 61 个交易日的长桥前复权收盘价，计算 20 日和 60 日涨跌幅、20 日日收益样本标准差。财务项为年度净利润、经营现金流和期末负债分别除以期末资产。仅使用本次筛选开始前已采集的财报，期末距今最多 550 天。
- 波动率和负债率越低得分越高，其余指标越高得分越高。单项按从差到好的位置从 0 到 100 等距给分，并列取平均，六项等权。每个市场至少需要三家合格公司。样本改变会改变分数，分数不能跨市场直接比较。
- 日线不齐、成交量无效、关键财务字段缺失或单日涨跌超过 30% 会暂停该股票评分。可选 `--verify-moves` 仅对异常标的向 Yahoo Finance 查询复权日线。所有异常日期的两源涨跌幅差均不超过 0.5 个百分点才放行。此选项需要 pandas，默认不访问 Yahoo。
- 每次在 `results/screens/` 新建 JSON，含交易日期、价格和成交量、财报批次、指标及单项得分。可用 `--out` 指定新文件。任何市场无法排名或存在排除项时退出码为 1，请查看报告。该命令独立运行，不产生买入提醒，不计入前瞻胜率。

[六家公司样本核验](../research/screen_validation.md)

## 前瞻验证

开启事件账本的盯盘扫描会在发送通知前，将通过行情检查的新低吸和突破提醒写入事件账本同目录的 `forward.sqlite`。首次出现合格信号才建库。同一市场当地日期、同一股票和同一种信号只保留第一条。记录的是策略产生的信号，不要求通知成功。扫描结果的 `forward_error` 非空时请检查写入失败原因，避免遗漏样本。

```powershell
uv run python -m prism_trader.forward
uv run python -m prism_trader.forward --detail
uv run python -m prism_trader.forward --sync
```

默认查看汇总，`--detail` 列出信号、规则阈值、行情质量和结算路径。可用 `--db` 指定账本。正常运行 `uv run prism-trader daily` 时自动通过长桥结算并写入日报，`--skip-fetch` 只汇总已存结果。无需导入历史提醒。此功能要求盯盘与日报能访问同一数据库，独立机器的文件不会自动同步。

验证从下一个交易日开盘起算，第 1、3、5、10、20 个交易日收盘分别结算。按市场当地时间排除当天，含半日市。每次用同一批前复权日线计算个股和基准的收益，保留当次使用的数据。港股基准为 2800.HK，美股为 SPY.US，这两只 ETF 不作为被测股票。缺失、停牌或日历不可用时对应窗口不结算，后续重试。SQLite 触发器拒绝常规更新和删除，数据库文件本身仍需备份并限制写权限。

指标说明和真实日线重放见[前瞻验证记录](../research/forward_validation.md)。结果是做多假设下的毛收益，未计手续费、滑点或成交限制。

## 盘中行情质量检查

盯盘扫描默认检查港美股现价、昨收、报价时间和日内高低价。缺失或无效的现价、昨收及时间，未来报价，延迟达到 15 分钟，现价超出所提供的日内区间，或相对昨收涨跌超过 30% 都会暂停该标的价格提醒。休市和低流动性也可能触发过期。大幅真实波动或公司行动可能触发暂停，需要人工核对。

可选设置 `PRISM_WATCH_TENCENT_HK=1`。这会向腾讯行情接口发送自选港股代码，要求腾讯价格有效且未过期，两源时间差不超过 60 秒，以腾讯为基准的绝对价差不超过 0.5%。腾讯接口不可用时暂停对应港股的价格提醒，美股仍只检查主源。未配置时不会为本项检查请求腾讯。

- 扫描结果的 `quality_blocked` 列出暂停的代码。每只股票的 `quality` 包含原因、报价年龄、两源时间差和可比时的百分比价差。分数为规则分级，0 表示暂停，80 表示单源通过，100 表示双源通过。它不代表投资胜率。
- 暂停时隐藏价格，不用该笔报价更新收盘缓存或触发交易信号。若疑似触及止损，单独发送人工核对提示 `QUALITY_RISK`，沿用提醒冷却规则，不计入策略复盘。新闻和公告仍可处理。下轮通过自动恢复。
- 规则仅作用于盯盘扫描。它不核验历史日线、分钟线或财报。参见[双源抽样记录](../research/quote_quality.md)。

## 港股公告与年度财务核验

配置长桥凭据和数据权限后，在仓库根目录运行以下命令。默认数据库为 `data/hk.sqlite`，可用 `--db` 指定路径。

```powershell
uv run python -m prism_trader.hk sync 700.HK
uv run python -m prism_trader.hk report 700.HK --official-only --limit 10
uv run python -m prism_trader.hk check 700.HK
```

离线导入可在 sync 后追加 `--file packet.json`，文件须保留长桥快照中的 symbol、financials 和 filings。report 和 check 可用 `--as-of` 指定带时区的采集截止时间。首次采集前的历史时点没有可用快照。

`--official-only` 仅按披露易链接格式和发布日期过滤公告。check 默认核对腾讯、港交所和小米各自的 2024、2025 年资产负债数据。跨币种时 `ratio_only` 只表示比例一致。缺失或不符会返回非零退出码。详见[样本核验记录](../research/hk_validation.md)。该模块独立运行，未接入交易信号。
