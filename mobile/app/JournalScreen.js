import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Platform, Share, Text, TextInput, View } from 'react-native';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { createEntry, exportBackup, journalStore, limit, mergeBackup, outcomes, report, reviewEntry } from './journal';

const labels = ['待复盘', ...outcomes];
const palette = ['#c5d4d1', '#73e5b1', '#f5ba67', '#b4cff9'];

export default function Journal({ endpoint, offline, demo, seed, Action, s, stamp, scroll }) {
  const store = useMemo(() => journalStore(endpoint ? AsyncStorage : {
    getItem: () => demo.current,
    setItem: (_, value) => { demo.current = value; },
    removeItem: () => { demo.current = null; },
  }, endpoint || 'demo'), [endpoint, demo]);
  const [entries, setEntries] = useState(null);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const lock = useRef(false);
  const [mode, setMode] = useState(seed ? 'create' : '');
  const [active, setActive] = useState(null);
  const [symbol, setSymbol] = useState(seed);
  const [thesis, setThesis] = useState('');
  const [counter, setCounter] = useState('');
  const [outcome, setOutcome] = useState('');
  const [evidence, setEvidence] = useState('');
  const [pendingOnly, setPendingOnly] = useState(false);
  const [backupInput, setBackupInput] = useState('');
  const [notice, setNotice] = useState('');

  useEffect(() => {
    let mounted = true;
    store.load().then(rows => { if (mounted) setEntries(rows); })
      .catch(() => { if (mounted) setError('无法读取本机日记。已停止写入，请重新打开日记。'); });
    return () => { mounted = false; };
  }, [store]);

  function edit(next, row = null) {
    scroll.current?.scrollTo({y: 0, animated: false});
    setMode(next);
    setActive(row);
    setSymbol('');
    setThesis('');
    setCounter('');
    setOutcome('');
    setEvidence('');
    setBackupInput('');
    setNotice('');
    setError('');
  }

  async function shareBackup() {
    const text = exportBackup(entries);
    setError('');
    setNotice('');
    try {
      if (Platform.OS === 'web' && typeof document !== 'undefined' && typeof Blob !== 'undefined') {
        const blob = new Blob([text], { type: 'application/json;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = 'prism-journal-backup.json';
        document.body.appendChild(link);
        link.click();
        link.remove();
        URL.revokeObjectURL(url);
        setNotice('已下载 prism-journal-backup.json，请妥善保存在私人目录。');
      } else {
        await Share.share({ message: text, title: 'Prism 决策日记备份' });
        setNotice('已唤起系统分享，可保存到备忘录或本地文件。');
      }
    } catch {
      setError('导出未完成，可直接复制下方 JSON 文本手动保存。');
    }
  }

  async function importBackup() {
    if (lock.current) return;
    let merged;
    try {
      merged = mergeBackup(entries, backupInput);
    } catch (err) {
      setError(err.message);
      setNotice('');
      return;
    }
    lock.current = true;
    setSaving(true);
    try {
      await store.save(merged.entries);
      setEntries(merged.entries);
      setBackupInput('');
      setError('');
      setNotice(`已导入 ${merged.added} 条，更新复盘 ${merged.upgraded} 条，跳过重复 ${merged.skipped} 条。`);
    } catch {
      setError('导入保存失败，请检查设备存储空间并重试。');
    } finally {
      lock.current = false;
      setSaving(false);
    }
  }

  async function save() {
    if (lock.current) return;
    let next;
    try {
      if (mode === 'create') {
        if (entries.length >= limit) throw Error('日记已满，请先删除不需要的记录。');
        next = [createEntry({ symbol, thesis, counter }, Date.now()), ...entries];
      } else if (mode === 'review') {
        const reviewed = reviewEntry(active, outcome, evidence, Date.now());
        next = entries.map(row => row === active ? reviewed : row);
      } else if (mode === 'delete') {
        next = entries.filter(row => row !== active);
      } else return;
    } catch (err) {
      setError(err.message);
      return;
    }
    lock.current = true;
    setSaving(true);
    try {
      await store.save(next);
      setEntries(next);
      setPendingOnly(false);
      edit('');
    } catch {
      setError('保存失败，请检查设备存储空间并重试。');
    } finally {
      lock.current = false;
      setSaving(false);
    }
  }

  function field(label, value, set, code = false) {
    return <>
      <Text style={s.label}>{label}</Text>
      <TextInput {...s.fieldProps} style={[s.input, !code && {minHeight: 84, textAlignVertical: 'top'}]}
        value={value} accessibilityLabel={label} editable={!saving} onChangeText={set}
        maxLength={code ? 25 : 500} multiline={!code} autoCorrect={false}
        autoCapitalize={code ? 'characters' : 'none'}/>
    </>;
  }

  if (!entries) return <Text style={s.note}>{error || '正在读取日记…'}</Text>;
  const counts = report(entries);
  const visible = pendingOnly ? entries.filter(row => !row.review) : entries;
  return <View style={{gap: 12, paddingTop: 12}}>
    <Text style={s.note}>{endpoint
      ? '本机日记 · 按服务地址区分，断开后保留。未加密，请勿记录账户或密钥。'
      : offline ? '临时日记 · 退出离线文件或重启应用后清空。'
      : '演示日记 · 刷新网页或重启应用后清空，请勿填写私人信息。'}</Text>
    {!mode && <>
      <View style={s.hero}>
        <Text style={s.caption}>已复盘 {entries.length - counts[0]} / {entries.length} 条 · 手动判定</Text>
        <View style={[s.distribution, {backgroundColor: '#375254'}]}>
          {counts.map((n, i) => n > 0 && <View key={i} style={{flex: n, backgroundColor: palette[i]}}/>)}
        </View>
        <View style={s.row}>{labels.map((label, i) =>
          <Text key={label} style={[s.count, {color: palette[i]}]}>{label} {counts[i]}</Text>)}</View>
      </View>
      <Text style={s.note}>结论反映你对证据的判断，不能用于计算收益率或胜率。</Text>
      <View style={s.row}>
        <Action title="新增判断" selected onPress={() => edit('create')}/>
        <Action title={pendingOnly ? '显示全部' : '只看待复盘'} onPress={() => setPendingOnly(!pendingOnly)}/>
        <Action title="备份" onPress={() => edit('backup')}/>
      </View>
      {!visible.length && <Text style={s.body}>{pendingOnly ? '没有待复盘记录。' : '从一条可以被证伪的判断开始。'}</Text>}
    </>}
    {mode === 'create' && <>
      {field('股票代码（含 .US 或 .HK）', symbol, setSymbol, true)}
      {field('当时的判断与依据', thesis, setThesis)}
      {field('什么情况会推翻这个判断？', counter, setCounter)}
    </>}
    {(mode ? (active ? [active] : []) : visible).map((row, i) =>
      <View key={i} style={s.entry}>
        <View style={s.row}>
          <Text style={s.symbol}>{row.symbol}</Text>
          <Text style={s.value}>{row.review?.outcome || '待复盘'}</Text>
        </View>
        <Text style={s.note}>{stamp(row.at)}</Text>
        <Text selectable style={s.body}>{row.thesis}</Text>
        <Text selectable style={s.warning}>反证条件 · {row.counter}</Text>
        {row.review && <>
          <Text style={s.note}>复盘于 {stamp(row.review.at)}</Text>
          <Text selectable style={s.body}>{row.review.evidence}</Text>
        </>}
        {!mode && <View style={s.row}>
          {!row.review && <Action title="复盘" onPress={() => edit('review', row)}/>}
          <Action title="删除" onPress={() => edit('delete', row)}/>
        </View>}
      </View>)}
    {mode === 'review' && <>
      <View style={s.row}>{outcomes.map(label => <Action key={label} title={label}
        selected={outcome === label} disabled={saving} onPress={() => setOutcome(label)}/>)}</View>
      {field('实际发生了什么？请写下可核对的证据。', evidence, setEvidence)}
    </>}
    {mode === 'backup' && <>
      <Text style={s.label}>导出备份（卸载或换装新版 APK 前请先备份）</Text>
      {entries.length > 0 ? <>
        <View style={s.row}>
          <Action title={Platform.OS === 'web' ? '下载备份 JSON' : '分享 / 保存备份'} selected disabled={saving} onPress={shareBackup}/>
        </View>
        <TextInput {...s.fieldProps} style={[s.input, {minHeight: 96, textAlignVertical: 'top'}]}
          value={exportBackup(entries)} editable={false} selectTextOnFocus multiline
          accessibilityLabel="当前日记备份 JSON"/>
      </> : <Text style={s.note}>当前还没有日记记录可导出。</Text>}
      <Text style={s.label}>导入备份（按股票代码与时间戳去重合并，不覆盖已有记录）</Text>
      <TextInput {...s.fieldProps} style={[s.input, {minHeight: 112, textAlignVertical: 'top'}]}
        value={backupInput} editable={!saving} onChangeText={setBackupInput}
        placeholder="粘贴 prism.journal.backup.v1 格式的 JSON"
        multiline autoCorrect={false} autoCapitalize="none" accessibilityLabel="导入日记备份 JSON"/>
      {!!notice && <Text style={s.body}>{notice}</Text>}
      {!!error && <Text accessibilityRole="alert" style={s.warning}>{error}</Text>}
      <View style={s.row}>
        <Action title="返回" disabled={saving} onPress={() => edit('')}/>
        <Action title={saving ? '导入中' : '合并导入'} disabled={saving} selected onPress={importBackup}/>
      </View>
    </>}
    {!!mode && mode !== 'backup' && <>
      <Text style={s.note}>{mode === 'delete' ? '删除后无法恢复这条日记及其复盘。' :
        '保存后不能修改。离开本页会丢弃未保存的内容。'}</Text>
      {!!error && <Text accessibilityRole="alert" style={s.warning}>{error}</Text>}
      <View style={s.row}>
        <Action title="取消" disabled={saving} onPress={() => edit('')}/>
        <Action title={saving ? '保存中' : mode === 'delete' ? '确认删除' : '确认保存'}
          disabled={saving} selected onPress={save}/>
      </View>
    </>}
  </View>;
}
