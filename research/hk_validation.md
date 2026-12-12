# 港股数据抽样核验 · 2026-12-12

通过长桥只读接口获取三家公司 2016 至 2025 财年数据。每家公司都有 10 个财年的总资产、总负债、营业收入、净利润和经营现金流，共 150 个金额。将原始快照在独立数据库重放后，三个批次的 SHA-256 均一致，重复导入没有新增批次。

## 资产负债表

以下结果覆盖 2024、2025 两个财年。金额按原文列报单位换算，允许半个列报单位的舍入差，负债除以资产的绝对误差上限为 0.000001。

| 公司与核验原文 | 长桥币种 / 原文币种 | 2025 年负债占资产 | 两年核验结果 |
| --- | --- | ---: | --- |
| [腾讯 700.HK](https://www1.hkexnews.hk/listedco/listconews/sehk/2026/0409/2026040901231.pdf) | HKD / CNY | 39.1332% | 仅比例一致 |
| [港交所 388.HK](https://www.hkexgroup.com/-/media/HKEX-Group-Site/ccd/Media-Centre/hkexnews/2026/260226news/260226news_eng.pdf) | HKD / HKD | 89.8878% | 两项金额及比例一致 |
| [小米 1810.HK](https://www1.hkexnews.hk/listedco/listconews/sehk/2026/0428/2026042800526.pdf) | HKD / CNY | 47.5841% | 仅比例一致 |

长桥对腾讯和小米返回港元，原文以人民币列报。比例相符仍无法确认换算汇率或绝对金额。其余年份、营业收入、净利润及经营现金流仅检查字段是否存在。港交所披露的收入及其他收益与供应商营业收入可能存在口径差异，暂不直接比较。

在仓库根目录依次对上述三个代码运行 `uv run python -m prism_trader.hk sync 700.HK` 和 `uv run python -m prism_trader.hk check 700.HK`，替换命令中的代码即可。核验基准见仓库 research/hk_balance_reference.json。供应商更新后结果可能变化。

## 公告链接

三家公司各取回 50 条公告记录，其中各 26 条符合披露易 HTTPS 域名、PDF 路径及香港发布日期规则，其余共 72 条为长桥镜像。抽查了[腾讯](https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1118/2026111800449_c.pdf)、[港交所](https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1106/2026110600218_c.pdf)、[小米](https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1124/2026112400539_c.pdf)各一份原文，股票代码及截至 2026 年 9 月 30 日的报告期均吻合。

公告索引来自长桥。链接规则不能证明正文真实性、公告覆盖率或推送时效。回测须按本地采集时间截取快照，不能假设历史报表在当时就能从本系统读到。本次抽样没有评估策略收益。
