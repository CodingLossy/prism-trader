// Reject unexpected files before copying the export to nginx or Pages.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const dir = path.join(__dirname, 'dist/demo');
const base = process.env.PRISM_DEMO_BASE || '';
const files = [];
for (const item of fs.readdirSync(dir, { recursive: true, withFileTypes: true })) {
  if (item.isDirectory()) continue;
  assert(item.isFile(), 'Only regular files may be published');
  files.push(path.relative(dir, path.join(item.parentPath, item.name)).split(path.sep).join('/'));
}
const script = files.find(name => /^_expo\/static\/js\/web\/index-[a-f0-9]+\.js$/.test(name));
const icon = files.find(name => /^assets\/icon\.[a-f0-9]+\.png$/.test(name));
assert(script && icon, 'Missing web bundle or icon');
assert.deepEqual(files.sort(), ['index.html', 'metadata.json', script, icon].sort());
const page = path.join(dir, 'index.html');
const html = fs.readFileSync(page, 'utf8');
assert(html.includes('src="' + base + '/' + script + '"'), 'Wrong script base path');
assert(fs.readFileSync(path.join(dir, script), 'utf8').includes(base + '/' + icon), 'Wrong icon path');
const policy = "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; img-src 'self' data:; connect-src 'none'; base-uri 'none'; form-action 'none'";
const demo = html.replace('lang="en"', 'lang="zh-CN"')
  .replace('<head>', '<head>\n    <meta http-equiv="Content-Security-Policy" content="' + policy + '">')
  .replace('<title>Prism Trader</title>', '<title>Prism Trader · 虚构数据演示</title>')
  .replace('You need to enable JavaScript to run this app.', '请启用 JavaScript 查看演示。');
assert(demo.includes(policy));
const { renderSite } = require('./site.cjs');
fs.writeFileSync(path.join(dir, 'demo.html'), demo);
fs.copyFileSync(path.join(__dirname, 'site.css'), path.join(dir, 'site.css'));
fs.writeFileSync(page, renderSite('zh-CN', icon));
fs.writeFileSync(path.join(dir, 'en.html'), renderSite('en', icon));
console.log('Checked static demo at ' + (base || '/'));
