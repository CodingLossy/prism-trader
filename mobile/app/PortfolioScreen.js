import React, {useEffect, useMemo, useRef, useState} from 'react';
import {Platform, Pressable, Share, Text, TextInput, View} from 'react-native';
import AsyncStorage from '@react-native-async-storage/async-storage';
import Svg, {Line, Polyline} from 'react-native-svg';
import {linkedAccounts} from './localPaper';
import LocalPaper from './LocalPaperPanel';
import {paperChart} from './portfolio';
import {allocation, bookStore, canonical, studySymbol, change, code, empty, parseBackup, quote, universe} from './portfolio';
import {fresh, closeBriefs} from './desk';
import {usable} from './study';

const money = n => n == null ? '待同步' : n.toLocaleString('zh-CN', {minimumFractionDigits:2, maximumFractionDigits:4});
const pct = n => n == null ? '待同步' : (n*100).toFixed(1)+'%';

export function useBook(scope, fileMemory) {
  const demo = useRef(null);
  const memory = fileMemory || demo;
  const store = useMemo(() => bookStore(scope ? AsyncStorage : {
    getItem: () => memory.current,
    setItem: (_, value) => { memory.current = value; },
  }, scope || 'sample'), [scope, memory]);
  const [state, setState] = useState({});
  const lock = useRef(false);
  const ref = useRef(null);
  useEffect(() => {
    ref.current = store;
    lock.current = false;
    store.load().then(book => {
      if (ref.current === store) setState({store, book});
    }).catch(() => {
      if (ref.current === store) setState({store, error:'读取本机记录失败，已暂停写入。请重新打开应用。'});
    });
    return () => { ref.current = null; };
  }, [store]);
  async function update(op) {
    if (lock.current || !state.book || state.store !== store) return false;
    lock.current = true;
    try {
      const book = change(state.book, op);
      setState({store, book:state.book, saving:true});
      try { await store.save(book); }
      catch { throw Error('保存失败，请检查设备空间。未覆盖本页记录。'); }
      if (ref.current !== store) return false;
      setState({store, book});
      return true;
    } catch (err) {
      if (ref.current === store) setState({store, book:state.book, error:err.message});
      return false;
    } finally {
      if (ref.current === store) lock.current = false;
    }
  }
  return {book: state.store === store && state.book || empty(), update,
    disabled:state.store !== store || !state.book || !!state.saving,
    error:state.store === store ? state.error : null, persistent:!!scope};
}

function QuoteLine({name,ctx}) {
  const {s,data,now} = ctx;
  const live = data.quotes?.stocks?.find(r => r.symbol === name);
  const row = quote(data,name,now);
  const scan = data.watch.stocks?.find(r => canonical(r.symbol) === name);
  const currency = name.endsWith('.US') ? 'USD' : 'HKD';
  if (!row) {
    const status = live?.status || scan?.status;
    const label = status === 'blocked' || status === '行情未通过核验，暂停价格提醒' ? '核验未通过' :
      status === 'expired' || live?.price || scan?.price || scan?.quote_at ? '报价已过期' :
      status ? '暂无有效报价' : '数据源未收录';
    return <Text style={s.note}>{label}</Text>;
  }
  const change = row.change_pct;
  const age = Math.max(0, Math.floor((now-Date.parse(row.quote_at))/60000));
  const source = live ? '长桥' : ctx.offline ? '离线' : ctx.live ? '盯盘' : '虚构演示';
  return <View>
    <View style={s.row}>
      <Text style={s.value}>{money(row.price)} {currency}</Text>
      <Text style={[s.label,{color:Number.isFinite(change) && change<0?s.colors.red:s.colors.green}]}>
        {Number.isFinite(change) ? (change>0?'+':'')+change.toFixed(2)+'%' : '涨跌幅暂无'}
      </Text>
    </View>
    <Text style={s.note}>{source} · {new Date(row.quote_at).toLocaleString('zh-CN',{hour12:false})}
      {age >= 1 ? ' · '+age+' 分钟前' : ''}</Text>
  </View>;
}

function SymbolRow({name, ctx}) {
  const {s, detail} = ctx;
  return <Pressable accessibilityRole="button" accessibilityLabel={'查看 '+name} onPress={() => detail(name)}
    style={s.entry}>
    <Text style={s.symbol}>{name}  ›</Text>
    <QuoteLine name={name} ctx={ctx}/>
  </Pressable>;
}

function Quotes({ctx}) {
  const {s,data,live,offline,now,Action,connect,demoOnly,discover} = ctx;
  const symbols = [...new Set([...(data.quotes?.stocks || []), ...(data.watch.stocks || [])]
    .map(row => canonical(row.symbol)).filter(Boolean))];
  const source = offline ? '离线快照 · 不能刷新行情' : !live ? '虚构演示 · 非真实行情' :
    data.quotes?.status === 'unavailable' ? '长桥暂不可用 · 仅显示有效盯盘快照' :
    data.quotes ? '长桥与盯盘快照 · 行情可能延迟' : '盯盘快照 · 行情可能延迟';
  return <View style={[s.guide,{marginBottom:16}]}>
    <Text style={s.symbol}>行情速览</Text>
    <Text style={s.note}>{source}</Text>
    {!symbols.length && <Text style={s.note}>{data.watch.status === 'expired' ? '采集已过期，请更新数据源。' : '暂无报价，请检查采集状态。'}</Text>}
    {symbols.sort((a,b) => Number(!!quote(data,b,now))-Number(!!quote(data,a,now)))
      .slice(0,4).map(name => <SymbolRow key={name} name={name} ctx={ctx}/>)}
    {symbols.length>4 && <Action title="查看全部标的" onPress={discover}/>}
    {!demoOnly && !live && <Action title={offline?'管理离线文件':'连接私人行情服务'} onPress={connect}/>}
  </View>;
}

export function Home({ctx}) {
  const {s, Action, data, now, book, discover, research, update, disabled} = ctx;
  const [sorting, setSorting] = useState(false);
  const markets = usable(data.study,now) ? data.study.radar : {};
  const brief = closeBriefs(data, now);
  return <>
    <Quotes ctx={ctx}/>

    <Pressable accessibilityRole="button" onPress={() => research(1)} style={[s.hero,{marginTop:0}]}>
      <Text style={s.caption}>市场雷达　/　近 20 日  ›</Text>
      {['US','HK'].map(key => {
        const m = markets[key];
        return <View key={key} style={[s.row,{paddingTop:10}]}>
          <Text style={s.count}>{key==='US'?'美股':'港股'}  ·  {key==='US'?'SPY':'2800'}</Text>
          <Text style={s.count}>{Number.isFinite(m?.return20) ? pct(m.return20) : '暂无'}</Text>
        </View>;
      })}
    </Pressable>
    <View style={s.row}>
      <Text style={s.symbol}>我的自选</Text>
      {!!book.watch.length && <Pressable accessibilityRole="button" style={s.link} onPress={() => setSorting(!sorting)}>
        <Text style={s.linkText}>{sorting ? '完成' : '调整顺序'}</Text></Pressable>}
      <Pressable accessibilityRole="button" style={s.link} onPress={discover}><Text style={s.linkText}>＋ 添加自选</Text></Pressable>
    </View>
    {!book.watch.length && <Text style={s.note}>在「市场」中添加代码，未收录的标的会等待同步。</Text>}
    {book.watch.map((name,i) => <View key={name}>
      <SymbolRow name={name} ctx={ctx}/>
      {sorting && <View style={[s.row,{paddingBottom:8}]}>
        <Action title="上移" disabled={disabled || i===0} onPress={() => update({type:'up',symbol:name})}/>
        <Action title="下移" disabled={disabled || i===book.watch.length-1} onPress={() => update({type:'down',symbol:name})}/>
      </View>}
    </View>)}
    {usable(data.study,now) && data.study.risk.status === 'ok' &&
      <Text style={s.warning}>快照组合 · 单日历史 VaR 95% {pct(data.study.risk.daily_loss.var95)} · 与本机持仓独立</Text>}
    <Text style={s.section}>今日研究</Text>
    {!!brief && <View style={s.entry}>
      <Text style={s.symbol}>收盘简报</Text>
      <Text style={s.body}>{brief}</Text>
      <Text style={s.note}>开盘前请复核公告、行情修订和风险变化。</Text>
    </View>}
  </>;
}

export function Discover({ctx, selected}) {
  const {s, Action, data, now, book, update, disabled, detail, research, write, position} = ctx;
  const [input,setInput] = useState('');
  const q = input.trim().toUpperCase();
  if (!selected) {
    const names = universe(data,book,now).filter(name => name.includes(q));
    let exact;
    try { exact = code(q); } catch { /* A partial query still filters existing symbols. */ }
    return <>
      <TextInput {...s.fieldProps} style={s.input} accessibilityLabel="查找股票代码" value={input} maxLength={25}
        placeholder="输入代码，如 AAPL.US 或 700.HK"
        autoCorrect={false} autoCapitalize="characters" onChangeText={setInput}
        onSubmitEditing={() => exact && detail(exact)}/>
      {exact && !names.includes(exact) && <Action title={'查看 '+exact} onPress={() => detail(exact)}/>}
      <Text style={s.note}>仅搜索本机记录和有效快照。输入完整代码可新增，暂不联网补行情。</Text>
      {names.map(name => <SymbolRow key={name} name={name} ctx={ctx}/>)}
      {!names.length && !exact && <Text style={s.body}>没有匹配，试试代码加 .US 或 .HK。</Text>}
    </>;
  }
  const watched = book.watch.includes(selected);

  const analyzed = studySymbol(data,selected,now);
  const news = fresh(data.watch,now) ? data.watch.news?.filter(n => canonical(n.symbol)===selected) : [];
  return <View style={{gap:12}}>
    <Text style={s.symbol}>{selected}</Text>
    <QuoteLine name={selected} ctx={ctx}/>
    {linkedAccounts(data,selected).map(id =>
      <Action key={id} title={'查看 '+id+' 模拟记录'} onPress={() => ctx.strategy(id)}/>)}
    <View style={s.row}>
      <Action title={watched?'移出自选':'加入自选'} selected={!watched} disabled={disabled}
        onPress={() => update({type:watched?'unwatch':'watch',symbol:selected})}/>
      <Action disabled={disabled} title={book.positions.some(p=>p.symbol===selected)?'编辑持仓':'录入持仓'} onPress={() => position(selected)}/>
    </View>
    <View style={s.row}>
      <Action title="走势扇形图" disabled={!analyzed} onPress={() => research(2,analyzed)}/>
      <Action title="事件" disabled={!analyzed} onPress={() => research(4,analyzed)}/>
      <Action title="记录判断" onPress={() => write(selected)}/>
    </View>
    {!analyzed && <Text style={s.note}>等待同步 · 请在采集机研究快照中加入 {selected}。</Text>}
    {news?.slice(0,5).map((n,i) => <Text key={i} style={s.body}>{n.title}</Text>)}
    <Action title="返回市场" onPress={ctx.discover}/>
  </View>;
}

function PaperCurve({ctx, market}) {
  const {data, s, Action} = ctx;
  const [length,setLength] = useState(20);
  const chart = paperChart(data.paper_curves?.[market], data.generated, length);
  if (!chart) return null;
  const label = market === 'US' ? '美股 · SPY' : '港股 · 2800';
  return <View style={s.entry}>
    <Text style={s.symbol}>每日研究模拟 · {label}</Text>
    <Text style={s.note}>历史结算 · {chart.start} 至 {chart.end}，共 {chart.count} 日</Text>
    <View style={s.row}>{[5,20,60].map(n => <Action key={n} title={n+' 日'}
      selected={n===length} onPress={() => setLength(n)}/>)}</View>
    {chart.count < length && <Text style={s.note}>未满 {length} 日，仅展示已有结算期。</Text>}
    <Svg height={154} width="100%" viewBox="0 0 300 140">
      <Line x1="0" x2="300" y1={chart.zero} y2={chart.zero} stroke="#91a49f"/>
      <Polyline points={chart.paths[0]} stroke={s.colors.green} fill="none" strokeWidth="2.5"/>
      <Polyline points={chart.paths[1]} stroke={s.colors.benchmark} fill="none" strokeWidth="2" strokeDasharray="5 4"/>
    </Svg>
    <View style={s.row}>
      <Text style={s.linkText}>实线 · 模拟 {pct(chart.strategy)}</Text>
      <Text style={[s.label,{color:s.colors.benchmark}]}>虚线 · 基准 {pct(chart.benchmark)}</Text>
    </View>
    <Text style={s.note}>区间超额 {(chart.excess*100).toFixed(2)} 个百分点 · 与本机持仓独立</Text>
  </View>;
}

export function Strategy({ctx, selected}) {
  const {s, data} = ctx;
  const accounts = data.local_paper || data.paired_paper;
  const markets = ['US','HK'].filter(m => paperChart(data.paper_curves?.[m],data.generated,20));
  return <>
    <Text style={s.section}>模拟账户</Text>
    {accounts?.length ? <LocalPaper ctx={ctx} selected={selected}/> :
      <Text style={s.note}>此快照没有模拟账户记录，无法判断持仓或运行状态。</Text>}
    <Text style={s.section}>研究模拟与基准</Text>
    {markets.length ? markets.map(m => <PaperCurve key={m} ctx={ctx} market={m}/>) :
      <Text style={s.note}>尚无可核对的结算曲线。</Text>}
  </>;
}

export function Portfolio({ctx, selected}) {
  const {s,Action,data,now,book,disabled,update,research} = ctx;
  const existing = book.positions.find(p => p.symbol===selected);
  const [editing,setEditing] = useState(!!selected);
  const [removing,setRemoving] = useState(false);
  const [fields,setFields] = useState({symbol:selected,shares:String(existing?.shares??''),
    cost:String(existing?.cost??''), target:String(existing?.target??'')});
  if (editing) {
    async function submit() {
      const op = removing ? {type:'remove',symbol:selected} : {type:'save',edit:!!existing,...fields};
      if (await update(op)) { setEditing(false); ctx.position(''); }
    }
    return <View style={{gap:6}}>
      <Text style={s.symbol}>{removing ? '确认删除 '+selected+'？' : existing ? '修改持仓' : '录入持仓'}</Text>
      {!removing && <>
        <Text style={s.note}>美股以美元计，港股以港币计。股数可填小数，成本为每股成本。</Text>
        {Object.entries({symbol:'完整股票代码',shares:'持有股数',cost:'每股成本',target:'目标权重 %（可留空）'}).map(([k,label]) =>
          <View key={k}><Text style={s.label}>{label}</Text>
            <TextInput {...s.fieldProps} accessibilityLabel={label} style={s.input} editable={!disabled && !(existing && k==='symbol')}
              autoCapitalize="characters" autoCorrect={false} keyboardType={k==='symbol'?'default':'decimal-pad'}
              value={fields[k]} maxLength={25} onChangeText={v=>setFields({...fields,[k]:v})}/></View>)}
      </>}
      <View style={s.row}>
        <Action title="取消" onPress={() => {setEditing(false);ctx.position('');}}/>
        <Action title={removing?'确认删除':'保存持仓'} selected disabled={disabled} onPress={submit}/>
      </View>
      {existing && !removing && <Action title="删除持仓" disabled={disabled} onPress={() => setRemoving(true)}/>}
    </View>;
  }
  return <>
    <Text style={s.note}>手动持仓 · 模拟账户请在「策略」中查看</Text>
    <Action title="＋ 录入持仓" selected disabled={disabled} onPress={() => setEditing(true)}/>
    <Text style={s.note}>按市场分别计算持仓市值占比，不含现金。手动设置的目标权重单独展示。</Text>
    {!book.positions.length && <Text style={s.section}>还没有本地持仓</Text>}
    {['US','HK'].map(m => {
      const a = allocation(book,data,m,now);
      if (!a.rows.length) return null;
      return <View key={m}>
        <View style={s.hero}>
          <Text style={s.caption}>{a.currency} · 持仓市值</Text>
          <Text style={[s.count,{fontSize:24,marginVertical:8}]}>{money(a.total)}</Text>
          <Text style={s.caption}>成本 {money(a.basis)}　浮动盈亏 {money(a.total===null ? null : a.total-a.basis)}</Text>
        </View>
        {!!a.missing && <Text style={s.warning}>{a.missing} 只缺少有效报价，暂停该市场汇总估值和权重。</Text>}
        {a.rows.map(p => <View key={p.symbol} style={s.entry}>
          <View style={s.row}><Text style={s.symbol}>{p.symbol}</Text><Text style={s.value}>{pct(p.weight)}</Text></View>
          {p.weight!==null && <View style={s.track}><View style={{height:4,width:pct(p.weight),backgroundColor:s.colors.green}}/></View>}
          <Text style={s.body}>{p.shares} 股 · 单位成本 {money(p.cost)} · 市值 {money(p.amount)}</Text>
          <Text style={s.note}>浮动盈亏 {money(p.amount == null ? null : p.amount-p.basis)} · 目标权重 {p.target===null?'未设置':p.target+'%'}</Text>
          <View style={s.row}><Action title="个股详情" onPress={() => ctx.detail(p.symbol)}/>
            <Action title="编辑" onPress={() => ctx.position(p.symbol)}/></View>
        </View>)}
      </View>;
    })}

    <Text style={s.section}>采集机风险报告</Text>
    <Text style={s.warning}>本机持仓未同步，风险待重新计算。下方入口只查看独立快照。</Text>
    <Action title="查看快照风险" onPress={() => research(3)}/>
  </>;
}

export function Backup({ctx}) {
  const {s,Action,book,update,disabled} = ctx;
  const [input,setInput] = useState('');
  const [candidate,setCandidate] = useState(null);
  const [message,setMessage] = useState('');
  const raw = JSON.stringify(book);
  function preview() {
    try { setCandidate(parseBackup(input)); setMessage(''); }
    catch (e) { setMessage(e.message); }
  }
  async function share() {
    try { await Share.share({message:raw,title:'Prism 本地组合备份'}); }
    catch { setMessage('请手动复制上方文本。'); }
  }
  return <View style={{gap:10}}>
    <Text style={s.warning}>明文备份包含自选、数量和成本，不含日记或令牌。请保存在私人目录。</Text>
    <TextInput {...s.fieldProps} style={[s.input,{height:105, textAlignVertical:'top'}]} multiline selectTextOnFocus editable={false}
      accessibilityLabel="自选与持仓备份" value={raw}/>
    {Platform.OS !== 'web' && <Action title="分享备份" disabled={disabled} onPress={share}/>}
    <Text style={s.section}>恢复记录</Text>
    <TextInput {...s.fieldProps} style={[s.input,{height:105, textAlignVertical:'top'}]} multiline accessibilityLabel="粘贴备份" value={input}
      onChangeText={value=>{setInput(value);setCandidate(null);setMessage('');}}/>
    {!candidate ? <Action title="检查备份" disabled={disabled} onPress={preview}/> : <>
      <Text style={s.warning}>将用 {candidate.watch.length} 条自选和 {candidate.positions.length} 条持仓替换当前记录。请先备份。</Text>
      <Action title="确认替换" disabled={disabled} onPress={async ()=>{
        if (await update({type:'restore',book:candidate})) {
          setInput('');setCandidate(null);setMessage('已恢复自选和持仓。');
        }
      }}/>
    </>}
    {!!message && <Text style={s.body}>{message}</Text>}
  </View>;
}
