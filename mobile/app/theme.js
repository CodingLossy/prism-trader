const light = {
  paper:'#f6f6ef', surface:'#ffffff', ink:'#102e32', muted:'#466562',
  green:'#007563', red:'#ac4330', benchmark:'#77539a', divider:'#d2dcd5',
  control:'#d9eee2', track:'#d6e1dc', border:'#597572', selection:'#b7e5d6',
  plot:'#edf1e9', outer:'#d3e7da', inner:'#8ccbb4', median:'#005c50',
};
const dark = {
  paper:'#0c191b', surface:'#15282b', ink:'#edf7f4', muted:'#b3ccc6',
  green:'#73e5b1', red:'#ff9984', benchmark:'#d7afff', divider:'#375254',
  control:'#203e39', track:'#395753', border:'#91ada7', selection:'#365f56',
  plot:'#122528', outer:'#234339', inner:'#306655', median:'#a7ffda',
};
function fieldProps(colors) {
  return {
    placeholderTextColor: colors.muted, cursorColor: colors.green,
    selectionColor: colors.selection, underlineColorAndroid: 'transparent',
  };
}
module.exports = {light, dark, fieldProps};
