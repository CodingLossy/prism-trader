import React, {useState} from 'react';
import {Text, View} from 'react-native';
import Svg, {Polyline} from 'react-native-svg';
import {canonical} from './portfolio';
import {marketView, fillExplanation} from './localPaper';

const money = n => n == null ? '缺少报价' : n.toLocaleString('zh-CN',{minimumFractionDigits:2, maximumFractionDigits:4});
const time = t => t ? new Date(t).toLocaleString('zh-CN',{hour12:false}) : '无运行记录';

function ClosingHistory({rows, s}) {
  if (!rows?.length) return <Text style={s.note}>暂无可核实的收盘权益</Text>;
  const last=rows[rows.length-1];
  if (rows.length===1) return <Text style={s.note}>{last.date} 收盘权益 {money(last.equity)} · 等待下一条记录</Text>;
  const values=rows.map(p => p.equity);
  const lo=Math.min(...values), hi=Math.max(...values);
  const points=values.map((v,i) => [300*i/(rows.length-1),hi===lo ? 40 : 76-72*(v-lo)/(hi-lo)].join(',')).join(' ');
  return <View>
    <Text style={s.note}>收盘权益 · {rows.length} 条记录 · 区间变化 {money(last.equity-values[0])}</Text>
    <Svg height={80} width="100%" viewBox="0 0 300 80">
      <Polyline points={points} stroke={s.colors.green} fill="none" strokeWidth="2"/>
    </Svg>
    <Text style={s.note}>{rows[0].date} 至 {last.date} · 末值 {money(last.equity)}</Text>
  </View>;
}

export default function LocalPaper({ctx, selected}) {
  const {data, s, Action, now} = ctx;
  const [id, setId] = useState(selected || null);
  const accounts = data.local_paper || data.paired_paper;
  if (!accounts) return null;
  const account = accounts.find(a => a.id === id);
  return <View style={[s.guide,{marginBottom:16}]}>
    <Text style={s.symbol}>本地模拟策略 · 只读</Text>
    <Text style={s.note}>{data.paired_paper ? '来自已配对私人服务' : ctx.offline ? '来自离线文件' : '虚构演示账户'}，非实盘。点击策略查看或收起详情。</Text>
    {accounts.map(a => <View key={a.id}>
      <Action selected={id===a.id} title={a.id+'　持仓 '+a.positions.length+'　成交 '+a.fill_count+'　挂单 '+a.pending}
        onPress={() => setId(id===a.id ? null : a.id)}/>
      <Text style={s.note}>最近模拟运行 · {time(a.last_run)}</Text>
    </View>)}
    {account && <>
      <Text style={s.section}>{account.id} · 账户记录</Text>
      <Text style={s.note}>更新于 {time(account.updated)}。运行记录不代表当前调度已开启。曲线按已有记录排列，缺失交易日不补值。</Text>
      {['US','HK'].map(m => {
        const v = marketView(account,data,m,now);
        return <View key={m} style={s.entry}>
          <Text style={s.label}>{v.currency} · 模拟现金 {money(v.cash)}</Text>
          <ClosingHistory rows={account.history?.[m]} s={s}/>
          <Text style={s.body}>估算权益 {money(v.equity)}</Text>
          {!!v.missing && <Text style={s.warning}>{v.missing} 只缺有效报价，暂停该市场合计估值。</Text>}
          {v.rows.map(p => <View key={p.symbol} style={s.entry}>
            <Action title={p.symbol+'　'+p.shares+' 股 · 查看行情'} onPress={() => ctx.detail(p.symbol)}/>
            <Text style={s.note}>平均成本 {money(p.cost)}　浮动盈亏 {money(p.amount == null ? null : p.amount-p.basis)}</Text>
          </View>)}
        </View>;
      })}
      <Text style={s.section}>模拟成交 · 最近 {account.fills.length} / {account.fill_count} 笔</Text>
      {account.fills.map((f,i) => <View key={i} style={s.entry}>
        <Text style={s.label}>{f.date}　{f.side === 'BUY' ? '买入' : '卖出'} {f.symbol}</Text>
        <Text style={s.note}>{f.quantity} 股 × {money(f.price)}　费用 {money(f.fee)} {f.symbol.endsWith('.HK') ? 'HKD' : 'USD'}</Text>
        <Text style={s.note}>{fillExplanation(f)}</Text>
        <Action title={'查看 '+f.symbol+' 行情'} onPress={() => ctx.detail(canonical(f.symbol))}/>
      </View>)}
      <Action title="收起模拟详情" onPress={() => setId(null)}/>
    </>}
  </View>;
}
