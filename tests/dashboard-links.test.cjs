const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

test('dashboard links only accept absolute HTTP(S) URLs without credentials', () => {
  const code = fs.readFileSync(path.join(__dirname, '../src/prism_trader/dashboard/static/app.js'), 'utf8');
  const page = { URL, document: { addEventListener() {} } };
  vm.runInNewContext(code, page);
  for (const input of [null, '', '/relative', '//example.org', 'data:text/plain,test',
    'https://user:pass@example.org', 'file:///tmp', 'https://']) {
    assert.equal(page.newsUrl(input), '');
  }
  assert.equal(page.newsUrl('https://example.org/news?x=2'), 'https://example.org/news?x=2');
});
