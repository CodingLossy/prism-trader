const { test } = require('node:test');
const assert = require('node:assert/strict');
const { tiers, plans, features, entitlement, price, additions } = require('../plans');
const { renderSite } = require('../site.cjs');

test('catalogue contains unique stable IDs, valid tiers and bilingual labels', () => {
  assert.deepEqual(tiers, ['free', 'pro', 'custom']);
  assert.equal(new Set(features.map(item => item.id)).size, features.length);
  for (const feature of features) {
    assert.match(feature.id, /^[a-z_]+\.[a-z_]+$/);
    assert.ok(feature.zh && feature.en);
    assert.ok(tiers.includes(feature.tier));
    assert.ok(['available', 'planned'].includes(feature.status));
  }
  assert.equal(tiers.flatMap(additions).length, features.length);
});

test('existing features always remain available, including for unknown plans', () => {
  for (const id of ['market.daily', 'market.watch', 'portfolio.local', 'risk.local', 'research.backtest',
    'research.screen', 'ai.local', 'journal.basic', 'journal.backup', 'mobile.personal', 'data.byok', 'deploy.local']) {
    for (const tier of [...tiers, 'expired', null]) {
      assert.deepEqual(entitlement(id, tier), {included: true, available: true});
    }
  }
});

test('tier inheritance never unlocks planned or unknown features', () => {
  const denied = {included: false, available: false};
  const planned = {included: true, available: false};
  for (const id of ['analog.basic', 'market.regime', 'study.local']) {
    assert.deepEqual(entitlement(id), {included:true, available:true});
  }
  assert.deepEqual(entitlement('risk.stress', 'free'), denied);
  assert.deepEqual(entitlement('risk.stress', 'pro'), planned);
  assert.deepEqual(entitlement('risk.stress', 'custom'), planned);
  assert.deepEqual(entitlement('risk.scenarios', 'pro'), denied);
  assert.deepEqual(entitlement('risk.scenarios', 'custom'), planned);
  assert.deepEqual(entitlement('unknown', 'custom'), denied);
  assert.deepEqual(entitlement('risk.stress', '__proto__'), denied);
  for (const item of features.filter(f => f.status === 'planned')) {
    assert.equal(entitlement(item.id, 'custom').available, false);
  }
});

test('prices are indicative, currency and starting rates are explicit', () => {
  assert.equal(price('free', 'yearly'), '¥0');
  assert.equal(price('pro', 'monthly'), '¥39 / 月');
  assert.equal(price('pro', 'yearly'), '¥299 / 年');
  assert.equal(price('custom', 'monthly'), '¥199 起 / 月');
  assert.equal(price('custom', 'yearly', 'en'), 'From CNY 1999/year');
  assert.throws(() => price('free', 'weekly'));
  assert.throws(() => price('unknown', 'monthly'));
});

test('both public pages use the same feature catalogue and disclose that checkout is unavailable', () => {
  for (const locale of ['zh', 'en']) {
    const page = renderSite(locale === 'zh' ? 'zh-CN' : 'en', 'assets/icon.png');
    assert.match(page, /id="plans"/);
    assert.ok(page.includes(locale === 'zh' ? '暂未开放订阅和支付' : 'No subscriptions or payments'));
    for (const tier of tiers) {
      assert.ok(page.includes(plans[tier][locale]));
      for (const cycle of ['monthly', 'yearly']) assert.ok(page.includes(price(tier, cycle, locale)));
    }
    for (const item of features) assert.ok(page.includes(item[locale]));
  }
});
