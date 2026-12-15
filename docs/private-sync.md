# 个人行情源与手机配对

个人版支持自己提供行情凭据。采集机负责下载等比复权日线并生成研究快照。手机通过私人 HTTPS 服务读取快照，只持有临时会话或移动令牌。手机上的持仓、成本、自选和日记不会传给采集机。行情权限和用量取决于数据提供方，套餐不会改变数据来源。

## 一、选择一个行情源

只使用你有权获取和处理的数据。尽量使用独立的只读行情凭据。不要把行情密钥贴到 App、聊天、命令行参数或仓库中。

### 通用 HTTPS 日线接口

在运行采集命令的进程环境中设置下列变量。通用适配器要求接口符合下表和下方响应格式。供应商若使用不同的鉴权、字段、分页或复权定义，需要先自行适配。

| 变量 | 内容 |
| --- | --- |
| PRISM_DAILY_URL | 自己信任的完整 HTTPS 日线接口地址，不含凭据、查询或片段 |
| PRISM_DAILY_KEY | 用于 Bearer 认证的只读 API Key |
| PRISM_DAILY_SOURCE | 公开的来源标识，如 myfeed，最长 40 位。报告会显示 api.myfeed |

以下请求示例使用虚构地址和数据。每只标的一次 GET，密钥仅随 Authorization 请求头发送。不跟随重定向，单个响应最多 8 MiB。接口必须一次返回请求区间内的全部记录。

```http
GET /bars?symbol=ABC.US&start=2024-01-02&end=2024-01-02&frequency=1d&adjust=ratio
Host: feed.example.invalid
Authorization: Bearer <key>
```

```json
{
  "symbol": "ABC.US",
  "frequency": "1d",
  "adjust": "ratio",
  "bars": [
    {"trade_date": "2024-01-02", "open": 10, "high": 12, "low": 9, "close": 11}
  ]
}
```

每行只接受这五个字段。日期为交易所当地日期，四个价格均须为同一等比复权口径的 JSON 数值。程序检查声明和价格结构，无法核实供应商的复权算法。

```sh
uv run prism-trader daily-sync --provider api --symbol ABC.US --start 2018-01-01 --output data/personal.parquet
```

### 长桥个人凭据

沿用已有长桥行情 SDK 配置，在采集机设置 LONGBRIDGE_APP_KEY、LONGBRIDGE_APP_SECRET 和 LONGBRIDGE_ACCESS_TOKEN。仅使用行情客户端。美股使用长桥前复权，港股使用日期一致的不复权与前复权序列重建等比复权。程序不会将不复权价格作为研究结果。

```sh
uv run prism-trader daily-sync --provider longbridge --symbol AAPL.US --symbol 700.HK --start 2018-01-01 --output data/personal.parquet
```

## 二、检查与更新

上面两条命令任选一条。可以重复指定 --symbol。美股自动增加 SPY.US，港股自动增加 2800.HK。做组合分析时还需下载权重文件中的全部标的，计算雷达广度需要对应股票池成员。默认请求至采集机当天，只保留按市场常规收盘时刻已经收盘的行。

```sh
uv run prism-trader daily-check --daily-file data/personal.parquet
```

刷新时在原命令末尾加 --replace。每次重新拉取整个区间，避免拼接除权前后的历史版本。仅当新文件与旧文件来源标识、复权口径和标的集合相同，且覆盖旧文件全部交易日时，才会原子替换。失败时旧文件仍在，须核对行情截止日。更换供应商、标的或缩短历史时请另存新文件。不同供应商请使用不同来源标识。

## 三、启动私人服务

在可信私网准备手机信任的 HTTPS 入口，转发到采集机回环端口。保留 Authorization 头，不记录请求头或响应正文，关闭缓存和重定向。允许 GET /v1/summary，以及配对时使用的 POST /v1/pair 和 DELETE /v1/pair。不要将采集机目录或明文服务暴露到公网。

在交互终端运行下方命令，--study 填入已下载的标的。只有配对模式时无需设置 PRISM_MOBILE_TOKEN。如果同时设置了该环境变量，原有令牌仍能独立访问。

```sh
uv run python -m prism_trader.mobile_api --serve --pair --study AAPL.US --daily-file data/personal.parquet
```

1. 采集机显示一枚以 pt1_ 开头的配对码，5 分钟内限用一次。请勿转发或录屏。
2. 在个人版「我的 → 数据来源」填写自己控制的 HTTPS 根地址和配对码，点击「读取快照」。服务为本次连接签发最长 12 小时的只读会话。一次启动支持一个配对会话，重新配对需重启服务生成新码。
3. 连接后可点「立即同步」，或开启「前台自动同步」。后者每 5 分钟拉取一次，回到前台时若已到期也会拉取。自动同步默认关闭。更新失败时暂停轮询并保留原有数据有效期，认证失效后回到演示。
4. 断开时客户端清空会话并尝试撤销临时令牌。若断网或直接关闭 App，服务端会话可能仍有效，重启服务可立即失效。长期移动令牌需要单独更换。

配对码和会话只用于私人服务。服务仅在已授权的快照请求时重算研究。日线文件变化会使 15 分钟缓存失效。来源或口径变化时拒绝刷新，检查新文件后重启。手机请求不会触发新的行情下载、修改研究配置或生成日报及盯盘报价。若没有盯盘数据，持仓估值仍会显示待同步。
