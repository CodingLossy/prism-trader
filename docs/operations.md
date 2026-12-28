# 每日运维、复权方式与常用命令

本文档由根目录 [README.md](../README.md) 拆出，完整保留每日自动运行、复权方式、常用命令总表以及腾讯备用数据源与交叉核对说明。

## 每日自动运行

一条命令完成每天的例行工作：拉最新数据（长桥失败时改用腾讯）→ 用腾讯核对最近 30 天 → 按开盘价结算昨天的订单 → 按最新收盘生成新订单 → 和回测对账 → 写日报：

```
uv run prism-trader daily
```

日报在 `results/daily/日期.txt`（和 `.json`），看板的"模拟盘风控"板块也会显示。任何一步出错都不会中断后面的步骤，
而是写进日报的"提醒"里；有错误级别的提醒时命令以非 0 退出。

让 Windows 每天自动跑（北京时间周二到周六早上 6:30，覆盖美股和港股周一到周五的收盘），在项目目录的 PowerShell 里运行一次：

```
powershell -ExecutionPolicy Bypass -File scripts\register-daily-task.ps1
Start-ScheduledTask -TaskName prism-trader-daily
```

第二条是立即试跑一次。之后电脑开着就会自动运行（错过了会在开机后补跑），出错、触发熔断或有新成交时弹出 Windows 通知。
换时间：加 `-BeijingTime 07:00`；删除：`Unregister-ScheduledTask -TaskName prism-trader-daily`。

**对账**：`uv run prism-trader paper reconcile --hypo H002` 从模拟盘第一次正式运行那天起跑一遍回测，逐笔比较成交。
两边口径相同，正常应该完全一致；"只在回测"通常是某天没运行或被风控拒单，"只在模拟盘"说明两边逻辑有差异，需要排查。

**数据增量**：前复权价格会因分红整体变化，所以每天都重拉全部历史；和库里完全相同的行不会重复写入，库不会越来越大。

**长桥模拟盘的下单方式**：用"可成交限价单"。买入限价 = 信号日收盘价 × 1.03，卖出限价 = 收盘价 × 0.97（港股按价位表对齐），
在下一交易日开盘撮合，通常按开盘价附近成交；开盘跳空超过 3% 时不成交，起保护作用。缓冲幅度在 `config/risk.toml` 的
`[longbridge_broker] limit_buffer` 里调整。每笔订单带有固定的请求号，重复提交时券商端也会去重。

没有数据支撑的东西不上看板：没有资金流、板块数据，也没有未经检验的买卖评分。
要在看板上看到新的信号，先按上面的研究流程登记并通过一个假设。

## 复权方式（重要）

本地库里每只股票有三份日线，用 `adjust` 区分：

| adjust | 是什么 | 用途 |
| --- | --- | --- |
| `none` | 不复权，当天真实成交价 | 计算等比复权的原料 |
| `forward` | 长桥前复权 | H001～H003 登记时用的口径 |
| `ratio` | **等比前复权**，本地由前两份计算 | **默认口径，新研究都用它** |

为什么要自己算：长桥的前复权对港股是**减法复权**，把之后派的现金分红直接从历史价格里减掉。
高分红股票会被严重扭曲，例如招商银行（3968.HK）2016 年的前复权价格只剩 0.18 港币，
2016～2026 年的涨幅被算成 25 倍，等比复权后实际是 4.7 倍。美股的前复权本来就是等比的，不受影响。

等比复权的算法见 `src/prism_trader/data/adjust.py`：从两份数据里识别出每次除权除息，
还原每天含分红的真实总收益，再从最新价格往回连乘。用真实数据核对过，识别出的腾讯历年派息
（0.47、0.61、0.88……4.50 港币）、2022 年派发京东和 2023 年派发美团的实物分派，都和公司公告一致。

- `fetch` 默认拉 `none` 和 `forward` 两份并计算 `ratio`；`daily` 也是
- `backtest`、看板行情默认用 `ratio`
- 假设文件里写 `adjust = "ratio"` 指定口径；**不写的按 `forward` 处理**（兼容 H001～H003）。
  模拟盘和看板信号按假设登记时的口径运行，保证和检验一致

## 常用命令

| 命令 | 作用 |
| --- | --- |
| `fetch --pool 池名 --start 日期` | 从长桥拉日线入库，同时更新每手股数（`--source tencent`：长桥不可用时用腾讯补最新几天） |
| `xcheck [--pool 池名] [--recent 天数]` | 用腾讯的不复权价格交叉核对长桥数据 |
| `demo-data --start 日期` | 生成演示数据 |
| `coverage [--issues]` | 查看数据覆盖范围、质量问题和交叉核对标记 |
| `backtest [--fast N --slow N --start --end --as-of]` | 跑双均线示例回测 |
| `runs [--last N]` | 查看历次回测记录 |
| `hypo register/train/test 编号` | 假设登记、训练段选参、检验段判定 |
| `daily [--skip-fetch] [--no-fallback]` | 每日例行：拉数据（长桥失败改用腾讯）、核对、模拟盘结算与下单、对账、写日报 |
| `paper reconcile --hypo 编号` | 模拟盘与回测逐笔对账 |
| `hypo lock-pool 编号` | 给老登记补录股票池清单（只能一次） |
| `hypo note 编号 "说明"` | 给已登记的假设追加备注（事后发现的问题，不改旧记录） |
| `hypo list` | 假设台账总览 |
| `dashboard [--open --port N]` | 启动本地网页看板（只读） |
| `mcp` | 启动只读 MCP 服务器，供 AI 客户端查询 |
| `paper status/plan/run/halt/resume` | 模拟盘调仓预演/执行、硬风控与全局熔断开关（多假设自动隔离到 `data/paper/accounts/<ID>.json`） |
| `paper check-longbridge` | 只读检测长桥模拟盘凭证 |
| `fetch-macro [--start 日期]` | 从美联储 FRED 官方 API 拉取 5 条宏观序列入库（需在 `.env` 配置 `FRED_API_KEY`） |
| `report [--json]` | 只读一键总览：FRED 宏观、通过策略信号与独立模拟账本、短线真实持仓与事件复盘 |
| `watch [--once / --loop --notify]` | 个股短线盘中盯盘：长桥实时报价与资金流、多源新闻/公告、触价提醒与事件账本落盘 |
| `python -m prism_trader.watch plan-set / plan-rm / review` | 零重依赖短线 CLI（供本地或 `muse/` 空间安全修改计划、同步真实持仓成本与复盘事件胜率） |
| `portfolio-stress [--pool / --weights --windows --episodes]` | 只读历史极端窗口压力测试（滚动 5/20/60 日最差亏损、逐资产贡献、回本天数与自定义历史情景） |
| `portfolio-compare --portfolios 文件 [--shocks 文件]` | 只读多组合风险对比（对齐共同交易日、波动率与 VaR/CVaR 差额、组合间相关性矩阵） |
| `analog-pool 代码 [--pool 池名 --weights 文件 --sims N]` | 只读多维特征跨股相似走势检索与确定性区块自助情景模拟（严格防未来函数） |
| `journal-review 备份文件 [--details --behavior]` | 本地核对手机日记与后续行情；加 `--behavior` 附加复盘纪律、自评校准度与追涨/逆势行为分析 |
| `radar [--market US/HK/ALL --validate]` | 只读市场趋势、广度与波动雷达；加 `--validate` 附加综合市场状态模型与 20 日状态持续概率 |
| `dossier [--radar-pool --portfolio-pool --out 文件 --json]` | 只读导出综合研究简报（汇总市场状态模型、组合压力测试与通过样本外检验的假设台账） |

股票池在 `config/pools.toml` 里定义，可以自己加。

## 腾讯备用数据源与交叉核对

长桥是主数据源。腾讯行情（`web.ifzq.gtimg.cn`，免费、不需要账号）**只用它的不复权价格**：
实测这个接口返回的"前复权"和不复权完全一样，分红、拆股都没调整（AAPL 2020-08-31 拆股当天显示跌 74%），
所以复权需要的分红拆股信息只来自长桥。

**1. 交叉核对**：逐日比较两边的不复权开高低收，发现长桥的错漏。

```
uv run prism-trader xcheck
uv run prism-trader xcheck --pool mine
uv run prism-trader xcheck --recent 30
```

- 差距超过一个最小价位且超过 0.05% 算不一致，列出差距最大的几天
- 列出一边有、另一边没有的交易日；长桥入库时拒收过的日子会注明拒收原因，可以对照腾讯当天的数据判断谁对
- 腾讯多出的零成交日（台风、黑雨休市，或停牌）单独列出，不算差异
- 腾讯数据明显比长桥少时显示"腾讯数据不全"，不会误报"一致"
- 成交量各家口径不同，只做提示
- 报告保存在 `results/xcheck/日期.json`

腾讯数据存在单独的核对表 `ref_bars`，**回测、模拟盘、看板都不会读到它**。`coverage` 会分开显示两张表。

**2. 备用**：`daily` 拉长桥失败时自动改用腾讯，日报里会标明"今天的数据来自腾讯备用源"：

- 只补库里还没有的最近交易日的不复权价格，**已有历史不改动**（腾讯自己的历史也有错，见下）
- 前复权和等比复权按长桥最后一次的复权因子顺延到新日期。期间如有除权除息，要等长桥恢复、重拉全部历史后才会体现
- 长桥恢复后下一次运行自动换回；不想自动切换加 `--no-fallback`

也可以手动补：`uv run prism-trader fetch --source tencent --start 2026-11-01`

`daily` 每天还会用腾讯核对最近 30 天的不复权价格，有差异时写进日报提醒（`--xcheck-days 0` 关闭）。
核对源本身连不上只是提示，不算错误。

**可疑数据标记**：每次核对的结果记进 `data_flags` 表（价格不一致、长桥缺失的日子；只替换这次核对过的股票和区间，
修好的问题会自然消失）。之后 `backtest`、`hypo train`、`hypo test` 的数据区间里有标记时会提醒，
看板"数据质量"板块和 `coverage --issues` 能看到全部标记。标记只做提醒，不改数据、不改结论。

**第一次全量核对的发现**（2016～2026，默认股票池）：

- 两边绝大多数日子完全一致；腾讯自己也有错，例如 AAPL 2016-01-07 收盘腾讯 96.56，实际是 96.45（长桥对）。
  所以腾讯只用来**发现可疑的日子**，不自动拿它覆盖长桥
- 长桥缺 2019-08-20 这一天（2800、5、1299、388），腾讯有
- 长桥 941.HK 在 2019 年 10～11 月有一段收盘价可疑：4 天因高低价矛盾被拒收，另有 11 天收盘价和腾讯差 0.7%～1%

腾讯请求**默认直连，不走系统代理**：Clash 等系统代理转发这类请求时会返回 HTTP 501。
确实需要代理时在 `.env` 里加一行 `PRISM_TENCENT_PROXY=http://127.0.0.1:7897`。

请求不能太密：短时间几百个请求会被腾讯防火墙拦截（浏览器里看到"您的访问被拦截"），通常几个小时后自动解除。
所以每个请求间隔 1 秒，核对是**增量**的：核对表里已有的日期不再重拉，第一次全量核对约几分钟，之后每次只拉新的几天。
被拦截时会立刻停止请求，报告里标明"腾讯防火墙拦截"，不影响长桥数据和其它步骤。

注意：腾讯接口没有官方文档和服务保证，可能变化或限流；接口格式变了会在报告里看到"返回格式无法识别"和一段原文。
腾讯不提供每手股数，备用时沿用库里已有的值。

## 验证安装后的 CLI

在干净的源码检出目录执行以下 PowerShell 命令。使用新的输出目录，避免旧版 wheel 混入验收。请使用 Python 3.12。首次同步需要能访问依赖源，缓存齐全时可给 uv build 和 uv sync 加 --offline。

    $out = "dist/cli-$([guid]::NewGuid())"
    uv build --out-dir $out
    if ($LASTEXITCODE) { throw "构建失败" }
    python scripts/check_release.py $out
    if ($LASTEXITCODE) { throw "发行文件检查失败" }
    $wheel = Get-ChildItem -LiteralPath $out -Filter *.whl
    $envDir = Join-Path (Resolve-Path $out) "installed"
    $oldEnv = $env:UV_PROJECT_ENVIRONMENT
    try {
        $env:UV_PROJECT_ENVIRONMENT = $envDir
        uv sync --frozen --no-dev --no-install-project
        if ($LASTEXITCODE) { throw "锁定依赖安装失败" }
        $py = Join-Path $envDir "Scripts/python.exe"
        uv pip install --offline --python $py --no-deps $wheel.FullName
        if ($LASTEXITCODE) { throw "wheel 安装失败" }
        uv pip check --python $py
        if ($LASTEXITCODE) { throw "依赖不兼容" }
        $cli = Join-Path $envDir "Scripts/prism-trader.exe"
        & $cli --help
        if ($LASTEXITCODE) { throw "CLI 启动失败" }
        & $cli daily --help
        if ($LASTEXITCODE) { throw "daily 帮助加载失败" }
    } finally {
        $env:UV_PROJECT_ENVIRONMENT = $oldEnv
    }

构建输出包含源码包和 wheel。若 uv 报缓存目录拒绝访问，先检查运行环境是否允许写入缓存。若离线安装提示找不到稳定版本，请确认锁文件对应的包已在缓存中。直接安装 wheel 时解析器可能缺少索引元数据，上述流程先按锁文件安装运行依赖，再安装 wheel 并检查兼容性。帮助命令不执行采集或模拟任务。
