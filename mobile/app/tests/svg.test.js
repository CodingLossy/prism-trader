const { test } = require('node:test');
const assert = require('node:assert/strict');

test('SVG stylesheet selects only the intended chart line', () => {
  // Bypass the native renderer while exercising the actual SVG selector adapter.
  const entry = require.resolve('react-native-svg');
  const original = require.cache[entry];
  require.cache[entry] = { loaded: true, exports: { camelCase: name => name } };
  try {
    const { inlineStyles } = require('react-native-svg/lib/commonjs/css/css');
    const root = { tag: 'svg', props: {}, children: [] };
    const line = { tag: 'polyline', props: { id: 'strategy' }, children: [], parent: root };
    const other = { tag: 'polyline', props: { id: 'benchmark' }, children: [], parent: root };
    root.children.push({ tag: 'style', props: {}, parent: root,
      children: ['polyline#strategy { stroke: red; }'] }, line, other);
    inlineStyles(root);
    assert.equal(line.props.style.stroke, 'red');
    assert.equal(other.props.style?.stroke, undefined);
  } finally {
    if (original) require.cache[entry] = original;
    else delete require.cache[entry];
  }
});
