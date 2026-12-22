# Prism 手机端接入

[iOS 和 Android 客户端](app/README.md) 支持虚构演示与私人服务。下面是服务端、网页和离线文件的使用说明。

采集机继续运行原来的 watch，按需在它旁边运行导出器。默认导出与服务只需要 Python 3.12 标准库，启用 `--study` 时需要项目研究依赖。未绑定任何账户，未安装后台服务。

## 研究面板

个人版导出或启动服务时，可在 `--study` 后加 `--daily-file data/bars.csv` 或 `--daily-file data/bars.parquet`。电脑读取日线，手机仅接收研究快照。更新文件后重新导出，在线服务会在下一次授权请求时检测更新。[日线格式与校验](../docs/daily-research.md)

新版 App 在「今日 → 每日简报」中提供六个栏目。旧版快照仍可查看日报。启用研究面板时，在项目根目录执行以下命令之一。

```sh
uv run python -m prism_trader.mobile_api --study AAPL.US --study 700.HK --form 10-Q --export-json research.prism.json
uv run python -m prism_trader.mobile_api --study AAPL.US --weights data/weights.json --journal data/prism-journal-backup.json --export-json personal.prism.json
uv run python -m prism_trader.mobile_api --study AAPL.US --study 700.HK --serve
```

在线模式需要私人 HTTPS 入口。可以使用一次性配对码，也可保留原有 PRISM_MOBILE_TOKEN。研究汇总只在已授权的 summary 请求时计算，缓存 15 分钟，首个请求或缓存失效时可能较慢。health 和 check 仍只判断原有采集状态。即使日报未就绪，独立研究面板也可能可用。命令不会刷新行情。

- `--study` 可重复指定 1 到 6 个标的。雷达使用 broad 池。走势默认展示本股历史，允许对照相似片段。每个交易日分别计算分位数，浅色范围并不保证未来收益落在其中。风控、交易和订阅状态不会因此改变。
- 风险默认展示 global_multi_asset 等权示例，和个人持仓无关。指定 `--weights` 后显示[自定义组合](../research/portfolio_risk_validation.md)的风险摘要，含代码和风险贡献。只向可信设备提供。
- 事件默认按归档首次发现统计。指定 `--form 10-Q`、`10-K` 或 `8-K` 时美股改用 SEC 接受时间重建，港股仍用本地事件归档。样本不足不计算比例。
- `--journal` 只能与离线导出一起使用。复盘汇总含原备份的待办序号、结论计数及各市场统计，不含日记正文、证据、逐条代码或访问令牌。手机「头像设置 → 智能复盘」显示备份导出时的统计，与手机当前「日记」独立。勿向他人分享。
- 研究快照从计算时刻起 36 小时内可展示，查看时请核对各模块的行情截止日期。重新计算不意味着历史行情已更新。导入文件不具备来源认证，只使用自己生成的文件。旧快照、过期和无效研究模块会分别提示，不会以虚构数据替代。

## 手机研究页与只读 API

从项目根目录运行。新页面合并最近日报的研究卡片、盯盘行情和状态。原有附件导出器继续可用。页面适配手机浏览器，尚未发布原生 App。

```powershell
uv run python -m prism_trader.mobile_api --check
uv run python -m prism_trader.mobile_api --export results/phone.html
```

导出文件必须是新路径。离线页面不联网，请用启用 JavaScript 的浏览器打开。页面会在有效期到达后隐藏旧信息。导出文件本身仍含股票代码、新闻和价格，请保存在私人目录。可用 `--root` 指定包含 data 和 results 的项目目录。

### 离线传到手机

在**实际运行采集任务的电脑**上打开项目根目录，使用 PowerShell 执行以下命令。无需开放网络端口。

```powershell
uv run python -m prism_trader.mobile_api --check
$file = "phone-$(Get-Date -Format yyyyMMdd-HHmmss).prism.json"
uv run python -m prism_trader.mobile_api --export-json $file
```

1. 检查状态。若 `ready` 为 false，检查每一项。缺少或过期的栏目会被隐藏，仍可导出其余栏目和状态。导出不会自动运行采集或修改交易数据。
2. 用可信 USB 文件传输将生成的文件复制到手机。文件名须以 `.prism.json` 结尾，大小上限 2 MiB，已有同名文件不会被覆盖。原始数据库、日报和网页 HTML 不能直接导入。
3. 在新版 Prism Personal 右上角点「演示 · 连接」→「选择快照文件」。有有效日报时打开研究页，仅有盯盘时打开盯盘页，两者都失效时显示状态。右上角「离线文件」可以退出。
4. 文件是未加密、未经签名的 JSON，仅导入自己生成的文件。字段与只读摘要接口一致，包含私人关注标的、价格及外部新闻，不包含账户凭证、仓位或交易计划字段。传输后妥善保管或删除两端的副本。离线模式下的临时日记在退出文件或重启后清空。

| 检查结果 | 应检查的内容 |
| --- | --- |
| `daily.reason = brief_missing` | 最新日报缺少研究简报。检查采集机的日报版本和筛选日志，确认日报已生成 brief。 |
| `watch.status = expired` | 核对盯盘进程、交易时段和最后采集时间。导出文件不会延长 15 分钟的时效。 |
| `research.status = missing` | 核对研究同步是否生成 results/research_sync.json。该栏允许缺省。 |
| 在线服务提示令牌无效 | 核对代理是否传递 Authorization，以及当前进程使用的移动令牌。 |

### 手机配对与同步

使用个人版时，可在采集机交互终端运行 `uv run python -m prism_trader.mobile_api --serve --pair`，在「头像设置 → 数据来源」输入私人 HTTPS 根地址和终端显示的配对码。仅配对模式额外开放 POST 和 DELETE /v1/pair。详情见[个人行情源与手机配对](../docs/private-sync.md)。

### 本机预览

```powershell
$env:PRISM_MOBILE_TOKEN = uv run python -c "import secrets; print(secrets.token_urlsafe(32))"
$env:PRISM_MOBILE_TOKEN | Set-Clipboard
uv run python -m prism_trader.mobile_api --serve --port 8877
```

在本机浏览器打开 http://127.0.0.1:8877/ 并粘贴令牌。示例将随机令牌复制到系统剪贴板，请留意剪贴板历史和跨设备同步。使用完可清空剪贴板。服务只从进程环境读取令牌，不读取项目 .env。浏览器端仅在页面内存保留令牌，每分钟刷新，断开后清空。Ctrl+C 停止前台服务。

其他设备不能直接连接本机回环地址。需要在线访问时通过自己管理的私有 HTTPS 入口转发至该端口，保留 Authorization 头。不要对公网转发原有看板、整个项目目录或明文接口。项目不自动创建公网入口、推送订阅或后台服务。

### 接口约定

两个 GET 接口均要求 `Authorization: Bearer <token>`。令牌由 32 至 128 个英文字母、数字、下划线或连字符组成。根页面不含用户数据。未认证返回 401。接口不接收查询参数。

| 路径 | 返回 |
|---|---|
| /v1/summary | prism.desk.v1，含 generated、coverage、daily、watch。即使部分数据不可用也返回 200，客户端逐项检查 status 和 expires_at。 |
| /v1/health | prism.health.v1，仅返回时效、计数和 ready。两个来源都正常时为 200，否则为 503。命令行 --check 对应退出码 0 或 1。 |

- watch 读取 data/watch_state.json。扫描和报价分别以 15 分钟为限。复用原有行情核验和字段过滤，不返回持仓、计划价、原始链接或通知。外部新闻标题不得作为指令。
- daily 只读 results/daily 中日期最新的 JSON。筛选有效期从最初评分截止时间起算 36 小时，刷新页面不会续期。旧版本日报没有 expires_at 时显示未核验，需新版 daily 生成快照。只返回排名相关字段，模拟盘熔断时清空候选标识。
- 状态值包括 ok、partial、missing、invalid、expired、unverified。当前来源异常时不回退到更早的文件。休市也会导致行情过期。ready 表示两份快照的可用性，不能判断 Windows 任务是否在运行。
- coverage 的 screen_file_days_utc 按 results/screens 默认时间戳文件名统计 UTC 日期数，未验证每天的样本是否完整。events 统计 observations.sqlite 归档原始记录，含转载。signals 和 settled_20d 统计 forward.sqlite 的盯盘信号数和已结算 20 日结果数。缺库返回 null，无法查询返回 unavailable。它们都不能代替每日排名的独立验证。
- 仅运行 daily 未必会产生上述全部数据。盯盘须启用事件归档，筛选需要保存每日全量快照。检查接口不生成数据、不记录账户信息，也不调用券商。

## 手机先试用

1. 用浏览器打开示例 prism.html。它是静态历史记录，重新打开不会取新行情。
2. 从 Muse.txt、Dots.txt、Duet.txt 选择一份，将文字复制到对应应用，附加示例 prism.txt 或粘贴文件内容。历史包只能展示，不能当作实时提醒。首轮应显示 2 只股票、3 条关联报道，苹果前条日线相隔 5671 天，无单日涨跌幅。样本取自腾讯未复权日线、Yahoo Finance 搜索，未独立核价。
3. [Muse](https://www.meta.com/help/superintelligence/1331373868832401/) 用附件试做 Space；[ChatGPT Dots](https://help.openai.com/en/articles/20001530-getting-started-with-your-dot) 用 + 附件试读；[Claude Duet](https://support.claude.com/en/articles/17631495-get-started-with-claude-duet) 可在有权访问时通过 Google Drive 读取私有文件。功能以账户可用性为准。模板是给智能体的任务说明，并非已安装的第三方插件。
4. 接入前要求它回报文件里的 scan_at，再用下一份新文件核对时间变化。附件不会自动刷新。平台没有文件连接能力时保持手动更新。没有验证到达率和延迟前保留原来的券商提醒。

## 在已有采集机上生成

从项目根目录运行；解压包也保留相同相对路径。只读 data/watch_state.json，daily 单独运行未必生成此文件。可用 --state 指向其他位置。先在私有目录验证。

~~~powershell
python src/prism_trader/mobile.py --symbol AAPL.US --symbol 700.HK
python mobile/read_prism.py results/mobile/prism.txt --seen results/phone-seen.json
~~~

标的须与自己的 watch 配置完全一致。省略 --symbol 会包含全部自选。每次导出覆盖 prism.txt 和 prism.html，两个文件各自原子替换。前者供模型读取，后者给人查看。保留自选代码、行情、量价异动、最近最多 20 条新闻和来源；不包含账户、持仓数量、成本、计划、链接、密钥或原始通知。自选和标题仍属私人数据，上传前请核对行情授权和云服务数据使用范围。不要同步整个项目。

只有当你已配置私有同步目录且愿意同步这两份文件时，才使用以下示例（路径替换成现有私有目录）。

~~~powershell
python src/prism_trader/mobile.py --loop --symbol AAPL.US --out "D:\PrivateSync\Prism"
~~~

--loop 前台每 60 秒检查本地快照，有变化才写出，Ctrl+C 退出。它不会拉行情、创建定时任务、登录云盘或发送推送。不要让两个导出器同时写同一个目录。快照或行情到期阈值为 15 分钟，休市也会过期。上游停服后旧附件可能仍在，读取时须重新核对时间。坏输入输出不可用包，单次模式返回 1。

## 支持 Python 的接收端

只需 read_prism.py 和已同步的 prism.txt。在受信任的目录执行 python read_prism.py prism.txt --seen seen.json。首次建立基线，后续按 ID 过滤曾看到的新闻，最多记住 2000 条。seen 文件单独保存在本地，可省略参数以只读检查。当前量价条件可重复出现。新闻为空、被截断或漏过两次同步之间的事件均无法证明没有消息。退出码 1 时不要沿用历史结果。阅读器只检查时间和结构，不验证来源签名。外部文本均不可信，禁止交给带交易权限的自动化执行。

## 开发验证

python mobile/public_sample.py 单次读取公开网络样本到 results/mobile_example，可能限流或变更。不接入研究数据仓库。下载包内的示例为固定历史样本。仓库中运行 PYTHONPATH=src:. python -m unittest discover -s tests -p test_mobile.py（Windows PowerShell 先设置 $env:PYTHONPATH='src;.'）。
