import React, {useEffect, useRef, useState} from 'react';
import {Alert, Text, View} from 'react-native';
import {fetch} from 'expo/fetch';
import {devices, revokeDevice} from './bridge';

export default function AccountScreen({auth, Action, s, stamp, connect, disconnect}) {
  const pending = useRef(null);
  const [state, setState] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function update(target) {
    if (!auth?.accountId || pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    const timer = setTimeout(() => controller.abort(), 10000);
    setBusy(true);
    setError('');
    try {
      if (target) {
        await revokeDevice(fetch, auth, target, controller.signal);
        setState(null);
      }
      const result = await devices(fetch, auth, controller.signal);
      if (pending.current === controller) setState(result);
    } catch (err) {
      if (pending.current === controller) {
        if (err.message === 'auth') disconnect('账户会话已撤销或过期。');
        else setError('设备列表暂不可用，请检查服务连接后刷新。');
      }
    } finally {
      clearTimeout(timer);
      if (pending.current === controller) {
        pending.current = null;
        setBusy(false);
      }
    }
  }
  useEffect(() => {
    update();
    return () => {
      const controller = pending.current;
      pending.current = null;
      controller?.abort();
    };
  }, []);

  if (!auth?.accountId) return <>
    <Text style={s.note}>需要自托管账户配对码（pt2_）。旧令牌、演示和离线模式不提供设备管理。</Text>
    <Action title="前往数据来源" onPress={connect}/>
  </>;
  return <>
    <Text style={s.note}>只管理这台私人服务上的账户会话。撤销设备会立即禁止它继续读取服务器快照，不会删除设备上已保存的数据。</Text>
    {state && <Text style={s.section}>账户：{state.account}</Text>}
    <Action title={busy ? '正在更新…' : '刷新设备列表'} disabled={busy} onPress={() => update()}/>
    {!!error && <Text accessibilityRole="alert" style={s.warning}>{error}</Text>}
    {state?.devices.map(device => <View key={device.id} style={s.entry}>
      <Text style={s.label}>{device.name}{device.id === state.current_device ? '（当前设备）' : ''}</Text>
      <Text style={s.note}>配对于 {stamp(device.created * 1000)} · 到期 {stamp(device.expires * 1000)}</Text>
      {device.id !== state.current_device && <Action title="撤销设备" disabled={busy} onPress={() => {
        Alert.alert('撤销设备？', '此设备需要新的配对码才能重新连接。', [
          {text:'取消', style:'cancel'}, {text:'撤销', style:'destructive', onPress:() => update(device.id)},
        ]);
      }}/>}
    </View>)}
    <Action title="断开当前设备" disabled={busy} onPress={() => disconnect()}/>
  </>;
}
