import React, {useMemo, useState} from 'react';
import {Text, View} from 'react-native';
import {archive, availability} from './archive';

export default function SnapshotReview({ctx, stamp, open, history}) {
  const {data, now, s, Action} = ctx;
  const {daily, stocks, news} = useMemo(() => archive(data), [data]);
  const [limit, setLimit] = useState(20);
  const total = daily.length + stocks.length + news.length;
  if (!history) return <View style={s.guide}>
    <Text accessibilityLiveRegion="polite" style={s.symbol}>离线快照已导入</Text>
    <Text style={s.note}>每日研究 · {availability(data.daily, now)}　候选 {daily.length} 条</Text>
    <Text style={s.note}>盯盘 · {availability(data.watch, now)}　股票 {stocks.length} 只，资讯 {news.length} 条</Text>
    <Text style={s.note}>研究同步 · {availability(data.research, now)}　文件不会自动更新</Text>
    <View style={s.row}>
      {!!total && <Action title="查看历史记录" onPress={() => open('history')}/>}
      <Action title="采集状态" onPress={() => open('health')}/>
    </View>
  </View>;
  return <View style={{gap:12}}>
    <Text style={s.warning}>历史数据 · 只读 · 非实时行情</Text>
    <Text style={s.note}>文件生成于 {stamp(data.generated)}。仅显示文件内保留的记录，过期数据不会用于当前行情或估值。</Text>
    <Action title="返回首页" onPress={() => open(0)}/>
    {[[data.daily,'每日候选',daily], [data.watch,'盯盘报价',stocks], [data.watch,'关联资讯',news]].map(([part,title,rows]) =>
      <View key={title}>
        <Text style={s.section}>{title} · {availability(part, now)}</Text>
        {!!part.at && <Text style={s.note}>采集于 {stamp(part.at)}</Text>}
        {!rows.length && <Text style={s.note}>文件未保留这部分明细。</Text>}
        {rows.slice(0,limit).map((r,i) => <View style={s.entry} key={i}>
          <Text style={s.label}>{r.symbol}</Text>
          <Text style={s.body}>{r.title ?? (r.score != null ? '历史评分 '+r.score :
            r.price != null && r.at ? '历史报价 '+r.price+' · '+stamp(r.at) : '无可核实报价')}</Text>
        </View>)}
      </View>)}
    {Math.max(daily.length,stocks.length,news.length) > limit &&
      <Action title="显示更多历史记录" onPress={() => setLimit(limit+20)}/>}
  </View>;
}
