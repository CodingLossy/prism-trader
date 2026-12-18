import React, { useState } from 'react';
import { Text, View } from 'react-native';
import { tiers, plans, price, additions } from './plans';

export default function PlanScreen({ Action, s, back, current = 'free' }) {
  const [tier, setTier] = useState(current);
  const [cycle, setCycle] = useState('yearly');
  const items = additions(tier);
  const plan = plans[tier];
  return <View style={{gap: 14, paddingTop: 16}}>
    <Text style={s.note}>当前使用{plans[current].zh}。切换选项仅用于比较，不会变更权限或产生费用。</Text>
    <View style={s.row}>
      {tiers.map(id => <Action key={id} title={plans[id].zh} selected={id === tier}
        onPress={() => setTier(id)}/>)}
    </View>
    <View style={[s.hero, {marginTop: 0, gap: 12}]} accessibilityLiveRegion="polite">
      <View style={s.row}>
        <Text style={s.caption}>{plan.en.toUpperCase()} · {tier === 'free' ? '当前版本' : '规划中，暂未开放订阅'}</Text>
        <Text style={[s.count, {color: '#b7f9d5', fontSize: 25}]}>{price(tier, cycle)}</Text>
      </View>
      {tier === 'free' ? <Text style={s.caption}>现有本地功能继续免费使用。</Text> : <>
        <View style={s.row}>
          <Action title="月付" selected={cycle === 'monthly'} onPress={() => setCycle('monthly')}/>
          <Action title="年付" selected={cycle === 'yearly'} onPress={() => setCycle('yearly')}/>
        </View>
        <Text style={s.caption}>人民币参考价 · {tier === 'custom' ? '独立开发另行报价' : '价格尚未确定'}</Text>
      </>}
    </View>
    <Text style={s.note}>{tier === 'free' ? '以下涵盖整个项目。回测在电脑端运行，预览包仅使用虚构数据。'
      : tier === 'pro' ? '包含免费版全部权益，另计划增加以下功能。'
      : '包含基础版全部权益，另计划增加以下服务。'}</Text>
    {items.map(item => <View key={item.id} style={[s.entry, s.row, {paddingVertical: 8}]}>
      <Text style={[s.body, {flex: 1}]}>{item.zh}</Text>
      <Text style={item.available ? s.linkText : s.note}>
        {item.available ? '已提供' : '规划中'}
      </Text>
    </View>)}
    <Action title="返回我的" onPress={back}/>
  </View>;
}
