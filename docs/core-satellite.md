# 核心与卫星离线实验

沿用原执行实验的三段历史、10 万美元起始资金、六只 ETF、四种执行方式和两档成本。所有区间均已用于此前的研究，属于探索性对照。预先固定月度核心目标为 60% SPY，卫星部分为原五行业配置的 40%，不调参。行业组原目标合计 96%，因此组合最大证券目标为 98.4%。无借贷，剩余为现金。核心和行业基金可能包含相同公司，并不等同独立风险来源。

- core_dynamic 为主实验。月初使用原动态预算限制卫星，预算为零时卫星清空，SPY 仍以 60% 为目标。
- core_static 用静态行业权重，检查卫星择时效果。
- market_matched 全部证券目标用 SPY 实现，月度目标总仓位与主实验相同，检查行业选择带来的差异。
- core_only 每月只持有目标 60% 的 SPY。buy_hold 首次以 98.4% 配置 SPY，此后不再调仓。
- 原六组对照全部保留。由于现金有限或取整，目标与实际成交可能有偏差。原动态组为市场环境归因的参照，行业选择的收益差应直接与 market_matched 比较。

主要比较单边 10 基点整股即时可用模式，并检查双倍费用、卖款延迟及次日补单。按各期累计收益、最大回撤、换手和买入不足次数分别报告，不根据结果更换主对照。该实验不更改现金判断、熔断或模拟交易行为。复现命令如下，输入与 sector-lab.md 的整股实验一致。

    uv run --offline --frozen --with exchange-calendars python scripts/execution_validation.py INPUT core.json --core-satellite

## 分离开盘成交和收盘信号的价格敏感性

    uv run --offline --frozen --with exchange-calendars python scripts/sector_sensitivity.py YAHOO TENCENT output.json

沿用双源核对的两个目录和容差。以 Yahoo 为基线，只针对两侧均有效且超差的字段在内存副本中试算。缺日与无效记录继续沿用原值。若任一标的没有共同有效记录或原始文件摘要不符则中止。

- open_only 只替换开盘成交价，保留原始决策。
- signal_only 只将替代收盘价乘以原复权因子后用于信号，不改变成交开盘或收盘估值。该方法不能验证复权因子本身。
- both 同时替换上述两个输入。三种试算均与 baseline 对照，绝不写回输入。

changes.votes 逐月比较策略权重，即使预算为零也检查选股变化。budgets 记录预算变化。targets 逐组记录计划有差异的日期、原目标、新目标及总仓位变化，包含月中新增或取消的计划。trials 只比较动态卫星与等仓位宽基的累计净收益及差额。没有变化不代表行情完全正确。
