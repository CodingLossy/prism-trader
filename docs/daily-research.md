# 用本地日线做研究

五个研究命令共用一个行情来源。选择文件时，程序将 CSV 或 Parquet 只读导入内存，不写入行情库，不联网补缺，不读取其他来源的价格。文件只用于本次研究，模拟盘、盯盘和回测继续使用各自的配置。

## 无账户试跑

在仓库根目录用单独的演示库生成虚构数据。请使用未占用的数据库文件名。

```sh
uv run prism-trader --db data/tutorial.duckdb demo-data --start 2018-01-01 --end 2024-12-31 --adjust ratio
uv run prism-trader --db data/tutorial.duckdb analog AAPL.US --daily-source demo
```

## 准备文件

将自己有权使用的日线放入已被 Git 忽略的 data 目录。CSV 使用 UTF-8 和逗号分隔。Parquet 使用同名列。下面的虚构样例可验证格式，研究需要更长的历史。

```csv
symbol,trade_date,open,high,low,close,volume,source,adjust
ABC.US,2024-01-02,99,102,98,100,100000,demo,ratio
SPY.US,2024-01-02,450,456,449,455,200000,demo,ratio
```

- 每行是一只股票的一个交易日。代码使用大写后缀 .US 或 .HK，港股代码应与股票池完全一致。trade_date 使用交易所当地日期 YYYY-MM-DD。Parquet 也接受日期类型。
- open、high、low、close 必须为同一口径的有限正数。volume 和 turnover 可省略，提供时须为非负有限数。可选 frequency 只接受 1d。重复记录、周末、价格矛盾会导致整个文件被拒绝。
- source 是同一份文件共用的公开来源标识，限 1 至 48 位，字母或数字开头，可含点、连字符和下划线。该字段会进入报告和手机快照，勿填写密钥、账户或私人路径。
- adjust 全文件必须一致。优先使用 ratio 等比前复权。forward 表示供应商前复权，减法前复权会影响历史收益率。程序不会把不复权数据转换成复权数据，也无法核实文件声明的真实性。只提供复权收盘价的文件不能直接使用。
- 美股需要 SPY.US，港股需要 2800.HK。缺基准时相应研究不可用。雷达还需要股票池成员，组合风险需要权重文件中的全部标的。事件研究仍需本地事件归档或 SEC 数据，日记复盘仍需日记备份。

## 检查并运行

```sh
uv run prism-trader daily-check --daily-file data/bars.csv
uv run prism-trader analog ABC.US --daily-file data/bars.csv
uv run prism-trader radar --market US --daily-file data/bars.parquet
uv run prism-trader portfolio-risk --weights data/weights.json --daily-file data/bars.csv
uv run prism-trader event-study ABC.US --daily-file data/bars.csv
uv run prism-trader journal-review data/prism-journal-backup.json --daily-file data/bars.csv
uv run python -m prism_trader.mobile_api --study ABC.US --daily-file data/bars.csv --export-json results/daily.prism.json
```

不传文件时，默认读取 DuckDB 的 derived / ratio。可通过 --daily-source 和 --daily-adjust 指定唯一的库内来源与口径。文件模式禁止用这两个参数覆盖文件声明。手机私人服务会在授权请求时检测文件更新，更换来源或复权口径后需要重启。[个人行情源与手机配对](private-sync.md)研究快照保留来源和口径，日报与盯盘仍各自判断时效。手机端导入 .prism.json，原始日线留在电脑上。

## 解读报告

daily-check 输出覆盖摘要。研究报告的 daily 字段记录同一套来源信息，实际读取行情后还包括以下统计。

| 字段 | 含义 |
| --- | --- |
| as_of / end | 本次读取时间和可选截止日。按市场常规收盘时刻过滤未收盘数据 |
| requested / available / rows | 请求标的数、有可见日线的标的数、可见行数 |
| oldest_last_close / latest_close | 各有数据标的末次收盘的最早值及最晚值，使用 UTC |
| missing_vs_market_union | 每个标的相对同市场日期并集缺少的行数合计，包含上市前等差异 |
| flagged | 行情库质量标记数。文件没有库内交叉核对记录，显示 null |

覆盖统计不证明历史完整。若同市场所有标的同时缺失某天，并集无法发现。常规收盘时间未单独处理提前收市。文件使用当前版本，历史截止日只截取行情，无法还原当时已经发布的修订版本。请同时核对各模块的样本数、排除原因及行情截止日。
