const {checkBook} = require('./portfolio');

const origin = 'https://prism-api.lossy.top';
const uuid = value => typeof value === 'string' && /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(value);
const token = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
const version = n => Number.isSafeInteger(n) && n >= 0;
const sealed = value => typeof value === 'string' && value.length >= 40 && value.length <= 48000 &&
  value.length % 4 === 0 && /^[A-Za-z0-9+/]+={0,2}$/.test(value);

function valid(ok) {
  if (!ok) throw Error('invalid');
}

function cloudClient(fetch, signal) {
  async function request(path, method, auth, data) {
    const headers = {};
    if (auth) {
      valid(token(auth.token));
      headers.Authorization = 'Bearer ' + auth.token;
    }
    if (data) headers['Content-Type'] = 'application/json';
    const res = await fetch(origin + '/v1/' + path, {
      headers, method, signal, redirect:'error', credentials:'omit', cache:'no-store',
      ...(data ? {body:JSON.stringify(data)} : {}),
    });
    if (res.status !== 200) throw Error(String(res.status));
    valid(Number(res.headers.get('content-length')) <= 52000);
    const text = await res.text();
    valid(text.length <= 52000);
    return JSON.parse(text);
  }
  function account(result, credential) {
    valid(uuid(result.id) && uuid(result.device) && token(credential) &&
      Number.isSafeInteger(result.expires) && result.expires > Date.now() &&
      ['free','pro','custom'].includes(result.plan) &&
      (result.plan === 'free' || (Number.isSafeInteger(result.until) && result.until > Date.now())));
    return {id:result.id, device:result.device, token:credential, expires:result.expires,
      plan:result.plan, until:result.until};
  }
  return {
    async send(email) {
      valid((await request('auth/code','POST',null,{email})).sent === true);
    },
    async login(email, code) {
      const result = await request('auth/verify','POST',null,{email,code});
      return account(result, result.token);
    },
    async me(auth) {
      const next = account(await request('me','GET',auth), auth.token);
      valid(next.id === auth.id && next.device === auth.device);
      return next;
    },
    async redeem(auth, input) {
      const code = input.trim().toUpperCase();
      if (!/^PT-[0-9A-F]{32}$/.test(code)) throw Error('voucher');
      const result = await request('redeem','POST',auth,{code});
      const next = account(result, auth.token);
      valid(next.id === auth.id && next.device === auth.device);
      return next;
    },
    async devices(auth) {
      const {devices} = await request('devices','GET',auth);
      valid(Array.isArray(devices) && devices.some(d => d.device === auth.device) &&
        devices.every(d => uuid(d.device) && Number.isSafeInteger(d.expires)));
      return devices;
    },
    async revoke(auth, id) {
      valid(uuid(id));
      valid((await request('devices/'+id,'DELETE',auth)).revoked === true);
    },
    async vault(auth) {
      const data = await request('vault','GET',auth);
      valid(version(data.version) && (data.sealed === null || sealed(data.sealed)));
      return {version:data.version, sealed:data.sealed};
    },
    async write(auth, current, ciphertext) {
      valid(version(current) && (ciphertext === null || sealed(ciphertext)));
      const result = ciphertext === null
        ? await request('vault','DELETE',auth,{version:current})
        : await request('vault','PUT',auth,{version:current, sealed:ciphertext});
      valid(result.version === current + 1);
      return {version:result.version, sealed:ciphertext};
    },
  };
}

// Only the validated portfolio schema crosses the encryption boundary.
function vaultCrypto(aes) {
  const key = async value => {
    if (!token(value)) throw Error('key');
    return aes.AESEncryptionKey.import(value, 'hex');
  };
  const options = (id, revision) => {
    const [account, profile, extra] = id.split(':');
    valid(uuid(account) && /^[a-f0-9]{32}$/.test(profile) && extra === undefined && version(revision));
    return {additionalData:new TextEncoder().encode('prism.v1:' + id + ':' + revision)};
  };
  return {
    async generate() {
      return (await aes.AESEncryptionKey.generate(aes.AESKeySize.AES256)).encoded('hex');
    },
    async encrypt(book, secret, id, revision) {
      const plain = new TextEncoder().encode(JSON.stringify(checkBook(book)));
      const data = await aes.aesEncryptAsync(plain, await key(secret), options(id, revision));
      return data.combined('base64');
    },
    async decrypt(vault, secret, id) {
      try {
        const data = aes.AESSealedData.fromCombined(vault.sealed);
        const plain = await aes.aesDecryptAsync(data, await key(secret), options(id, vault.version));
        return checkBook(JSON.parse(new TextDecoder().decode(plain)));
      } catch { throw Error('key'); }
    },
  };
}

function cloudProfile(enabled, session) {
  return enabled && session?.paired && !session.offline && session.accountId || null;
}

function loginEmail(input) {
  const email = input.trim().toLowerCase();
  return email.length <= 254 && /^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$/.test(email) ? email : '';
}

async function cloudOverview(api, auth, profile) {
  const [user, devices, vault] = await Promise.all([api.me(auth), api.devices(auth), profile ? api.vault(auth) : null]);
  return {user, devices, vault};
}

module.exports = {cloudClient, vaultCrypto, cloudProfile, loginEmail, cloudOverview};
