const { validate, fresh } = require('./desk');
const { validateStudy, usable } = require('./study');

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

async function pair(fetch, auth, signal) {
  const response = await fetch(new URL('/v1/pair', auth.endpoint).href, {
    method:'POST', headers:{Authorization:'Pair ' + auth.invite},
    redirect:'error', credentials:'omit', cache:'no-store', signal,
  });
  if (response.status !== 200 || Number(response.headers.get('content-length')) > 512) throw Error('pair');
  const text = await response.text();
  if (text.length > 512) throw Error('pair');
  const key = JSON.parse(text)?.session;
  if (typeof key !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(key)) throw Error('pair');
  return {endpoint:auth.endpoint, key, paired:true};
}

async function revoke(fetch, auth) {
  if (!auth?.paired) return;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 5000);
  try {
    await fetch(new URL('/v1/pair', auth.endpoint).href, {
      method:'DELETE', headers:{Authorization:'Bearer ' + auth.key},
      redirect:'error', credentials:'omit', cache:'no-store', signal:controller.signal,
    });
  } catch { /* Disconnect locally even when the private server is unreachable. */ }
  finally { clearTimeout(timer); }
}

function syncDue(session, enabled, active, now) {
  return !!(enabled && active && session?.key && !session.offline && now - session.syncedAt >= 300000);
}

async function requestSummary(fetch, auth, signal) {
  const response = await fetch(auth.endpoint, {
    headers: { Authorization: 'Bearer ' + auth.key },
    redirect: 'error', credentials: 'omit', cache: 'no-store', signal,
  });
  if ([401, 403].includes(response.status)) throw Error('auth');
  if (!response.ok) throw Error('http');
  if (Number(response.headers.get('content-length')) > MAX_BYTES) throw Error('size');
  const data = snapshot(await response.text());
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
    return snapshot(await file.text());
  } finally {
    file.delete();
  }
}

function landingTab(data, now) {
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

module.exports = { MAX_BYTES, snapshot, requestSummary, readPickedFile, landingTab, diagnosis, pair, revoke, syncDue };
