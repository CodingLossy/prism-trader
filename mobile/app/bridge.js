const { validate, fresh, validBrief, serviceOrigin } = require('./desk');
const { validateStudy, usable } = require('./study');

const {validAccounts} = require('./localPaper');

const MAX_BYTES = 2 * 1024 * 1024;
const isObject = x => x !== null && typeof x === 'object' && !Array.isArray(x);
const timestamp = value => typeof value === 'string' ? Date.parse(value) : NaN;

function check(condition) {
  if (!condition) throw Error('snapshot');
}

// Treat files and remote responses as untrusted. Export time never renews a source.
function snapshot(raw, now = Date.now()) {
  check(typeof raw === 'string' && raw.length <= MAX_BYTES);
  let data;
  try { data = validate(JSON.parse(raw)); }
  catch { throw Error('snapshot'); }
  const generated = timestamp(data.generated);
  check(Number.isFinite(generated));
  if (generated > now + 60000) throw Error('clock');
  if (data.study != null) {
    try { validateStudy(data.study, generated); }
    catch { data.study = {status: 'invalid'}; }
  }
  for (const key of ['daily', 'watch', 'research']) {
    const part = data[key];
    check(isObject(part) && ['ok', 'partial', 'missing', 'expired', 'invalid', 'unverified'].includes(part.status));
    for (const field of ['at', 'expires_at']) {
      if (part[field] != null) check(Number.isFinite(timestamp(part[field])));
    }
    if (!['ok', 'partial'].includes(part.status)) continue;
    const at = timestamp(part.at), expiry = timestamp(part.expires_at);
    const lifetime = key === 'watch' ? 900000 : 36 * 3600000;
    check(at <= generated && expiry > at && expiry - at <= lifetime);
    if (key === 'daily') {
      check(isObject(part.markets) && typeof part.halted === 'boolean');
      for (const [market, group] of Object.entries(part.markets)) {
        check(['US', 'HK'].includes(market) && Array.isArray(group.rows));
        check(group.session == null || typeof group.session === 'string');
        for (const row of group.rows) {
          check(/^[A-Z0-9.-]{1,22}\.(US|HK)$/.test(row.symbol) && row.symbol.endsWith('.' + market));
          check(row.score >= 0 && row.score <= 100 && Number.isInteger(row.rank));
          check([...row.strengths, ...row.risks].every(v => typeof v === 'string'));
          check(row.event == null || typeof row.event === 'string');
        }
      }
    } else if (key === 'watch') {
      check(Array.isArray(part.stocks) && Array.isArray(part.news));
      for (const stock of part.stocks) {
        check(typeof stock.symbol === 'string');
        if (stock.price == null) continue;
        const quote = timestamp(stock.quote_at), valid = timestamp(stock.expires_at);
        check(Number.isFinite(stock.price) && quote <= generated && valid <= expiry &&
          valid > quote && valid - quote <= lifetime);
      }
      for (const item of part.news) {
        check(typeof item.title === 'string' && typeof item.symbol === 'string');
        check([item.source, item.published_at].every(v => v == null || typeof v === 'string'));
      }
    } else {
      check(['total', 'usable', 'blocked'].every(k => Number.isInteger(part[k]) && part[k] >= 0));
    }
  }
  return data;
}

const validId = value => typeof value === 'string' && /^[a-f0-9]{32}$/.test(value);
const safeName = value => typeof value === 'string' && value.trim() && Array.from(value).length <= 48 &&
  !/[\u0000-\u001f\u007f]/.test(value);

function storageScope(auth) {
  if (!auth?.endpoint) return undefined;
  if (!auth.accountId) return auth.endpoint;
  if (!validId(auth.accountId)) throw Error('account');
  return 'account-v1:' + auth.endpoint + ':' + auth.accountId;
}

async function limitedJSON(response, max, error) {
  if (Number(response.headers.get('content-length')) > max) throw Error(error);
  const text = await response.text();
  if (text.length > max) throw Error(error);
  try { return JSON.parse(text); } catch { throw Error(error); }
}

function connectionHint(address, key, deviceName) {
  if (!address.trim()) return '请先填写私人服务的 HTTPS 地址。';
  try { serviceOrigin(address); }
  catch { return '只填写 HTTPS 根地址，不要附带路径、账号或参数。'; }
  if (!key.trim()) return '请输入一次性配对码或移动令牌。';
  if (/^\d{8}$/.test(key.trim())) return '这是邮箱验证码。请先用私人服务生成的配对码连接。';
  if (/^pt2_/.test(key.trim()) && !safeName(deviceName)) return '请填写设备名称，最多 48 个字符。';
  return '';
}

function availability(status) {
  if (status === 429) throw Error('limited');
  if (status >= 500 && status < 600) throw Error('unavailable');
}

async function pair(fetch, auth, signal, deviceName) {
  const managed = auth.accountInvite === true;
  if (managed && !safeName(deviceName)) throw Error('device');
  const headers = {Authorization:'Pair ' + auth.invite};
  if (managed) headers['Content-Type'] = 'application/json';
  const response = await fetch(new URL(managed ? '/v1/account/pair' : '/v1/pair', auth.endpoint).href, {
    method:'POST', headers, ...(managed ? {body:JSON.stringify({device:deviceName.trim()})} : {}),
    redirect:'error', credentials:'omit', cache:'no-store', signal,
  });
  availability(response.status);
  if (response.status === 403) throw Error('denied');
  if (response.status === 404) throw Error('route');
  if (response.status !== 200) throw Error('pair');
  const result = await limitedJSON(response, 512, 'pair');
  const key = result?.session;
  if (typeof key !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(key)) throw Error('pair');
  if (!managed) return {endpoint:auth.endpoint, key, paired:true};
  if (!validId(result.account_id) || !validId(result.device_id)) throw Error('pair');
  return {endpoint:auth.endpoint, key, paired:true, accountId:result.account_id, deviceId:result.device_id};
}

async function devices(fetch, auth, signal) {
  if (!validId(auth?.accountId) || !validId(auth?.deviceId)) throw Error('devices');
  const response = await fetch(new URL('/v1/account/devices', auth.endpoint).href, {
    headers:{Authorization:'Bearer ' + auth.key}, redirect:'error', credentials:'omit', cache:'no-store', signal,
  });
  if (response.status === 401) throw Error('auth');
  if (response.status !== 200) throw Error('devices');
  const result = await limitedJSON(response, 16384, 'devices');
  if (typeof result?.account !== 'string' || !/^[a-z0-9][a-z0-9_-]{0,47}$/.test(result.account) ||
      result.current_device !== auth.deviceId || !Array.isArray(result.devices) || result.devices.length > 30 ||
      !result.devices.some(d => d?.id === auth.deviceId) ||
      !result.devices.every(d => validId(d?.id) && safeName(d?.name) && Number.isSafeInteger(d.created) &&
        Number.isSafeInteger(d.expires) && d.created > 0 && d.expires > d.created &&
        d.expires - d.created <= 12 * 3600)) throw Error('devices');
  return result;
}

async function revokeDevice(fetch, auth, target, signal) {
  if (!validId(auth?.accountId) || !validId(target)) throw Error('devices');
  const response = await fetch(new URL('/v1/account/devices/' + target, auth.endpoint).href, {
    method:'DELETE', headers:{Authorization:'Bearer ' + auth.key},
    redirect:'error', credentials:'omit', cache:'no-store', signal,
  });
  if (response.status === 401) throw Error('auth');
  if (response.status !== 200 && response.status !== 404) throw Error('devices');
}

async function revoke(fetch, auth) {
  if (!auth?.paired) return;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 5000);
  try {
    if (auth.accountId) {
      await revokeDevice(fetch, auth, auth.deviceId, controller.signal);
      return;
    }
    await fetch(new URL('/v1/pair', auth.endpoint).href, {
      method:'DELETE', headers:{Authorization:'Bearer ' + auth.key},
      redirect:'error', credentials:'omit', cache:'no-store', signal:controller.signal,
    });
  } catch { /* Disconnect locally even when the private server is unreachable. */ }
  finally { clearTimeout(timer); }
}

function syncDue(session, enabled, active, now) {
  return !!(enabled && active && session?.key && !session.offline && now >= (session.retryAt ?? session.syncedAt + 300000));
}

function retrySync(session, reason, now) {
  if (!['network','limited','unavailable','timeout'].includes(reason)) return null;
  const delay = Math.min(900000, (session.retryDelay || 150000) * 2);
  return {...session, retryDelay:delay, retryAt:now+delay};
}

// Metadata lives only as long as its validated in-memory snapshot.
const revisions = new WeakMap();
const receipts = new WeakMap();
const sectionLabels = {daily:'日报',watch:'盯盘',research:'研究同步',coverage:'覆盖统计',
  study:'研究面板',paper_curves:'模拟曲线',close_briefs:'收盘简报'};

function syncReceipt(data) {
  return receipts.get(data) || null;
}
const sections = ['daily','watch','research','coverage','study','paper_curves','close_briefs'];

function restore(packet, base, previous) {
  check(packet.base === base && typeof packet.cursor === 'string' &&
    /^v1(?:\.[a-f0-9]{32}){7}$/.test(packet.cursor) && isObject(packet.data) &&
    Array.isArray(packet.reuse) && packet.reuse.length <= sections.length);
  const payload = {...packet.data};
  const before = base.split('.'), after = packet.cursor.split('.');
  for (const name of packet.reuse) {
    const index = sections.indexOf(name) + 1;
    check(index > 0 && before[index] === after[index] && previous &&
      Object.prototype.hasOwnProperty.call(previous,name) && !Object.prototype.hasOwnProperty.call(payload,name));
    payload[name] = previous[name];
  }
  const raw = JSON.stringify(payload);
  if (raw.length > MAX_BYTES || new TextEncoder().encode(raw).length > MAX_BYTES) throw Error('size');
  return raw;
}

async function requestSummary(fetch, auth, signal, forceFull = false) {
  let bytes = 0;
  function record(data, kind, reused = []) {
    const sections = reused.map(k => sectionLabels[k]).join('、');
    receipts.set(data,Object.freeze({kind,bytes,sections}));
    return data;
  }
  const previous = auth.snapshots?.[0]?.data;
  const saved = revisions.get(previous);
  const base = !forceFull && saved && saved.key === auth.key && saved.endpoint === auth.endpoint &&
    saved.account === auth.accountId && saved.device === auth.deviceId ? saved.cursor : 'v1';
  async function read(version) {
    const headers = {Authorization:'Bearer ' + auth.key};
    if (version) headers['X-Prism-Sync'] = version;
    const response = await fetch(auth.endpoint, {
      headers, redirect:'error', credentials:'omit', cache:'no-store', signal,
    });
    if ([401, 403].includes(response.status)) throw Error('auth');
    availability(response.status);
    if (!response.ok) throw Error('http');
    if (Number(response.headers.get('content-length')) > MAX_BYTES) throw Error('size');
    const raw = await response.text();
    if (raw.length > MAX_BYTES) throw Error('size');
    const length = new TextEncoder().encode(raw).length;
    if (length > MAX_BYTES) throw Error('size');
    bytes += length;
    return raw;
  }
  const raw = await read(base);
  let packet;
  try { packet = JSON.parse(raw); } catch { throw Error('snapshot'); }
  if (packet?.schema !== 'prism.sync.v1') return record(remoteSnapshot(raw,auth),'全量');
  try {
    const result = remoteSnapshot(restore(packet,base,previous),auth);
    revisions.set(result,{cursor:packet.cursor,key:auth.key,endpoint:auth.endpoint,
      account:auth.accountId,device:auth.deviceId});
    return record(result,packet.reuse.length ? '增量' : '全量',packet.reuse);
  } catch (e) {
    if (e.message !== 'snapshot' || signal?.aborted) throw e;
    // One ordinary full read. No retries on authentication, clock or network failures.
    return record(remoteSnapshot(await read(null),auth),'回退全量');
  }
}

function remoteSnapshot(raw, auth) {
  const data = snapshot(raw);
  delete data.local_paper;
  delete data.quotes;
  const feed = data.paired_quotes;
  delete data.paired_quotes;
  if (feed !== undefined) {
    check(auth.paired && validId(auth.accountId) && validId(auth.deviceId) && feed?.account === auth.accountId);
    if (feed.status === 'unavailable') data.quotes = {status:'unavailable'};
    else {
      check(feed.status === 'ok' && Array.isArray(feed.stocks) && feed.stocks.length <= 50);
      const seen = new Set();
      for (const row of feed.stocks) {
        check(typeof row?.symbol === 'string' && /^(?:[A-Z][A-Z0-9.-]{0,19}\.US|[1-9][0-9]{0,4}\.HK)$/.test(row.symbol));
        check(!seen.has(row.symbol) && ['ok','expired','missing','blocked'].includes(row.status));
        seen.add(row.symbol);
        if (row.status !== 'ok') { check(row.price == null); continue; }
        const at=timestamp(row.quote_at), end=timestamp(row.expires_at);
        check(at <= timestamp(data.generated) && end > at && end-at <= 900000 &&
          Number.isFinite(row.price) && row.price > 0 && Number.isFinite(row.change_pct));
      }
      data.quotes = {status:'ok',stocks:feed.stocks};
    }
  }
  const paired = data.paired_paper;
  delete data.paired_paper;
  if (paired !== undefined) {
    check(auth.paired && validId(auth.accountId) && validId(auth.deviceId) &&
      auth.accountId === paired?.account && validAccounts(paired.records,timestamp(data.generated)));
    data.paired_paper = paired.records;
  }
  if (data.study) delete data.study.journal;
  return data;
}

async function readPickedFile(file, cache, name) {
  // Do not delete a document unless the picker gave us its own temporary copy.
  const prefix = cache.replace(/\/+$/, '') + '/DocumentPicker/';
  if (!file.uri.startsWith(prefix) || !/^[a-z0-9_-]+\.[a-z0-9]+$/i.test(file.uri.slice(prefix.length))) {
    throw Error('cache');
  }
  try {
    check(name.endsWith('.prism.json'));
    check(file.size > 0 && file.size <= MAX_BYTES);
    const data = snapshot(await file.text());
    delete data.paired_paper;
    delete data.quotes;
    delete data.paired_quotes;
    if (data.local_paper !== undefined) check(validAccounts(data.local_paper, timestamp(data.generated)));
    return data;
  } finally {
    file.delete();
  }
}

function landingTab(data, now) {
  if (data.paired_paper?.length || data.quotes?.stocks?.some(r =>
    r.status === 'ok' && Date.parse(r.expires_at) > now)) return 0;
  if (['US','HK'].some(code => {
    const row = data.close_briefs?.[code];
    return validBrief(row, timestamp(data.generated)) && fresh(row, now);
  })) return 0;
  if (fresh(data.daily, now) || usable(data.study, now)) return 0;
  if (fresh(data.watch, now)) return 'watch';
  return 'health';
}

function diagnosis(part, now) {
  if (part.reason === 'brief_missing') return '日报缺少研究简报，请检查采集机的筛选任务。';
  if (part.status === 'missing') return '未找到快照，请检查采集目录和任务。';
  if (part.status === 'invalid') return '快照格式异常，请检查采集日志和设备时间。';
  if (part.status === 'unverified') return '缺少有效期，请重新生成日报。';
  if (!fresh(part, now)) return '快照已过期，请更新采集数据。';
  return part.status === 'partial' ? '部分记录不可用。' : '';
}

module.exports = { syncReceipt, retrySync, MAX_BYTES, snapshot, requestSummary, readPickedFile, landingTab, diagnosis, pair, revoke, syncDue, devices, revokeDevice, storageScope, connectionHint };
