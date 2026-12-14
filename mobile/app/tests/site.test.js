const { test } = require('node:test');
const assert = require('node:assert/strict');
const { renderSite } = require('../site.cjs');
const { sample } = require('../desk');

for (const lang of ['zh-CN', 'en']) {
  const html = renderSite(lang, 'assets/icon.png');
  test(lang + ' homepage works under a repository subpath and matches the demo', () => {
    const other = lang === 'en' ? 'index.html' : 'en.html';
    assert.ok(html.includes('<html lang="' + lang + '">'));
    assert.ok(html.includes('<a href="' + other + '"'));
    assert.match(html, /href="demo\.html"/);
    assert.match(html, /href="site\.css"/);
    assert.doesNotMatch(html, /(?:src|href)="\/|<script|<form|<iframe/i);
    for (const { rows } of Object.values(sample(0).daily.markets)) {
      for (const row of rows) {
        assert.ok(html.includes(row.symbol));
        assert.ok(html.includes(row.change_20_pct.toFixed(2) + '%'));
      }
    }
  });

  test(lang + ' technical services link drafts a public issue with a privacy warning', () => {
    const link = html.match(/href="([^"]+\/issues\/new\?[^"]+)"/)[1];
    const url = new URL(link.replaceAll('&amp;', '&'));
    assert.equal(url.origin + url.pathname, 'https://github.com/CodingLossy/prism-trader/issues/new');
    assert.deepEqual([...url.searchParams.keys()], ['title', 'body']);
    assert.match(url.searchParams.get('body'), lang === 'en' ? /public.*credentials/ : /公开.*密钥/);
    assert.doesNotMatch(link, /ORBIT|BAY|00000/);
  });
}
