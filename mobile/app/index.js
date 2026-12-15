import { registerRootComponent } from 'expo';
import { fetch } from 'expo/fetch';
import React, { useEffect, useRef, useState } from 'react';
import { AppState, Image, Platform, Pressable, ScrollView, StatusBar, StyleSheet, Text, TextInput, View } from 'react-native';
import { SafeAreaProvider, SafeAreaView } from 'react-native-safe-area-context';
import { breadth, connection, fresh, sample } from './desk';
import { diagnosis, landingTab, requestSummary } from './bridge';
import { answer, examples } from './assistant';
import Journal from './JournalScreen';
import PlanScreen from './PlanScreen';
import StudyScreen from './StudyScreen';

const ink = '#102e32', green = '#007563', paper = '#f6f6ef', red = '#ac4330';
const demoOnly = Platform.OS === 'web' || process.env.EXPO_PUBLIC_PRISM_PREVIEW === '1';
const tabs = ['研究', '盯盘', '状态', '问答', '日记'];
const connectionTab = 5;
const plansTab = 6;
const stamp = v => new Date(v).toLocaleString('zh-CN', { hour12: false });
const pct = v => Number.isFinite(v) ? (v > 0 ? '+' : '') + v.toFixed(2) + '%' : '暂无';

function Action({ title, onPress, selected, disabled }) {
  return <Pressable accessibilityRole="button" accessibilityState={{selected, disabled}}
    onPress={onPress} disabled={disabled} style={({pressed}) =>
      [s.action, selected && s.selected, (pressed || disabled) && {opacity: 0.55}]}>
    <Text style={[s.label, selected && {color: 'white'}]}>{title}</Text>
  </Pressable>;
}

function Research({ daily, now, write }) {
  const [market, setMarket] = useState('全部');
  const counts = breadth(daily, now, market);
  if (!fresh(daily, now)) return <Text style={s.note}>日报缺失或过期，请检查采集状态。</Text>;
  return <>
    <View style={s.row}>{['全部', 'US', 'HK'].map((key, i) =>
      <Action key={key} title={['全部', '美股', '港股'][i]} selected={market === key}
        onPress={() => setMarket(key)}/>)}</View>
    {counts && <View style={s.hero}>
      <Text style={s.caption}>入榜标的  /  近 20 个交易日</Text>
      <View style={s.distribution}>
        {counts.map((n,i) => n > 0 && <View key={i} style={{
          flex: n, backgroundColor: ['#73e5b1', '#c5d4d1', '#f5ba67'][i],
        }}/>)}
      </View>
      <View style={s.row}>
        {counts.map((n,i) => <Text key={i} style={[s.count,
          {color: ['#73e5b1', '#c5d4d1', '#f5ba67'][i]}]}>
          {['上涨', '持平', '下跌'][i]} {n}
        </Text>)}
      </View>
    </View>}
    {daily.halted && <Text style={s.warning}>模拟盘已熔断，暂停候选。</Text>}
    {['US','HK'].filter(k => market === '全部' || market === k).map(k => {
      const group = daily.markets?.[k];
      return <View key={k}>
        <Text style={s.section}>{k === 'US' ? '美股' : '港股'}   {group?.session || ''}</Text>
        {group?.status !== 'ok' ? <Text style={s.note}>暂停排名</Text> :
          group.rows.map(r => <View style={s.entry} key={r.symbol}>
            <View style={s.row}>
              <Text style={s.symbol}>{r.symbol}</Text>
              <Text style={s.value}>{r.score.toFixed(1)} 分</Text>
            </View>
            <View style={s.track}><View style={{backgroundColor: green, height: 4,
              width: Math.min(100, Math.max(0, r.score)) + '%'}}/></View>
            <Text style={s.note}>20 日涨跌  <Text style={{fontWeight: '700', color: r.change_20_pct < 0 ? red : ink}}>
              {pct(r.change_20_pct)}</Text>　{r.strengths.join(' · ')}</Text>
            {!!r.risks.length && <Text style={s.warning}>留意  {r.risks.join(' · ')}</Text>}
            {!!r.event && <Text style={s.body}>{String(r.event)}</Text>}
            <Pressable accessibilityRole="button" accessibilityLabel={'记录判断 ' + r.symbol}
              style={s.link} onPress={() => write(r.symbol)}>
              <Text style={s.linkText}>记录判断  ＋</Text>
            </Pressable>
          </View>)}
      </View>;
    })}
  </>;
}

function Watch({ watch, now }) {
  if (!fresh(watch, now)) return <Text style={s.note}>暂无有效盯盘快照。</Text>;
  return <>
    {(watch.stocks || []).map((r,i) => {
      const valid = Number.isFinite(r.price) && Date.parse(r.expires_at) > now;
      return <View key={i} style={s.entry}>
        <View style={s.row}>
          <Text style={s.symbol}>{String(r.symbol)}</Text>
          <Text style={s.value}>{valid ? r.price : '暂无报价'}</Text>
        </View>
        {valid && <Text style={s.note}>{stamp(r.quote_at)}　{pct(r.change_pct)}</Text>}
      </View>;
    })}
    <Text style={s.section}>关联资讯</Text>
    {(watch.news || []).map((item, i) => <View key={i} style={s.entry}>
      <Text style={s.note}>{[item.symbol, item.source, item.published_at].filter(Boolean).join('  ·  ')}</Text>
      <Text style={s.body}>{String(item.title)}</Text>
    </View>)}
    {!watch.news?.length && <Text style={s.note}>暂无资讯</Text>}
  </>;
}

function Health({ data, now }) {
  return ['daily', 'watch', 'research'].map((key,i) => {
    const part = data[key], ok = fresh(part, now);
    return <View style={s.entry} key={key}>
      <View style={s.row}>
        <Text style={s.symbol}>{['每日研究','盯盘扫描','研究同步'][i]}</Text>
        <Text style={ok ? s.value : s.warning}>{ok ? (part.status === 'ok' ? '正常' : '部分可用') : '不可用'}</Text>
      </View>
      {!!part.at && <Text style={s.note}>更新于 {stamp(part.at)}</Text>}
      {!!part.expires_at && <Text style={s.note}>有效至 {stamp(part.expires_at)}</Text>}
      {(!ok || part.status === 'partial') && <Text style={s.warning}>{diagnosis(part, now)}</Text>}
      {ok && key === 'research' && <Text style={s.body}>20 日行情可用 {String(part.usable)} / {String(part.total)} · 结算受阻 {String(part.blocked)} 期</Text>}
    </View>;
  });
}

function Assistant({ data, now }) {
  const [input, setInput] = useState('');
  const [question, setQuestion] = useState('');
  function ask(value) {
    setInput(value);
    setQuestion(value.trim());
  }
  return <>
    <Text style={s.note}>本地规则查询，仅使用当前快照。可输入完整股票代码查询风险或资讯。</Text>
    <TextInput accessibilityLabel="研究问题" style={[s.input, {marginTop: 12}]}
      value={input} maxLength={150} autoCorrect={false} returnKeyType="search"
      placeholder="例如，港股有哪些风险？" placeholderTextColor="#597572"
      onChangeText={setInput} onSubmitEditing={() => ask(input)}/>
    <Action title="查询快照" selected disabled={!input.trim()} onPress={() => ask(input)}/>
    {!!question && <View style={s.entry}>
      <Text style={s.label}>{question}</Text>
      <Text accessibilityLiveRegion="polite" selectable style={s.body}>{answer(question, data, now)}</Text>
      <Action title="清空" onPress={() => ask('')}/>
    </View>}
    <Text style={s.section}>常用问题</Text>
    <View style={s.row}>{examples.map(q => <Action key={q} title={q} onPress={() => ask(q)}/>)}</View>
  </>;
}

function Desk() {
  const [tab, setTab] = useState(0);
  const [data, setData] = useState(sample);
  const [now, setNow] = useState(Date.now);
  const [address, setAddress] = useState('');
  const [key, setKey] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [seed, setSeed] = useState('');
  const demoJournal = useRef(null);
  const fileJournal = useRef(null);
  const session = useRef(null), pending = useRef(null), scroll = useRef(null);
  const offline = session.current?.offline === true;
  const live = !!session.current && !offline;

  function open(i, symbol = '') {
    setSeed(symbol);
    setTab(i);
    setKey('');
    scroll.current?.scrollTo({y: 0, animated: false});
  }
  function reset(message = '') {
    pending.current?.abort();
    pending.current = session.current = null;
    fileJournal.current = null;
    setBusy(false);
    setData(sample());
    setError(message);
    open(message ? connectionTab : 0);
  }
  async function importFile() {
    if (demoOnly || pending.current || session.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setError('');
    setKey('');
    setBusy(true);
    try {
      const result = await require('./pickSnapshot').pickSnapshot();
      if (!result || pending.current !== controller) return;
      session.current = {offline: true};
      setNow(Date.now());
      setData(result);
      open(landingTab(result, Date.now()));
    } catch (err) {
      if (pending.current === controller) {
        setError(err.message === 'clock' ? '文件来自未来，请核对两台设备的时间。' :
          '无法读取快照。请选择采集机导出的 .prism.json 文件，最大 2 MiB。');
      }
    } finally {
      if (pending.current === controller) {
        pending.current = null;
        setBusy(false);
      }
    }
  }
  async function refresh() {
    if (demoOnly || offline || pending.current) return;
    let auth;
    try { auth = session.current || connection(address, key); }
    catch { setError('请填写 HTTPS 根地址和 32 至 128 位有效令牌。'); return; }
    const controller = new AbortController();
    pending.current = controller;
    const timeout = setTimeout(() => controller.abort(), 10000);
    setBusy(true);
    setKey('');
    setError('');
    try {
      const result = await requestSummary(fetch, auth, controller.signal);
      if (pending.current !== controller) return;
      if (!session.current) open(landingTab(result, Date.now()));
      session.current = auth;
      setNow(Date.now());
      setData(result);
    } catch (err) {
      const messages = {auth: '令牌无效或访问被拒绝。', http: '服务未返回快照，请检查代理路径。',
        snapshot: '服务返回的快照格式异常。', clock: '请核对两台设备的时间。', size: '快照超过 2 MiB。'};
      if (pending.current === controller) reset((messages[err.message] || '请检查网络、证书和服务地址。') + '已回到演示。');
    } finally {
      clearTimeout(timeout);
      if (pending.current === controller) {
        pending.current = null;
        setBusy(false);
      }
    }
  }
  useEffect(() => {
    const tick = () => setNow(Date.now());
    const timer = setInterval(tick, 5000);
    const listener = AppState.addEventListener('change', tick);
    return () => { clearInterval(timer); listener.remove(); pending.current?.abort(); };
  }, []);

  return <SafeAreaView style={{flex: 1, backgroundColor: paper}}>
    <StatusBar barStyle="dark-content"/>
    <ScrollView ref={scroll} contentContainerStyle={s.page} keyboardShouldPersistTaps="handled"
      automaticallyAdjustKeyboardInsets>
      <View style={s.row}>
        <View style={s.wordmark}>
          <Image source={require('./icon.png')} style={s.logo}/>
          <Text style={s.brand}>Prism Trader</Text>
        </View>
        {demoOnly ? <Text style={s.label}>○ 虚构演示</Text> :
          <Pressable accessibilityRole="button" style={s.link} onPress={() => open(connectionTab)}>
            <Text style={s.linkText}>{offline ? '离线文件 ›' : live ? '私人服务 ›' : '演示 · 连接 ›'}</Text>
          </Pressable>}
      </View>
      <Text style={s.title}>{['市场手记', '自选动态', '采集状态', '投研问答', '决策日记', '数据来源', '版本与权益'][tab]}</Text>
      {tab < 4 && <View style={s.meta}>
        <Text style={s.note}>快照生成于  {stamp(data.generated)}</Text>
        {live && <Action title={busy ? '刷新中' : '刷新'} disabled={busy} onPress={refresh}/>}
        {!live && !offline && now >= Date.parse(data.daily.expires_at) &&
          <Action title="重置演示" onPress={() => reset()}/>}
      </View>}
      {tab === 0 && <StudyScreen s={s} Action={Action} now={now} study={data.study}
        key={offline ? 'file' : live ? 'live' : 'demo'} initialRadar={!fresh(data.daily, now) && !!data.study}>
        <Research daily={data.daily} now={now} write={symbol => open(4, symbol)}/>
      </StudyScreen>}
      {tab === 1 && <Watch watch={data.watch} now={now}/>}
      {tab === 2 && <>
        <Action title="免费版 · 查看套餐权益" onPress={() => open(plansTab)}/>
        <Health data={data} now={now}/>
      </>}
      {tab === plansTab && <PlanScreen Action={Action} s={s} back={() => open(2)}/>}
      {tab === 3 && <Assistant data={data} now={now}/>}
      {tab === 4 && <Journal key={offline ? 'file' : session.current?.endpoint || 'demo'} endpoint={session.current?.endpoint}
        offline={offline} demo={offline ? fileJournal : demoJournal} seed={seed} Action={Action} s={s} stamp={stamp} scroll={scroll}/>}
      {!demoOnly && offline && tab === connectionTab && <>
        <Text style={s.note}>离线快照 · {stamp(data.generated)}。仅供本次查看，退出后清空离线日记。原文件仍由你保管。</Text>
        <Action title="退出离线文件" selected onPress={() => reset()}/>
      </>}
      {!demoOnly && !offline && tab === connectionTab && <>
        {!live && <>
          <Text style={s.section}>离线文件</Text>
          <Text style={s.note}>只导入自己采集机生成的 .prism.json。不会联网刷新，文件来源未经认证。</Text>
          <Action title="选择快照文件" disabled={busy} onPress={importFile}/>
          <Text style={s.section}>在线服务</Text>
        </>}
        <Text style={s.note}>仅连接你信任的 Prism 服务。令牌只保留在本次会话中，断开后回到虚构演示。</Text>
        <Text style={s.section}>服务地址</Text>
        <TextInput style={s.input} accessibilityLabel="服务地址" value={address} editable={!live && !busy}
          onChangeText={setAddress} autoCapitalize="none" autoCorrect={false} keyboardType="url"
          placeholder="https://prism.example.com" placeholderTextColor="#597572"/>
        {!live && <>
          <Text style={s.section}>访问令牌</Text>
          <TextInput style={s.input} accessibilityLabel="访问令牌" value={key} onChangeText={setKey}
            secureTextEntry autoCorrect={false} autoCapitalize="none" autoComplete="off" editable={!busy}/>
        </>}
        {!!error && <Text accessibilityRole="alert" style={s.warning}>{error}</Text>}
        <Action title={busy ? '取消连接' : live ? '断开连接' : '读取快照'} selected
          onPress={busy || live ? () => reset() : refresh}/>
      </>}
      {tab !== 4 && tab !== plansTab && <Text style={s.footer}>{offline ? '离线文件 · 不自动刷新' : live ? '手动刷新 · 过期数据自动隐藏' : '全部为虚构数据 · 不连接账户'}　仅供研究</Text>}
    </ScrollView>
    <View style={s.nav}>{tabs.map((name,i) => <Action key={name} title={name}
      selected={tab === i || (tab === plansTab && i === 2)} onPress={() => open(i)}/>)}</View>
  </SafeAreaView>;
}

const s = StyleSheet.create({
  page: {padding: 21, width: '100%', maxWidth: 700, alignSelf: 'center'},
  row: {flexDirection: 'row', justifyContent: 'space-between', flexWrap: 'wrap', alignItems: 'center', gap: 8},
  wordmark: {flexDirection: 'row', gap: 9, alignItems: 'center'},
  logo: {width: 34, height: 34, borderRadius: 9},
  brand: {color: ink, fontSize: 19, fontWeight: '800', letterSpacing: -0.5},
  title: {color: ink, fontSize: 32, fontWeight: '800', marginTop: 23},
  meta: {flexDirection: 'row', alignItems: 'center', flexWrap: 'wrap', gap: 10, marginVertical: 12},
  hero: {backgroundColor: ink, padding: 18, borderRadius: 16, marginTop: 16},
  distribution: {flexDirection: 'row', gap: 3, height: 9, marginVertical: 15, borderRadius: 4, overflow: 'hidden'},
  count: {fontSize: 16, fontWeight: '700', fontVariant: ['tabular-nums']},
  caption: {color: '#abe7ce', fontSize: 13, letterSpacing: 1},
  nav: {flexDirection: 'row', flexWrap: 'wrap', gap: 4, padding: 8, borderTopWidth: 1,
    width: '100%', maxWidth: 700, alignSelf: 'center', borderColor: '#d2dcd5'},
  action: {flexGrow: 1, minHeight: 46, justifyContent: 'center', alignItems: 'center',
    paddingHorizontal: 12, backgroundColor: '#d9eee2', borderRadius: 12},
  selected: {backgroundColor: green},
  label: {color: ink, fontSize: 15, fontWeight: '700'},
  link: {minHeight: 44, justifyContent: 'center', alignSelf: 'flex-start'},
  linkText: {color: green, fontSize: 15, fontWeight: '700'},
  section: {fontSize: 16, fontWeight: '700', color: green, marginTop: 25, marginBottom: 6},
  entry: {borderBottomWidth: 1, borderColor: '#d2dcd5', paddingVertical: 16, gap: 6},
  symbol: {color: ink, fontSize: 20, fontWeight: '800', flexShrink: 1},
  value: {color: green, fontSize: 18, fontWeight: '700', fontVariant: ['tabular-nums']},
  track: {backgroundColor: '#d6e1dc', marginVertical: 6},
  note: {fontSize: 14, lineHeight: 22, color: '#466562'},
  warning: {fontSize: 14, lineHeight: 22, color: red, marginVertical: 4},
  body: {fontSize: 16, lineHeight: 24, color: ink},
  input: {borderColor: '#86a49c', borderWidth: 1, borderRadius: 10, color: ink,
    fontSize: 16, padding: 14, marginBottom: 14},
  footer: {color: '#466562', fontSize: 13, marginVertical: 25},
});

registerRootComponent(() => <SafeAreaProvider><Desk/></SafeAreaProvider>);
