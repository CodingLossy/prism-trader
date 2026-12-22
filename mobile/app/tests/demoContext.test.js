const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');

test('Docker demo includes each local module imported by the app', () => {
  const root = path.join(__dirname, '..');
  const included = new Set(fs.readFileSync(path.join(root,'.dockerignore'),'utf8').split(/\r?\n/));
  const pending = new Set(['index.js']);
  for (const file of pending) {
    assert.ok(included.has('!' + file), file + ' is missing from the Docker context');
    const source = fs.readFileSync(path.join(root,file),'utf8');
    for (const [,name] of source.matchAll(/(?:from\s*|require\(\s*|import\(\s*)['"]\.\/([^'"]+)['"]/g)) {
      if (!path.extname(name) || name.endsWith('.js')) pending.add(path.extname(name) ? name : name + '.js');
    }
  }
});
