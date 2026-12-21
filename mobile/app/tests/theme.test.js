const {test} = require('node:test');
const assert = require('node:assert/strict');
const {light, dark, fieldProps} = require('../theme');

function luminance(hex) {
  const [r,g,b] = hex.slice(1).match(/../g).map(v => parseInt(v,16)/255)
    .map(v => v <= 0.04045 ? v/12.92 : ((v+0.055)/1.055)**2.4);
  return 0.2126*r + 0.7152*g + 0.0722*b;
}
function contrast(a,b,min) {
  const x = luminance(a)+0.05, y = luminance(b)+0.05;
  assert.ok(Math.max(x/y,y/x) >= min, a+' against '+b);
}
test('native appearance follows the device', () => {
  assert.equal(require('../app.json').expo.userInterfaceStyle, 'automatic');
  assert.ok(require('../package.json').dependencies['expo-system-ui']);
});
for (const [mode,c] of Object.entries({light,dark})) {
  test(mode+' text, fields and chart contrast', () => {
    const props = fieldProps(c);
    for (const bg of [c.paper,c.surface]) {
      for (const color of [c.ink,props.placeholderTextColor,c.green,c.red,c.benchmark])
        contrast(color,bg,4.5);
      contrast(c.border,bg,3);
    }
    contrast(props.cursorColor,c.surface,3);
    contrast(c.ink,c.selection,4.5);
    contrast(c.ink,c.control,4.5);
    contrast(c.median,c.inner,3);
  });
}
