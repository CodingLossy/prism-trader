import React, {useState} from 'react';
import {Text, View} from 'react-native';
import {marketView} from './localPaper';

const money = n => n == null ? '缺少报价' : n.toLocaleString('zh-CN',{minimumFractionDigits:2, maximumFractionDigits:4});
const time = t => t ? new Date(t).toLocaleString('zh-CN',{hour12:false}) : '无运行记录';

export default function LocalPaper({ctx}) {
  const {data, s, Action, now} = ctx;
  const [id, setId] = useState(null);
  const accounts = data.local_paper || data.paired_paper;
  if (!accounts) return null;
  const account = accounts.find(a => a.id === id);
  return <View style={[s.guide,{marginBottom:16}]}>
    <Text style={s.symbol}>本地模拟策略 · 只读</Text>
    <Text style={s.note}>{data.paired_paper ? '来自已配对私人服务' : '来自离线文件'}，非实盘。点击策略查看或收起详情。</Text>
    {accounts.map(a => <View key={a.id}>
      <Action selected={id===a.id} title={a.id+'　持仓 '+a.positions.length+'　成交 '+a.fill_count+'　挂单 '+a.pending}
        onPress={() => setId(id===a.id ? null : a.id)}/>
      <Text style={s.note}>最近模拟运行 · {time(a.last_run)}</Text>
    </View>)}
    {account && <>
      <Text style={s.section}>{account.id} · 账户记录</Text>
      <Text style={s.note}>更新于 {time(account.updated)}。运行记录不代表当前调度已开启。没有连续净值，不计算累计收益。</Text>
      {['US','HK'].map(m => {
        const v = marketView(account,data,m,now);
        return <View key={m} style={s.entry}>
          <Text style={s.label}>{v.currency} · 模拟现金 {money(v.cash)}</Text>
          <Text style={s.body}>估算权益 {money(v.equity)}</Text>
          {!!v.missing && <Text style={s.warning}>{v.missing} 只缺有效报价，暂停该市场合计估值。</Text>}
          {v.rows.map(p => <View key={p.symbol} style={s.entry}>
            <Text style={s.symbol}>{p.symbol}　{p.shares} 股</Text>
            <Text style={s.note}>平均成本 {money(p.cost)}　浮动盈亏 {money(p.amount == null ? null : p.amount-p.basis)}</Text>
          </View>)}
        </View>;
      })}
      <Text style={s.section}>模拟成交 · 最近 {account.fills.length} / {account.fill_count} 笔</Text>
      {account.fills.map((f,i) => <View key={i} style={s.entry}>
        <Text style={s.label}>{f.date}　{f.side === 'BUY' ? '买入' : '卖出'} {f.symbol}</Text>
        <Text style={s.note}>{f.quantity} 股 × {money(f.price)}　费用 {money(f.fee)} {f.symbol.endsWith('.HK') ? 'HKD' : 'USD'}</Text>
      </View>)}
      <Action title="收起模拟详情" onPress={() => setId(null)}/>
    </>}
  </View>;
}
