# 收盘研究任务与消息提醒

## 手机收盘简报

节点调度成功后，使用新版私人服务同步或重新导出离线快照。在首页「今日研究」查看简报，或在本地助手输入「美股收盘简报」「港股观望原因」。摘要按市场展示研究数量、待复核数量、基准趋势和历史下行风险计数。候选仅供复核，风险计数针对整个研究池。助手使用本地规则，不调用外部模型。

服务核对最近成功报告与原始决策的摘要值，只传汇总和行情口径。正式决策、股票池明细和模拟账本留在节点。最近轮询未确认成功时会暂停展示，收盘后最多保留 18 小时。重新导出不会延长有效期。没有节点报告的旧快照仍可使用。

每个市场单独运行。在项目根目录使用已安装依赖的环境。收盘任务复用每日决策和模拟账户，只运行本地统计复盘，不调用外部 AI 或提交券商订单。它与旧的 `daily`、`watch` 任务独立。

## 1. 选择一种行情输入

可在项目根目录先生成配置预览。把示例文件换成你的 CSV 或 Parquet，按需重复传入 --symbol。港股还需核对默认股票池的每手股数。

```sh
uv run python scripts/source_doctor.py --market US --symbol AAPL.US --file data/personal.csv
uv run python scripts/source_doctor.py --market US --symbol AAPL.US --file data/personal.csv --write
uv run python scripts/source_doctor.py --market US
```

生成时用 `--provider api` 或 `--provider longbridge` 替换文件选项即可准备在线来源，默认关闭推送。已有配置不会覆盖。检查默认不联网，configured 仅表示基础配置通过。确认有数据授权及可用额度后才可追加 `--probe`，它会请求第一只标的和基准最近最多 31 个自然日的数据，临时文件随检查清除。不会触发正式采集或结算。

检查输出的 `status` 和 `scope` 需要一起看。退出码 0 表示所选检查成功，只有 `checked` 表示本地全量行情在本次窗口内通过检查。

| status | 验收含义 |
|---|---|
| configured | 在线配置通过基础检查，尚未请求行情 |
| probe_ok | 临时抽查了第一只标的和基准，仍需核对全量覆盖与历史长度 |
| checked | 本地文件或行情库中的全部配置标的及基准满足日期、完整性及至少 21 条日线要求 |
| outside_window | 当前不在收盘任务窗口，无法确认最新目标交易日，在窗口内重新检查 |
| review | 核对数据缺失、标记、滞后和历史长度，short_history 统计不足 21 条的数量 |
| invalid_pool / invalid_lots | 检查 config/pools.toml 和指定港股池，为每个研究标的填写正整数每手股数 |
| halted | 熔断开关已生效，停止检查并核实原因，不自动解除 |

本地文件和行情库即使加上 `--probe` 仍执行完整检查。目标交易日使用收盘调度的工作日窗口，遇休市需另行确认交易日。诊断不会启动调度、模拟结算或推送。确认有权使用行情并核对预览后，再按第 5 节决定是否执行。

在本机创建 `data/agent-us.toml`。以下例子读取由你自行维护的 CSV，文件中还要有 SPY.US。港股使用 `data/agent-hk.toml`、港股代码和 2800.HK，命令中的 US 改成 HK。基准由任务自动加入，不要写进 symbols。港股可用 `pool = "default"` 指定每手股数配置。

```toml
symbols = ["AAPL.US", "MSFT.US"]
file = "data/personal.csv"
channels = []
```

也可把 file 替换为 `source = "derived"` 和 `adjust = "ratio"` 读取已有行情库。相对路径按项目根目录解析。本地文件和行情库模式不自动下载。

如果希望任务使用[自带行情凭据](private-sync.md)刷新数据，改用下面的完整配置。日期使用 TOML 日期格式，不加引号。凭据只放在采集机环境变量或项目根目录的私人 `.env` 文件中。

```toml
symbols = ["AAPL.US", "MSFT.US"]
provider = "api"
start = 2018-01-01
channels = []
```

provider 可选 api 或 longbridge。每次需要刷新时会请求从 start 到目标交易日的历史，包含基准。请先核对提供商权限、请求限额和费用。专用快照为 `data/agent-us.parquet` 或 `data/agent-hk.parquet`，首次启用前请确认该路径没有其他用途。后续刷新要求来源、复权方式、标的和已有日期覆盖保持兼容。若已使用模拟账本，请沿用原数据口径并保留所有曾入选标的。

## 2. 预览、执行和查状态

```sh
uv run prism-trader agent-daily --market US
uv run prism-trader agent-daily --market US --execute
uv run prism-trader agent-daily --market US --status
```

默认预览仅解析配置、显示标的数量和运行窗口，不测试凭据、下载行情、写入任务状态或发送消息。显式执行一次检查后，按以下顺序运行。

1. 检查交易所当地工作日和全局熔断。常规收盘 15 分钟后开始，到下次常规开盘或收盘满 18 小时为止，以先到者为准。按当地时区处理夏令时。窗口外返回 `outside_window`。
2. 读取或刷新复权日线。基准或任一标的没有目标日收盘数据、当日有质量标记时返回 `waiting`。不发布决策、不发消息，下一轮再检查。使用工作日近似，节假日或停牌也可能等待。若错过整个窗口，不会事后补造决策。
3. 发布[每日决策](daily-agent.md)，已有同日记录时核对标的并复用，接着[模拟结算](agent-paper.md)。首日尚无已结算交易日，之后自动计算[绩效](agent-validation.md)和[复盘](agent-review.md)。查看完整报告可用 `agent-performance` 和 `agent-review`。
4. 结果保存在 `data/agent-us.sqlite` 或 `data/agent-hk.sqlite`。同一天成功后再次检查会复用结果。失败会记录阶段并在后续轮次重新尝试。配置错误或任务无法启动时可能没有新记录，请同时检查系统调度日志。

## 3. 可选推送

只有配置中明确选中的通道会接收收盘提醒。例如 `channels = ["wecom", "pushplus"]`。以下变量通过环境或 `.env` 提供，已有盯盘凭据可以复用。

| 渠道 | 凭据变量 |
| --- | --- |
| wecom | PRISM_WECOM_WEBHOOK |
| serverchan | PRISM_SERVERCHAN_KEY |
| pushplus | PRISM_PUSHPLUS_TOKEN |

成功消息包含市场、日期和候选数量。失败消息包含市场、日期和失败阶段。不会发送股票代码、账户金额、预测原文、凭据或异常详情。各渠道按市场、日期、成功或失败分别登记。失败后恢复时可能收到一条成功提醒。

发送前先登记 `reserved`，得到成功响应后记为 `sent`，发送失败记为 `failed`。普通轮询不会重复发送已登记的消息。进程中断或请求超时后，消息可能已经送达。请先核对收件箱，确认需要重发时，在当前窗口内运行 `uv run prism-trader agent-daily --market US --retry-notifications`。只重试最近结果中仍启用的未确认渠道，不重新结算。外部服务无法保证恰好送达一次。

## 4. 可选定时运行

Windows 在项目目录先运行 `uv sync`，再用 PowerShell 预览。第二条才会注册当前用户的独立任务，每 30 分钟静默检查一次，不替换旧任务。默认使用虚拟环境中的 pythonw.exe，要求当前用户已登录。请确认调度用户能读取数据、环境变量和配置文件。

```powershell
.\scripts\register-agent-task.ps1 -Market US
.\scripts\register-agent-task.ps1 -Market US -Install
Get-ScheduledTaskInfo -TaskName Prism-Agent-US
```

要暂停时运行 `Disable-ScheduledTask -TaskName Prism-Agent-US`。Linux 可在自己的 crontab 中使用下例，先替换项目绝对路径。

```cron
*/30 * * * * cd /path/to/prism-trader && .venv/bin/python -m prism_trader.cli agent-daily --market US --execute >/dev/null 2>&1
```

任务需要电脑在运行窗口内开机。不要同时用其他脚本改写相同的日线快照。任务配置、数据库、凭据及本地研究结果均应保存在私人目录，勿提交版本库。

## 5. 没有 cron 的 Linux 容器

以非 root 服务用户进入项目根目录，先按第 1 节为每个市场单独配置行情。以下命令依次为预览、单次执行和持续轮询。只配置一个市场时，删除另一个市场的参数。不要同时运行旧的 cron 和新循环。

```sh
.venv/bin/python scripts/node_research.py --market US --market HK
.venv/bin/python scripts/node_research.py --market US --market HK --execute
.venv/bin/python scripts/node_research.py --market US --market HK --execute --loop
```

预览只检查配置，输出状态，不写报告。执行模式会使用已配置的行情源与提醒渠道，每个市场最多等待 20 分钟。市场串行执行，单个任务失败后继续下一个市场。每轮结束等待 30 分钟，遇到项目目录锁冲突则等待 60 秒再试。Linux 备份工具启用相同的目录锁后，可避免结算与备份同时进行。单次模式返回 0 表示本轮无错误，1 表示至少一个任务或提醒失败，2 表示锁冲突或命令参数有误。

前台循环依赖容器或服务管理器持续运行。停用时先等待当前任务完成，再停止循环。凭据不要写进启动命令。不要在未确认服务商条款和授权前开启定时下载。

- `results/node/US-status.json` 记录最近一次轮询时间和状态。waiting 表示数据尚不完整，outside_window 表示不在执行窗口，notification_failed 表示研究已完成但提醒未全部确认。
- `results/node/US-latest.json` 仅在正式决策摘要通过校验后更新，包含交易日、数据来源、复权方式、完整性、候选数以及可用的模拟绩效和复盘结论。港股文件前缀为 HK。失败时保留上次成功报告，使用前应同时核对 session 和最新状态。汇总文件只供本机使用，不会自动发布到手机或云端。
