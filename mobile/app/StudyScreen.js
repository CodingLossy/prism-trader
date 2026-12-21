import React, { useState } from 'react';
import {light, dark} from './theme';
import { useColorScheme, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import Svg, { Line, Polygon, Polyline } from 'react-native-svg';
import { chart, events, usable } from './study';

const sections = ['日报', '雷达', '走势', '风险', '事件', '复盘'];
const labels = ['先触上界', '先触下界', '均未触及', '顺序不明'];
const pct = n => Number.isFinite(n) ? (n*100).toFixed(2) + '%' : '暂无';
const num = n => Number.isFinite(n) ? n.toFixed(3) : '暂无';
const day = d => typeof d === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(d) ? d : '日期缺失';
const marketName = m => m === 'US' ? '美股' : '港股';

function Metric({name, value}) {
  const styles = useStudyStyles();
  return <View style={styles.metric}><Text style={styles.label}>{name}</Text>
    <Text style={styles.value}>{value}</Text></View>;
}

function Radar({data, s}) {
  return ['US','HK'].map(key => {
    const m = data[key];
    if (!['ok','partial'].includes(m?.status)) {
      return <Text key={key} style={s.note}>{marketName(key)} · 基准数据不足</Text>;
    }
    const b = m.breadth;
    const trend = m.trend === 'up' ? '上行' : m.trend === 'down' ? '下行' : m.trend === 'mixed' ? '方向不一' : '趋势不足';
    return <View key={key} style={s.entry}>
      <View style={s.row}><Text style={s.symbol}>{marketName(key)} · {trend}</Text>
        <Text style={s.note}>{day(m.session)}</Text></View>
      <Metric name="20 日涨跌" value={pct(m.return20)}/>
      <Metric name="20 日年化波动" value={pct(m.volatility20)}/>
      <Metric name="历史波动分位" value={pct(m.volatility_percentile)}/>
      <Metric name="距 60 日收盘高点" value={pct(m.drawdown60)}/>
      <Text style={s.note}>广度样本 {b.usable} / {b.total}</Text>
      {b.status === 'ok' ? <>
        <Metric name="20 日上涨占比" value={pct(b.advancing20)}/>
        <Metric name="站上 20 日均线" value={pct(b.above_ma20)}/>
      </> : <Text style={s.warning}>样本不足，暂停显示广度。</Text>}
    </View>;
  });
}

function Fan({fan, s}) {
  const styles = useStudyStyles();
  const [h, setH] = useState(20);
  const g = chart(fan);
  return <>
    <View style={styles.plot}>
      <Svg width="100%" height={168} viewBox="0 0 300 160" preserveAspectRatio="none">
        <Polygon points={g.outer} fill={s.colors.outer}/>
        <Polygon points={g.inner} fill={s.colors.inner}/>
        <Line x1="0" x2="300" y1={g.zero} y2={g.zero} stroke={s.colors.muted} strokeDasharray="4 4"/>
        <Polyline points={g.median} stroke={s.colors.median} fill="none" strokeWidth="2.4"/>
        <Line x1={15*h} x2={15*h} y1="0" y2="160" stroke={s.colors.red}/>
      </Svg>
      <View style={s.row}><Text style={s.note}>起点 0%</Text><Text style={s.note}>第 20 日</Text></View>
      <Text style={s.note}>纵轴 {pct(g.min)} 至 {pct(g.max)} · 虚线为零</Text>
    </View>
    <Text style={s.note}>浅色 P10–90 · 深色 P25–75 · 实线中位数</Text>
    <View style={s.row}>
      {[1,3,5,10,20].map(n => <Pressable key={n} accessibilityRole="button" accessibilityState={{selected:h===n}}
        style={[styles.period, h===n && styles.active]} onPress={() => setH(n)}>
        <Text style={h===n ? styles.on : styles.label}>{n}日</Text></Pressable>)}
    </View>
    <Metric name="中位数" value={pct(fan.p50[h-1])}/>
    <Metric name="P10–90" value={pct(fan.p10[h-1]) + ' 至 ' + pct(fan.p90[h-1])}/>
    <Metric name="P25–75" value={pct(fan.p25[h-1]) + ' 至 ' + pct(fan.p75[h-1])}/>
  </>;
}

function Analog({data, s, Action}) {
  const [model, setModel] = useState('baseline');
  if (data.status !== 'ok') return <Text style={s.warning}>历史片段不足或查询窗口有缺口，暂停展示。</Text>;
  const dist = data[model], v = data.validation;
  return <>
    <Text style={s.note}>行情截止 {day(data.session)} · 起点为次日开盘</Text>
    <View style={s.row}>{['baseline','analogs'].map((key,i) =>
      <Action key={key} title={['本股历史','相似案例'][i]} selected={key===model} onPress={() => setModel(key)}/>)}</View>
    <Text style={s.body}>{dist.n} 个非重叠结果窗口 · 历史分布</Text>
    <Fan fan={dist.fan} s={s}/>
    <Text style={s.section}>20 日内首次触及</Text>
    <Text style={s.note}>上界 +{pct(data.take)} · 下界 −{pct(data.stop)} · 按日线顺序统计</Text>
    {events.map((key,i) => <Metric key={key} name={labels[i]}
      value={dist.events[key].count + ' 次 · ' + pct(dist.events[key].count/dist.n)}/>)}
    <Text style={s.note}>历史比例不代表未来概率。区间按日独立统计，不能视作一条可实现的交易路径。</Text>
    <Text style={s.section}>滚动验证 · {v.periods} 期</Text>
    <Metric name="Brier 基准 / 相似（越低越好）" value={num(v.baseline?.brier)+' / '+num(v.analogs?.brier)}/>
    <Metric name="第 20 日原始区间覆盖率" value={pct(v[model]?.coverage80)}/>
    {Array.isArray(dist.calibrated_day20) && dist.calibrated_day20.length===2 &&
      <Metric name="第 20 日校准区间" value={dist.calibrated_day20.map(pct).join(' 至 ')}/>}
    {model === 'analogs' && <Text style={s.section}>案例 · 信号日与第 20 日涨跌</Text>}
    {model === 'analogs' && data.cases.map((item,i) => <Metric key={i}
      name={day(item.signal)+' · '+labels[events.indexOf(item.event)]} value={pct(item.change)}/>)}
  </>;
}

function Risk({data, s}) {
  if (data.status !== 'ok') return <Text style={s.warning}>组合行情不足，请检查完整性及权重文件。</Text>;
  const list = Object.entries(data.contribution).sort((a,b) => b[1]-a[1]);
  return <>
    <Text style={s.symbol}>{data.source === 'custom' ? '自定义组合' : data.source === 'example' ? '虚构组合' : '全球多资产等权示例'}</Text>
    <Text style={s.note}>{day(data.session)} · {Number.isInteger(data.usable) ? data.usable : 0} 个有效交易日</Text>
    <Metric name="年化波动率" value={pct(data.volatility)}/>
    <Metric name="单日历史 VaR 95%" value={pct(data.daily_loss.var95)}/>
    <Metric name="单日尾部平均损失" value={pct(data.daily_loss.cvar95)}/>
    <Metric name="历史最差单日损失" value={pct(data.daily_loss.worst)}/>
    <Text style={s.section}>风险贡献</Text>
    <Text style={s.note}>按样本协方差估计。负值表示抵消部分波动。条长按绝对值显示，最高显示至 100%。</Text>
    {!list.length && <Text style={s.note}>组合方差为零，无法分解。</Text>}
    {list.map(([symbol,n]) => <View key={symbol}>
      <Metric name={symbol} value={pct(n)}/>
      <View style={s.track}><View style={{height:4,backgroundColor:n<0?s.colors.red:s.colors.green,
        width: Math.min(100,100*Math.abs(n))+'%'}}/></View>
    </View>)}
  </>;
}

function Events({data,s}) {
  return <>
    <Text style={s.body}>{data.source === 'sec_accepted_retrospective' ?
      'SEC 历史重建 · '+String(data.form)+' · 非实时发现' :
      data.source === 'archive_first_seen' ? '归档首次发现' : '事件数据未就绪'}</Text>
    {Number.isInteger(data.eligible_events) && <Text style={s.note}>初筛通过 {data.eligible_events} 条 · 结算时还会排除重叠或不完整的窗口</Text>}
    {data.status !== 'available' ? <Text style={s.warning}>样本不足或缺少行情，无法估计事件影响。</Text> :
      Object.entries(data.groups).map(([name, group]) => <View key={name} style={s.entry}>
        <Text style={s.symbol}>{name}</Text><Text style={s.note}>截至 {day(data.last_session)} · 平均 CAR / 简单超额</Text>
        {[1,5,20].map(n => {
          const w = group.windows[n];
          return <Metric key={n} name={n+' 日 · '+w.n+' 例'}
            value={w.status==='available' ? pct(w.mean_car)+' / '+pct(w.mean_market_adjusted) : '样本不足'}/>;
        })}
      </View>)}
    <Text style={s.note}>从下一次常规开盘开始。累计异常收益（CAR）只描述历史关联，不能证明因果。</Text>
  </>;
}

function Review({data,s}) {
  if (!data) return <Text style={s.note}>需在离线导出时指定 --journal。在线连接不会传送日记汇总。</Text>;
  return <>
    <Text style={s.body}>备份记录 {data.total} 条 · 已手动复盘 {data.reviewed} 条</Text>
    {['支持','反驳','证据不足'].map(k => <Metric key={k} name={k} value={String(data.outcomes[k])}/>)}
    <Text style={s.section}>20 日复盘待办</Text>
    <Text style={s.body}>{data.due20.length ? '原备份序号 '+data.due20.join('、') : '暂无到期记录'}</Text>
    {['US','HK'].filter(m => data.markets[m]).map(m => <View key={m}>
      <Text style={s.section}>{marketName(m)} · 超额变化中位数</Text>
      {[1,5,20].map(n => <Metric key={n} name={n+' 日'} value={pct(data.markets[m].windows?.[n]?.median_excess)}/>)}
    </View>)}
    <Text style={s.note}>只对应导出时的备份，不会修改手机日记。行情变化不代表个人盈亏。</Text>
  </>;
}

export default function StudyScreen({study, now, s, Action, children, initialPage = 0, initialSymbol = ''}) {
  const styles = useStudyStyles();
  const [page, setPage] = useState(initialPage);
  const [selected, setSelected] = useState(initialSymbol);
  const ready = usable(study, now);
  const symbols = ready ? Object.keys(study.stocks) : [];
  const symbol = selected || symbols[0];
  const stock = ready && study.stocks[symbol];
  const coverage = ready && study.daily &&
    [null, study.radar, stock?.analog, study.risk, stock?.events, study.journal][page]?.daily;
  return <>
    <View style={styles.tabs}>{sections.map((label,i) =>
      <Pressable key={label} accessibilityRole="button" accessibilityState={{selected:i===page}}
        style={[styles.tab,i===page && styles.chosen]} onPress={() => setPage(i)}>
        <Text style={i===page ? s.linkText : s.note}>{label}</Text>
      </Pressable>)}</View>
    {page===0 ? children : !ready ?
      <Text style={s.warning}>{!study ? '快照未包含研究数据。请在采集机启用 --study。' :
        study.status==='invalid' ? '研究数据格式异常，其他栏目仍可查看。' : '研究快照已过期，请重新生成。'}</Text> :
      <View style={styles.content}>
        <Text style={s.note}>计算于 {new Date(study.at).toLocaleString('zh-CN')} · 请核对行情截止日</Text>
        {study.daily && <Text style={s.note}>日线 · {study.daily.kind} / {study.daily.source} ·
          {study.daily.adjust === 'ratio' ? ' 等比复权' : ' 前复权（可能影响收益率）'}
          {study.daily.source === 'demo' ? ' · 虚构数据' : ''}</Text>}
        {coverage?.requested != null && <Text style={s.note}>
          有日线的标的 {coverage.available} / {coverage.requested} · 相对同市场日期并集缺 {coverage.missing_vs_market_union} 行
        </Text>}
        {(page===2 || page===4) && <ScrollView horizontal contentContainerStyle={{gap:8}}>
          {symbols.map(k => <Action key={k} title={k} selected={symbol===k} onPress={() => setSelected(k)}/>)}
        </ScrollView>}
        {page===1 && <Radar data={study.radar} s={s}/>}
        {page===2 && symbols.includes(symbol) && <Analog key={symbol} data={study.stocks[symbol].analog} s={s} Action={Action}/>}
        {page===3 && <Text style={s.note}>报告对应采集机组合，不包含本机持仓修改。</Text>}
        {page===3 && <Risk data={study.risk} s={s}/>}
        {(page===2 || page===4) && !symbols.includes(symbol) && <Text style={s.warning}>{symbol} 已不在当前研究快照中。</Text>}
        {page===4 && symbols.includes(symbol) && <Events data={study.stocks[symbol].events} s={s}/>}
        {page===5 && <Review data={study.journal} s={s}/>}
      </View>}
  </>;
}

const makeStyles = colors => StyleSheet.create({
  tabs:{flexDirection:'row',flexWrap:'wrap',borderBottomWidth:1,borderColor:colors.divider,marginBottom:16},
  tab:{alignItems:'center',justifyContent:'center',minWidth:44,flexGrow:1,minHeight:46,borderBottomWidth:3,borderColor:'transparent'},
  chosen:{borderColor:colors.green},
  content:{gap:10},
  metric:{flexDirection:'row',flexWrap:'wrap',gap:6,justifyContent:'space-between',alignItems:'center',paddingVertical:4},
  label:{color:colors.muted,fontSize:14},
  value:{color:colors.ink,fontSize:15,fontVariant:['tabular-nums'],fontWeight:'700'},
  plot:{backgroundColor:colors.plot,padding:12,borderRadius:14},
  period:{minWidth:42,minHeight:44,alignItems:'center',justifyContent:'center',flexGrow:1,borderRadius:10,backgroundColor:colors.control},
  active:{backgroundColor:'#007563'},
  on:{color:'white',fontWeight:'700'},
});

const lightStyles = makeStyles(light);
const darkStyles = makeStyles(dark);
function useStudyStyles() {
  return useColorScheme() === 'dark' ? darkStyles : lightStyles;
}
