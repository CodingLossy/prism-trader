import { registerRootComponent } from 'expo';
import { fetch } from 'expo/fetch';
import React, { useEffect, useRef, useState } from 'react';
import { AppState, Image, Keyboard, useColorScheme, Platform, Pressable, ScrollView, StatusBar, StyleSheet, Text, TextInput, View } from 'react-native';
import { SafeAreaProvider, SafeAreaView } from 'react-native-safe-area-context';
import Svg, {Path} from 'react-native-svg';
import {activeRoute, destinations} from './navigation';
import { breadth, connection, fresh, demoDesk } from './desk';
import { connectionHint, diagnosis, landingTab, pair, requestSummary, revoke, storageScope, syncDue, retrySync } from './bridge';
import { answer, examples } from './assistant';
import { Backup, Discover, Home, Portfolio, Strategy, useBook } from './PortfolioScreen';
import { canonical } from './portfolio';
import Journal from './JournalScreen';
import AccountScreen from './AccountScreen';
import {advanceSession, eventKey, mark, syncHistory} from './todaySession';
import {replayCard} from './replay';
import {todayBrief} from './today';
import SnapshotReview from './SnapshotReview';
import CloudScreen from './CloudScreen';
import {sessionStore} from './sessionStore';
import {cloudClient, cloudProfile as getCloudProfile} from './cloud';
import PlanScreen from './PlanScreen';
import StudyScreen from './StudyScreen';

import {light, dark, fieldProps} from './theme';

function useStyles() {
  return useColorScheme() === 'dark' ? darkStyles : lightStyles;
}
const demoOnly = Platform.OS === 'web' || process.env.EXPO_PUBLIC_PRISM_PREVIEW === '1';
const cloudEnabled = !demoOnly && process.env.EXPO_PUBLIC_PRISM_CLOUD === '1';
const savedSession = cloudEnabled ? sessionStore(require('expo-secure-store')) : null;
function Navigation({s, route, open}) {
  const active = activeRoute(route);
  return <View style={s.nav}>{destinations.map(({route, label, path}) => {
    const selected = route === active;
    const color = selected ? s.colors.green : s.colors.muted;
    return <Pressable key={route} accessibilityRole="tab" accessibilityState={{selected}}
      style={[s.destination, selected && {backgroundColor:s.colors.control}]} onPress={() => open(route)}>
      <Svg width={22} height={22} viewBox="0 0 24 24">
        <Path d={path} stroke={color} strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" fill="none"/>
      </Svg>
      <Text style={{color,fontSize:13,fontWeight:selected?'800':'500'}}>{label}</Text>
    </Pressable>;
  })}</View>;
}
const titles = {...Object.fromEntries(destinations.map(d => [d.route,d.label])),
  settings:'我的设置', assistant:'AI 助手', history:'快照历史', connection:'数据来源', plans:'会员权益', health:'采集状态', journal:'投资日记',
  cloud:'云账户与加密同步', account:'账户与设备', backup:'自选与持仓备份', watch:'盯盘与公告'};
const stamp = v => new Date(v).toLocaleString('zh-CN', { hour12: false });
const pct = v => Number.isFinite(v) ? (v > 0 ? '+' : '') + v.toFixed(2) + '%' : '暂无';

function Action({ title, onPress, selected, disabled, compact }) {
  const s = useStyles();
  return <Pressable accessibilityRole="button" accessibilityState={{selected, disabled}}
    onPress={onPress} disabled={disabled} style={({pressed}) =>
      [s.action, compact && {paddingHorizontal:5}, selected && s.selected, (pressed || disabled) && {opacity: 0.55}]}>
    <Text style={[s.label, selected && {color: 'white'}]}>{title}</Text>
  </Pressable>;
}

function renderFeedback(rows, ctx, renderRow) {
  return <FeedbackRows rows={rows} ctx={ctx}>{renderRow}</FeedbackRows>;
}

function FeedbackRows({rows, ctx, children}) {
  const {s, feedback, previous, book} = ctx;
  const [, redraw] = useState(0);
  const prior = previous && todayBrief(previous.data, book, previous.received, false);
  const unchanged = prior && rows.length === prior.length &&
    rows.every((row,i) => eventKey(row) === eventKey(prior[i]));
  return <>
    {unchanged && <Text style={s.note}>与上一份快照相比，关注内容没有变化。</Text>}
    {rows.map(row => <View key={eventKey(row)}>
      {children(row)}
      <View style={s.row}>
        {['有用','没看懂','无关'].map(label =>
          <Action compact key={label} title={label} selected={feedback.get(eventKey(row)) === label}
            onPress={() => { mark(feedback,row,label); redraw(n => n+1); }}/>)}
      </View>
    </View>)}
    <Text style={s.note}>反馈仅本次会话可见，再点可取消，不上传。</Text>
  </>;
}

function Research({ daily, now, write }) {
  const s = useStyles();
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
            <View style={s.track}><View style={{backgroundColor: s.colors.green, height: 4,
              width: Math.min(100, Math.max(0, r.score)) + '%'}}/></View>
            <Text style={s.note}>20 日涨跌  <Text style={{fontWeight: '700', color: r.change_20_pct < 0 ? s.colors.red : s.colors.ink}}>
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
  const s = useStyles();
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

function SyncHistory({snapshots}) {
  const s = useStyles();
  return <View style={s.guide}>
    <Text style={s.label}>本次连接 · 最近成功同步</Text>
    {syncHistory(snapshots).map(({generated,received,receipt},i) => {
      return <View key={generated} style={{gap:3}}>
        <Text style={s.body}>{i ? '上一版' : '当前版'} · {stamp(received)}</Text>
        <Text style={s.note}>生成于 {stamp(generated)}</Text>
        {receipt && <Text style={s.note}>{receipt.kind} · 响应正文 {(receipt.bytes/1024).toFixed(1)} KiB
          {receipt.sections ? ' · 复用'+receipt.sections : ''}</Text>}
        {receipt?.kind === '回退全量' && <Text style={s.note}>增量校验未通过，已重新获取完整快照。</Text>}
      </View>;
    })}
    <Text style={s.note}>仅保留两个不同版本，断开后清空。同步不会延长报价有效期。</Text>
  </View>;
}

function Health({ data, now }) {
  const s = useStyles();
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
  const s = useStyles();
  const [input, setInput] = useState('');
  const [question, setQuestion] = useState('');
  function ask(value) {
    setInput(value);
    setQuestion(value.trim());
  }
  return <>
    <Text style={s.note}>本地规则查询，仅使用当前快照。可输入完整股票代码查询风险或资讯。公告解读按标题给出核查提示。</Text>
    <TextInput {...s.fieldProps} accessibilityLabel="研究问题" style={[s.input, {marginTop: 12}]}
      value={input} maxLength={150} autoCorrect={false} returnKeyType="search"
      placeholder="例如，港股有哪些风险？"
      onChangeText={setInput} onSubmitEditing={() => ask(input)}/>
    <Action title="查询快照" selected disabled={!input.trim()} onPress={() => ask(input)}/>
    {!!question && <View style={s.entry}>
      <Text style={s.label}>{question}</Text>
      <Text accessibilityLiveRegion="polite" selectable style={s.body}>{answer(question, data, now)}</Text>
      <Action title="清空" onPress={() => ask('')}/>
    </View>}
    <Text style={s.section}>常用问题</Text>
    <View style={s.row}>{['公告解读', ...examples].map(q => <Action key={q} title={q} onPress={() => ask(q)}/>)}</View>
  </>;
}

function FillNote({row, s}) {
  const [expanded, setExpanded] = useState(false);
  return <Pressable accessibilityRole="button" accessibilityState={{expanded}}
    onPress={() => setExpanded(!expanded)} style={s.entry}>
    <Text style={s.body}>{row.text}</Text>
    <Text style={s.linkText}>{expanded ? '收起依据' : '查看成交依据 ›'}</Text>
    {expanded && <Text style={s.note}>{row.explanation}</Text>}
  </Pressable>;
}

function HistoryCard({daily, now}) {
  const s = useStyles();
  const [expanded, setExpanded] = useState(false);
  const card = replayCard(daily, now);
  if (!card) return null;
  return <Pressable accessibilityRole="button" accessibilityState={{expanded}}
    style={s.entry} onPress={() => setExpanded(!expanded)}>
    <Text style={s.label}>{card.title}</Text>
    <Text style={s.body}>{card.change}</Text>
    <Text style={s.warning}>仅观察 · 未准入模拟，不能解除熔断</Text>
    {expanded && card.details.map(line => <Text key={line} style={s.note}>{line}</Text>)}
    <Text style={s.linkText}>{expanded ? '收起回测依据' : '查看条件与证据 ›'}</Text>
  </Pressable>;
}

function Today({ctx, offline, live}) {
  const {data, book, now, s, detail} = ctx;

  const rows = todayBrief(data, book, now, offline);
  if (!rows.length) return null;
  return <View style={s.guide}>
    <Text style={s.symbol}>{offline ? '离线回顾' : live ? '今日关注' : '今日关注 · 虚构演示'}</Text>
    {renderFeedback(rows, ctx, row => row.symbol ?
      <Pressable key={row.symbol} accessibilityRole="button" style={s.entry}
        onPress={() => detail(row.symbol)}>
        <Text style={s.body}>{row.text} ›</Text>
        <Text style={s.note}>报价时间 {stamp(row.at)} · 仅反映价格变化</Text>
      </Pressable> : row.explanation ? <FillNote key={row.text} row={row} s={s}/> :
        <Text key={row.text} style={s.note}>{row.text}</Text>)}
  </View>;
}

function Desk() {
  const s = useStyles();
  const [tab, setTab] = useState(0);
  const [data, setData] = useState(demoDesk);
  const [now, setNow] = useState(Date.now);
  const [address, setAddress] = useState('');
  const [key, setKey] = useState('');
  const [deviceName, setDeviceName] = useState(Platform.OS === 'ios' ? 'iPhone' : 'Android');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [autoSync, setAutoSync] = useState(false);
  const [guide, setGuide] = useState(true);
  const [source, setSource] = useState('online');
  const [keyboardOpen, setKeyboardOpen] = useState(false);
  useEffect(() => {
    if (Platform.OS !== 'android') return;
    // Let adjustResize handle the keyboard. Give the form the navigation bar's space.
    const show = Keyboard.addListener('keyboardDidShow', () => setKeyboardOpen(true));
    const hide = Keyboard.addListener('keyboardDidHide', () => setKeyboardOpen(false));
    return () => { show.remove(); hide.remove(); };
  }, []);
  const [cloud, updateCloud] = useState(null);
  const [restoring, setRestoring] = useState(cloudEnabled);
  const [sessionNote, setSessionNote] = useState('');
  function setCloud(user, remember) {
    updateCloud(user);
    if (!user || remember !== undefined) {
      setSessionNote('');
      savedSession?.save(remember ? user : null).catch(() =>
        setSessionNote('安全存储更新失败，请在其他可信设备上撤销旧会话。'));
    }
  }
  useEffect(() => {
    if (!savedSession) return;
    let active = true;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 10000);
    savedSession.restore(cloudClient(fetch,controller.signal))
      .then(user => { if (active) updateCloud(user); })
      .catch(() => {
        if (active) setSessionNote('未能核验上次登录。联网后重启重试，或重新登录。');
      }).finally(() => {
        clearTimeout(timeout);
        if (active) setRestoring(false);
      });
    return () => { active = false; clearTimeout(timeout); controller.abort(); };
  }, []);
  const [seed, setSeed] = useState('');
  const demoFeedback = useRef(new Map());
  const demoJournal = useRef(null);
  const [section, setSection] = useState(0);
  const session = useRef(null), pending = useRef(null), scroll = useRef(null);
  const offline = session.current?.offline === true;
  const live = !!session.current && !offline;
  const cloudTitle = cloud ? titles.cloud : '邮箱登录 / 注册';
  const cloudProfile = getCloudProfile(cloudEnabled, session.current);
  useEffect(() => {
    if (cloud && now >= cloud.expires) setCloud(null);
    else if (cloud?.until && now >= cloud.until) setCloud({...cloud, plan:'free', until:null});
  }, [cloud, now]);

  const scope = storageScope(session.current);
  const local = useBook(scope, session.current?.book);
  const ctx = {...local, s, Action, data, now, live, offline, demoOnly,
    feedback:session.current?.feedback || demoFeedback.current, previous:session.current?.snapshots?.[1],
    connect: () => open('connection'),
    strategy: id => open('strategy',id),
    detail: symbol => open(1, symbol), discover: () => open(1),
    position: symbol => open(2, symbol), write: symbol => open('journal', symbol),
    research: (page, symbol) => open('study', symbol, page)};

  function open(i, symbol = '', page = 0) {
    if (i === 'connection' && !session.current && !pending.current) {
      setSource(symbol === 'file' ? 'file' : 'online');
    }
    setSection(page);
    setSeed(symbol);
    setTab(i);
    setKey('');
    scroll.current?.scrollTo({y: 0, animated: false});
  }
  function reset(message = '') {
    pending.current?.abort();
    revoke(fetch, session.current);
    pending.current = session.current = null;
    setAutoSync(false);
    setBusy(false);
    demoFeedback.current.clear();
    setData(demoDesk());
    setError(message);
    open(message ? 'connection' : 0);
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
      session.current = {offline: true, feedback:new Map(), book: {current:null}, journal: {current:null}};
      setNow(Date.now());
      setData(result);
      open(0);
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
  async function refresh(mode) {
    if (demoOnly || offline || pending.current) return;
    if (!session.current) {
      const hint = connectionHint(address, key, deviceName);
      if (hint) { setError(hint); return; }
    }
    let auth;
    try { auth = session.current || connection(address, key); }
    catch { setError('请填写 HTTPS 根地址和有效的配对码或移动令牌。'); return; }
    const controller = new AbortController();
    pending.current = controller;
    const timeout = setTimeout(() => controller.abort(), 10000);
    setBusy(true);
    setKey('');
    setError('');
    try {
      if (auth.invite) {
        auth = await pair(fetch, auth, controller.signal, deviceName);
        if (pending.current !== controller) return;
      }
      const result = await requestSummary(fetch, auth, controller.signal, mode === 'full');
      if (pending.current !== controller) return;
      if (!session.current) open(landingTab(result, Date.now()));
      session.current = advanceSession(auth, result, Date.now());
      setNow(Date.now());
      setData(result);
    } catch (err) {
      const messages = {rollback:'收到更早的快照，已保留当前版本。', device: '请填写设备名称。', pair: '配对码无效、已使用或已过期，请检查服务配对设置。', auth: '令牌无效或会话已过期。',
        http: '服务未返回快照，请检查代理路径。',
        snapshot: '服务返回的快照格式异常。', clock: '请核对两台设备的时间。', size: '快照超过 2 MiB。'};
      if (pending.current !== controller) return;
      const reason = controller.signal.aborted ? '连接超时，请检查网络后重试。' :
        ({limited:'请求过于频繁，请稍后重试。', unavailable:'私人服务暂不可用，请检查采集机和隧道。',
          denied:'请求被拒绝，请检查私人服务的访问策略。',
          route:'未找到配对接口，请核对服务版本和转发路径。'})[err.message] ||
        messages[err.message] || '请检查网络、证书和服务地址。';
      if (live && err.message !== 'auth') {
        const kind = controller.signal.aborted ? 'timeout' : err instanceof TypeError ? 'network' : err.message;
        const retry = autoSync && retrySync(auth,kind,Date.now());
        if (retry) {
          session.current = retry;
          setError(reason + '前台将在 '+stamp(retry.retryAt)+' 重试，旧快照按原有效期显示。');
        } else {
          setAutoSync(false);
          setError(reason + '同步已暂停，旧快照按原有效期显示。请到数据来源重试。');
        }
      } else {
        reset(reason + (auth.paired && !auth.syncedAt ? '已完成配对但快照读取失败，请使用新配对码。' : '') + '已回到演示。');
      }
    } finally {
      if (auth.paired && !auth.syncedAt && session.current?.key !== auth.key) revoke(fetch, auth);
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
  useEffect(() => {
    if (!demoOnly && syncDue(session.current, autoSync, AppState.currentState === 'active', now)) refresh();
  }, [autoSync, now]);

  return <SafeAreaView style={{flex: 1, backgroundColor: s.colors.paper}}>
    <StatusBar barStyle={s.colors === dark ? 'light-content' : 'dark-content'}/>
    <ScrollView ref={scroll} contentContainerStyle={s.page} keyboardShouldPersistTaps="handled"
      automaticallyAdjustKeyboardInsets={Platform.OS === 'ios'}>
      <View style={s.row}>
        <View style={s.wordmark}>
          <Image source={require('./icon.png')} style={s.logo}/>
          <Text style={s.brand}>Prism Trader</Text>
        </View>
        <View style={s.wordmark}>
          {demoOnly ? <Text style={s.label}>○ 虚构演示</Text> :
            <Pressable accessibilityRole="button" style={s.link} onPress={() => open('connection')}>
              <Text style={s.linkText}>{offline ? '离线文件 ›' : live ? '私人服务 ›' : '演示 · 连接 ›'}</Text>
            </Pressable>}
          <Pressable accessibilityRole="button" accessibilityLabel="我的设置" style={s.avatar}
            onPress={() => open('settings')}>
            <Svg width={24} height={24} viewBox="0 0 24 24">
              <Path d="M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0 M4 21a8 7 0 0 1 16 0"
                stroke={s.colors.green} strokeWidth={1.8} strokeLinecap="round" fill="none"/>
            </Svg>
          </Pressable>
        </View>
      </View>
      <Text style={s.title}>{tab === 'cloud' ? cloudTitle : titles[tab]}</Text>
      {live && !!error && tab !== 'connection' && <Text accessibilityRole="alert" style={s.warning}>{error}</Text>}
      {(activeRoute(tab) !== null || tab === 'health') && <View style={s.meta}>
        <Text style={s.note}>快照生成于  {stamp(data.generated)}</Text>
        {live && <Action title={busy ? '刷新中' : '刷新'} disabled={busy} onPress={refresh}/>}
        {!live && !offline && now >= Date.parse(data.watch.expires_at) &&
          <Action title="重置演示" onPress={() => reset()}/>}
      </View>}
      {[0,1,2,'backup'].includes(tab) && <>
        <Text style={s.note}>{local.persistent ? '自选与持仓默认保存在本机 · ' + (session.current?.accountId ? '按服务和账户隔离' : '旧连接按服务地址区分') :
          offline ? '临时自选与持仓 · 退出文件即清空' : '演示记录仅本次会话有效 · 请勿输入私人数据'}</Text>
        {!!local.error && <Text accessibilityRole="alert" style={s.warning}>{local.error}</Text>}
      </>}
      {tab === 0 && <>
        <Today ctx={ctx} live={live} offline={offline}/>
        <HistoryCard key={data.daily.at} daily={data.daily} now={now}/>
        {offline && <SnapshotReview ctx={ctx} stamp={stamp} open={open}/>}
        {!demoOnly && !live && !offline && guide && <View style={s.guide}>
          <Text style={s.symbol}>从哪里开始？</Text>
          <Text style={s.note}>当前是虚构演示。你可以先体验，也可以选择自己的研究数据。</Text>
          {cloudEnabled && <Action title={cloudTitle} selected onPress={() => open('cloud')}/>}
          <View style={s.row}>
            <Action title="连接私人服务" selected={!cloudEnabled} onPress={() => open('connection')}/>
            <Action title="导入离线快照" onPress={() => open('connection','file')}/>
          </View>
          <Pressable accessibilityRole="button" style={s.link} onPress={() => setGuide(false)}>
            <Text style={s.linkText}>继续体验演示</Text>
          </Pressable>
        </View>}
        <Home ctx={ctx}/>
        <View style={s.row}>
          <Action title="每日简报" onPress={() => ctx.research(0)}/>
          <Action title="盯盘与公告" onPress={() => open('watch')}/>
          <Action title="快照风险" onPress={() => ctx.research(3)}/>
        </View>
        <Research daily={data.daily} now={now} write={ctx.write}/>
      </>}
      {tab === 1 && <Discover ctx={ctx} selected={seed}/>}
      {tab === 2 && <Portfolio key={seed} ctx={ctx} selected={seed}/>}
      {tab === 'strategy' && <>
        <Strategy key={seed} ctx={ctx} selected={seed}/>
        <HistoryCard key={data.daily.at} daily={data.daily} now={now}/>
        <Action title="查看每日研究" onPress={() => ctx.research(0)}/>
      </>}
      {tab === 'assistant' && <Assistant data={data} now={now}/>}
      {tab === 'settings' && <View style={{gap:10,marginTop:16}}>
        {!demoOnly && <View style={s.guide}>
          <Text style={s.label}>{offline ? '离线快照' : live ? '已连接私人服务' : '虚构演示'}</Text>
          <Text style={s.note}>{offline ? '退出文件后清空本次临时记录。' : live ?
            '上次同步 · '+stamp(session.current.syncedAt) : '连接私人服务后可保留本机记录。'}</Text>
          {cloudEnabled && <>
            <Text style={s.note}>{cloud ? '云账户已登录 · 切换数据来源不会退出云账户。' : '首次验证邮箱即注册，无需连接私人服务。'}</Text>
            <Action title={cloudTitle} selected onPress={() => open('cloud')}/>
          </>}
          <Action title={titles.connection} onPress={() => open('connection')}/>
        </View>}
        <Action title="投资日记" onPress={() => open('journal')}/>
        <Action title="智能复盘" onPress={() => ctx.research(5)}/>
        {['backup','plans','health',...(demoOnly ? [] : ['account'])].map(route =>
          <Action key={route} title={titles[route]} onPress={() => open(route)}/>)}
      </View>}
      {tab === 'study' && <>
        {!!seed && <Action title={'返回 '+seed} onPress={() => ctx.detail(canonical(seed))}/>}
        <View style={s.row}>
          <Action title="AI 助手" onPress={() => open('assistant')}/>
          <Action title="投资日记" onPress={() => open('journal')}/>
        </View>
        <StudyScreen key={section+'-'+seed} s={s} Action={Action} now={now} study={data.study}
          initialPage={section} initialSymbol={seed}>
          <Research daily={data.daily} now={now} write={ctx.write}/>
        </StudyScreen>
      </>}
      {tab === 'watch' && <Watch watch={data.watch} now={now}/>}
      {offline && tab === 'history' && <SnapshotReview ctx={ctx} stamp={stamp} open={open} history/>}
      {tab === 'health' && <Health data={data} now={now}/>}
      {tab === 'backup' && <Backup ctx={ctx}/>}
      {tab === 'plans' && <PlanScreen Action={Action} s={s} back={() => open('settings')} current={cloud?.plan}/>}
      {!!sessionNote && (tab === 'settings' || tab === 'cloud') && <Text style={s.warning}>{sessionNote}</Text>}
      {restoring && tab === 'cloud' && <Text style={s.note}>正在核验上次登录…</Text>}
      {cloudEnabled && !restoring && tab === 'cloud' && <CloudScreen key={(cloud?.device || 'login') + ':' + (cloudProfile || 'none')}
        auth={cloud} setAuth={setCloud} profile={cloudProfile} ctx={ctx} stamp={stamp}/>}
      {!demoOnly && tab === 'account' && <AccountScreen key={session.current?.deviceId || 'unpaired'}
        auth={session.current} Action={Action} s={s} stamp={stamp}
        connect={() => open('connection')} disconnect={reset}/>}
      {tab === 'journal' && <Journal key={scope || (offline ? 'offline' : 'demo')} endpoint={scope}
        offline={offline} demo={offline ? session.current.journal : demoJournal} seed={seed} Action={Action} s={s} stamp={stamp} scroll={scroll}/>}
      {!demoOnly && offline && tab === 'connection' && <>
        <Text style={s.note}>离线快照 · {stamp(data.generated)}。仅供本次查看，退出后清空离线日记、自选与持仓。原文件仍由你保管。</Text>
        <Action title="退出离线文件" selected onPress={() => reset()}/>
      </>}
      {!demoOnly && !offline && tab === 'connection' && <>
        {!live && <>
          <View style={s.meta}>
            {['online','file'].map((mode,i) => <Action key={mode} title={i ? '离线文件' : '在线服务'}
              disabled={busy} selected={source===mode} onPress={() => {
                if (source !== mode) { setSource(mode); setKey(''); setError(''); }
              }}/>)}
          </View>
        </>}
        {!live && source === 'file' ? <>
          <Text style={s.note}>只导入自己采集机生成的 .prism.json。不会联网刷新，文件来源未经认证。</Text>
          <Action title="选择快照文件" disabled={busy} onPress={importFile}/>
          {!!error && <Text accessibilityRole="alert" style={s.warning}>{error}</Text>}
        </> : <>
        <Text style={s.note}>仅连接你信任的 Prism 服务。令牌只保留在本次会话中，断开后回到虚构演示。</Text>
        <Text style={s.section}>服务地址</Text>
        <TextInput {...s.fieldProps} style={s.input} accessibilityLabel="服务地址" value={address} editable={!live && !busy}
          onChangeText={setAddress} autoCapitalize="none" autoCorrect={false} keyboardType="url"
          placeholder="https://prism.example.com"/>
        {!live && <>
          <Text style={s.section}>一次性配对码或访问令牌</Text>
          <Text style={s.note}>账户配对码用 --invite-account 生成；旧配对码用 --serve --pair 生成。请勿输入行情 API Key 或券商密钥。</Text>
          <TextInput {...s.fieldProps} style={s.input} accessibilityLabel="访问令牌" value={key} onChangeText={setKey}
            secureTextEntry autoCorrect={false} autoCapitalize="none" autoComplete="off" editable={!busy}/>
          {key.trim().startsWith('pt2_') && <>
            <Text style={s.section}>设备名称</Text>
            <TextInput {...s.fieldProps} style={s.input} accessibilityLabel="设备名称" value={deviceName}
              onChangeText={setDeviceName} maxLength={48} editable={!busy}/>
          </>}
        </>}
        {live && <View style={{gap:10}}>
          <Text style={s.note}>{session.current.accountId ? '账户配对 · 最长 12 小时' : session.current.paired ? '临时配对 · 最长 12 小时' : '移动令牌连接'} · 最近同步 {stamp(session.current.syncedAt)}</Text>
          <Text style={s.note}>私人服务只读取研究快照，不接收自选、持仓或日记。前台自动同步每 5 分钟检查一次。</Text>
          <Action title={autoSync ? '关闭前台自动同步' : '开启前台自动同步'} onPress={() => {
            session.current = {...session.current, retryAt:null, retryDelay:0};
            setAutoSync(!autoSync);
            setError('');
          }}/>
          <View style={s.row}>
            <Action title="立即同步" disabled={busy} onPress={refresh}/>
            <Action title="重新获取全量" disabled={busy} onPress={() => refresh('full')}/>
          </View>
          <SyncHistory snapshots={session.current.snapshots}/>
        </View>}
        {!!error && <Text accessibilityRole="alert" style={s.warning}>{error}</Text>}
        <Action title={busy ? '取消连接' : live ? '断开连接' : '读取快照'} selected
          onPress={busy || live ? () => reset() : refresh}/>
        </>}
      </>}
      {tab !== 'journal' && tab !== 'plans' && <Text style={s.footer}>{offline ? '离线文件 · 不自动刷新' : live ? (autoSync ? '前台每 5 分钟同步' : '手动刷新') + ' · 过期数据自动隐藏' : '演示数据均为虚构'}　仅供研究</Text>}
    </ScrollView>
    {!keyboardOpen && <Navigation s={s} route={tab} open={open}/>}
  </SafeAreaView>;
}

function makeStyles(colors) {
  const {ink, green, red} = colors;
  const styles = StyleSheet.create({
    page: {padding: 21, width: '100%', maxWidth: 700, alignSelf: 'center'},
    guide: {padding:16, gap:10, borderRadius:16, marginTop:12, backgroundColor:colors.surface,
      borderWidth:1, borderColor:colors.divider},
    row: {flexDirection: 'row', justifyContent: 'space-between', flexWrap: 'wrap', alignItems: 'center', gap: 8},
    wordmark: {flexDirection: 'row', gap: 9, alignItems: 'center'},
    logo: {width: 34, height: 34, borderRadius: 9},
    brand: {color: ink, fontSize: 19, fontWeight: '800', letterSpacing: -0.5},
    title: {color: ink, fontSize: 32, fontWeight: '800', marginTop: 23},
    meta: {flexDirection: 'row', alignItems: 'center', flexWrap: 'wrap', gap: 10, marginVertical: 12},
    hero: {backgroundColor: '#102e32', padding: 18, borderRadius: 16, marginTop: 16},
    distribution: {flexDirection: 'row', gap: 3, height: 9, marginVertical: 15, borderRadius: 4, overflow: 'hidden'},
    count: {color: 'white', fontSize: 16, fontWeight: '700', fontVariant: ['tabular-nums']},
    caption: {color: '#abe7ce', fontSize: 13, letterSpacing: 1},
    avatar: {width:44,height:44,borderRadius:22,backgroundColor:colors.control,
      alignItems:'center',justifyContent:'center'},
    destination: {flex:1,minHeight:52,gap:3,alignItems:'center',justifyContent:'center',borderRadius:14},
    nav: {flexDirection: 'row', gap: 4, padding: 8, borderTopWidth: 1,
      width: '100%', maxWidth: 700, alignSelf: 'center', borderColor: colors.divider},
    action: {flexGrow: 1, minHeight: 46, justifyContent: 'center', alignItems: 'center',
      paddingHorizontal: 12, backgroundColor: colors.control, borderRadius: 12},
    selected: {backgroundColor: '#007563'},
    label: {color: ink, fontSize: 15, fontWeight: '700'},
    link: {minHeight: 44, justifyContent: 'center', alignSelf: 'flex-start'},
    linkText: {color: green, fontSize: 15, fontWeight: '700'},
    section: {fontSize: 16, fontWeight: '700', color: green, marginTop: 25, marginBottom: 6},
    entry: {borderBottomWidth: 1, borderColor: colors.divider, paddingVertical: 16, gap: 6},
    symbol: {color: ink, fontSize: 20, fontWeight: '800', flexShrink: 1},
    value: {color: green, fontSize: 18, fontWeight: '700', fontVariant: ['tabular-nums']},
    track: {backgroundColor: colors.track, marginVertical: 6},
    note: {fontSize: 14, lineHeight: 22, color: colors.muted},
    warning: {fontSize: 14, lineHeight: 22, color: red, marginVertical: 4},
    body: {fontSize: 16, lineHeight: 24, color: ink},
    input: {backgroundColor: colors.surface, borderColor: colors.border, borderWidth: 1, borderRadius: 10, color: ink,
      fontSize: 16, padding: 14, marginBottom: 14,
      ...Platform.select({android: {minHeight: 52, paddingVertical: 8,
        includeFontPadding: false, textAlignVertical: 'center'}})},
    footer: {color: colors.muted, fontSize: 13, marginVertical: 25},
  });
  return {...styles, colors, fieldProps: fieldProps(colors)};
}
const lightStyles = makeStyles(light);
const darkStyles = makeStyles(dark);

registerRootComponent(() => <SafeAreaProvider><Desk/></SafeAreaProvider>);
