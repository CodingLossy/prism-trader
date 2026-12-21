import React, {useEffect, useRef, useState} from 'react';
import {Alert, Text, TextInput, View} from 'react-native';
import {fetch} from 'expo/fetch';
import * as aes from 'expo-crypto';
import {cloudClient, vaultCrypto, loginEmail, cloudOverview} from './cloud';
import {plans} from './plans';

// The form already spaces rows with gap. Avoid adding a second gap under each field.
const formInput = {marginBottom: 0};
const crypto = vaultCrypto(aes);
const count = b => '自选 ' + b.watch.length + ' 只，持仓 ' + b.positions.length + ' 只';
const messages = {
  400:'请检查邮箱和验证码。', 401:'验证码或会话已失效，请重新登录。',
  409:'另一台设备已更新，请刷新后重新核对。', 429:'请求过于频繁，请稍后再试。',
  key:'密钥错误或备份损坏，未覆盖数据。', invalid:'云端响应异常，请稍后重试。',
  local:'本机写入失败，请检查设备空间。',
  503:'云服务暂时不可用，请稍后再试。',
};

export default function CloudScreen({auth, setAuth, profile, ctx, stamp}) {
  const {s, Action, update, book, disabled} = ctx;
  const [remember, setRemember] = useState(false);
  const [email, setEmail] = useState('');
  const [code, setCode] = useState('');
  const [retryAt, setRetryAt] = useState(0);
  const [remaining, setRemaining] = useState(0);
  const address = loginEmail(email);
  useEffect(() => {
    if (!retryAt) return;
    const timer = setInterval(() => {
      const seconds = Math.max(0, Math.ceil((retryAt - Date.now()) / 1000));
      setRemaining(seconds);
      if (!seconds) clearInterval(timer);
    }, 1000);
    return () => clearInterval(timer);
  }, [retryAt]);
  const [voucher, setVoucher] = useState('');
  const [secret, setSecret] = useState('');
  const [show, setShow] = useState(false);
  const [vault, setVault] = useState(null);
  const [preview, setPreview] = useState(null);
  const [devices, setDevices] = useState([]);
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const pending = useRef(null);
  const active = useRef(false);
  useEffect(() => {
    active.current = true;
    const timer = auth && setTimeout(refresh, 0);
    return () => { clearTimeout(timer); active.current = false; pending.current?.abort(); };
  }, []);
  function refresh() {
    run(async api => {
      setPreview(null);
      setVault(null);
      setDevices([]);
      setShow(false);
      setSecret('');
      const overview = await cloudOverview(api, auth, profile);
      if (!active.current) return;
      setAuth(overview.user);
      setDevices(overview.devices);
      setVault(overview.vault);
      return '已刷新。';
    });
  }
  async function run(task) {
    if (!active.current || pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    const timer = setTimeout(() => controller.abort(), 15000);
    setBusy(true);
    setMessage('');
    try {
      const text = await task(cloudClient(fetch, controller.signal));
      if (active.current) setMessage(text || '');
    } catch (e) {
      if (!active.current) return;
      if (e.message === '401' && auth) {
        setAuth(null);
        Alert.alert('云端会话已失效，请重新登录。');
      } else {
        if (e.message === '409') { setVault(null); setPreview(null); }
        setMessage(messages[e.message] || '操作未确认，请刷新查看状态。');
      }
    } finally {
      clearTimeout(timer);
      pending.current = null;
      if (active.current) setBusy(false);
    }
  }
  function confirm(title, description, task) {
    Alert.alert(title, description, [{text:'取消',style:'cancel'},
      {text:'确认',style:'destructive',onPress:() => run(task)}]);
  }
  const note = <Text accessibilityLiveRegion="polite" style={s.note}>{busy ? '处理中…' : message}</Text>;
  if (!auth) return <View style={{gap:12}}>
    <Text style={s.note}>邮箱即账号，首次验证即注册。每次登录使用新验证码，无需设置密码。仅向 Prism 云服务和邮件服务提供邮箱，登录不会上传持仓。</Text>
    <TextInput {...s.fieldProps} style={[s.input, formInput]} accessibilityLabel="云账户邮箱" placeholder="电子邮箱" value={email}
      autoCorrect={false} autoCapitalize="none" keyboardType="email-address" editable={!busy}
      maxLength={254} onChangeText={v => { setEmail(v); setCode(''); setMessage(''); }}/>
    <Action title={remaining ? remaining+' 秒后可重发' : '发送邮箱验证码'} disabled={busy || !address || remaining > 0} onPress={() => run(async api => {
      await api.send(address);
      if (!active.current) return;
      setCode('');
      setRetryAt(Date.now()+60000);
      setRemaining(60);
      return '验证码已发送，10 分钟内有效。请使用最新一封邮件中的验证码。';
    })}/>
    <Text style={s.label}>8 位验证码</Text>
    <TextInput {...s.fieldProps} style={[s.input, formInput, {fontSize: 18, fontWeight: '600'}]}
      accessibilityLabel="8 位邮箱验证码" placeholder="输入邮件中的验证码" value={code}
      maxLength={8} keyboardType="number-pad" editable={!busy} onChangeText={setCode}/>
    <Action title={remember ? '✓ 记住本机 · 点击取消' : '记住本机（可选）'} selected={remember}
      disabled={busy} onPress={() => setRemember(!remember)}/>
    <Text style={s.note}>仅在自己的设备上开启。重启后联网核验，最长 12 小时有效。</Text>
    <Action title="验证并登录" disabled={busy || !address || !/^\d{8}$/.test(code)} onPress={() => run(async api => {
      const user = await api.login(address, code);
      if (active.current) setAuth(user, remember);
    })}/>
    {note}
  </View>;
  const identity = profile && auth.id + ':' + profile;
  return <View style={{gap:12}}>
    <Text style={s.section}>云账户 · {plans[auth.plan].zh}</Text>
    <Text selectable style={s.note}>账户 ID · {auth.id}</Text>
    {!!auth.until && <Text style={s.body}>会员到期 · {stamp(auth.until)}</Text>}
    <Text style={s.note}>当前会话到 {stamp(auth.expires)}。切换数据来源不会退出云账户。</Text>
    <Action title={profile ? '刷新权益、设备和备份' : '刷新权益和设备'} disabled={busy} onPress={refresh}/>
    {note}
    <Text style={s.section}>兑换会员</Text>
    <Text style={s.note}>兑换码限用一次。同等级续期，不同等级请在当前会员到期后兑换。不会扣款或自动续费。</Text>
    <TextInput {...s.fieldProps} style={[s.input, formInput]} accessibilityLabel="会员兑换码" placeholder="PT- 开头的兑换码"
      value={voucher} autoCorrect={false} autoComplete="off" secureTextEntry autoCapitalize="none"
      onChangeText={setVoucher} editable={!busy} maxLength={40}/>
    <Action title="兑换到当前账户" disabled={busy || !voucher.trim()} onPress={() =>
      confirm('确认兑换？','将兑换至云账户 '+auth.id.slice(0,8)+'，使用后无法转给其他账户。',async api => {
        try {
          const next = await api.redeem(auth, voucher);
          if (active.current) { setVoucher(''); setAuth(next); }
          return '已兑换 · '+plans[next.plan].zh+'，到期时间 '+stamp(next.until);
        } catch (e) {
          if (e.message === '409') return '当前等级与兑换码不符，未消耗兑换码。';
          if (['400','404','voucher'].includes(e.message)) return '兑换码无效、已过期或已使用，请刷新权益后核对。';
          throw e;
        }
      })}/>
    {!profile && <Text style={s.note}>如需加密备份或恢复自选和持仓，请在「我的 → 数据来源」使用 pt2_ 配对码连接对应私人账户。会员和设备管理无需配对。</Text>}
    {profile && vault && <>
      <Text style={s.note}>手动备份仅包含当前私人账户的自选和持仓，密钥由你保管，遗失无法找回。</Text>
      <Text style={s.section}>{vault.sealed ? '加密备份 · 版本 '+vault.version : '云端暂无备份'}</Text>
      <Text style={s.note}>本机 · {count(book)}</Text>
      {!vault.sealed && <Action title="生成新恢复密钥" disabled={busy} onPress={() => run(async () => {
        setSecret(await crypto.generate()); setShow(true);
        return '请先将恢复密钥保存到密码管理器，离开此页后不再显示。';
      })}/>}
      {show ? <Text selectable style={s.body}>{secret}</Text> : !!vault.sealed &&
        <TextInput {...s.fieldProps} style={[s.input, formInput]} accessibilityLabel="恢复密钥" placeholder="输入 64 位恢复密钥"
          editable={!busy} secureTextEntry autoCapitalize="none" autoComplete="off" autoCorrect={false}
          value={secret} onChangeText={v => { setSecret(v.trim().toLowerCase()); setPreview(null); }}/>}
      {!!secret && <Action title="清除本页密钥" disabled={busy} onPress={() => {
        setSecret(''); setShow(false); setPreview(null);
      }}/>}
      {vault.sealed && !preview && <Action title="本机解密并预览" disabled={busy || !secret} onPress={() => run(async () => {
        setPreview(await crypto.decrypt(vault, secret, identity));
      })}/>}
      {preview && <>
        <Text style={s.body}>云端 · {count(preview)}</Text>
        <Action title="恢复到本机" disabled={busy || disabled} onPress={() => confirm('替换本机自选与持仓？',
          '本机 '+count(book)+' 将被云端 '+count(preview)+' 替换。', async () => {
            if (!await update({type:'restore',book:preview})) throw Error('local');
            return '已恢复到本机。';
          })}/>
      </>}
      <Action title="加密上传本机记录" disabled={busy || disabled || (!vault.sealed ? !show : !preview)}
        onPress={() => confirm('确认已保存恢复密钥？', count(book)+' 将加密上传并替换云端备份。', async api => {
          const encrypted = await crypto.encrypt(book, secret, identity, vault.version+1);
          setVault(await api.write(auth, vault.version, encrypted));
          setPreview(null); setShow(false); setSecret('');
          return '上传完成。';
        })}/>
      {vault.sealed && <Action title="删除云端备份" disabled={busy} onPress={() => confirm('删除云端备份？',
        '此操作无法撤销。本机记录保留。', async api => {
          setVault(await api.write(auth, vault.version, null));
          setPreview(null); setShow(false); setSecret('');
          return '已删除云端备份。';
        })}/>}
    </>}
    {devices.map(d => <View key={d.device} style={s.entry}>
      <Text style={s.note}>会话 {d.device.slice(0,8)} · {stamp(d.expires)} 到期</Text>
      {d.device === auth.device ? <Text style={s.label}>当前设备</Text> :
        <Action title="撤销此会话" disabled={busy} onPress={() => confirm('撤销其他设备？','对方需要重新验证邮箱。',async api => {
          await api.revoke(auth, d.device);
          setDevices(devices.filter(item => item !== d));
        })}/>}
    </View>)}
    <Action title="退出云账户" disabled={busy} onPress={() => {
      setAuth(null);
      cloudClient(fetch).revoke(auth, auth.device).catch(() => Alert.alert('已退出本机，服务端会话撤销未确认。'));
    }}/>
  </View>;
}
