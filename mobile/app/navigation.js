// The numeric destinations are also used by the connection and offline import flows.
const destinations = [
  {route:0, label:'今日', path:'M4 5h16v16H4z M8 3v4 M16 3v4 M4 10h16 M8 15l3 3 5-5'},
  {route:1, label:'市场', path:'M3 3v17h18 M6 15l5-6 4 3 6-7 M16 5h5v5'},
  {route:'strategy', label:'策略', path:'M4 6h10m4 0h2 M4 12h3m4 0h9 M4 18h9m4 0h3 M14 4h4v4h-4z M7 10h4v4H7z M13 16h4v4h-4z'},
  {route:'study', label:'研究', path:'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0 M15 15l6 6 M7 11l2-2 2 2 2-3'},
  {route:2, label:'资产', path:'M20 8H5a2 2 0 0 1 0-4h13v4 M3 6v12a2 2 0 0 0 2 2h15v-4 M21 12h-5a2 2 0 0 0 0 4h5z M20 8v4'},
];
function activeRoute(route) {
  if (route === 'history') return 0;
  if (route === 'watch') return 1;
  if (route === 'assistant' || route === 'journal') return 'study';
  return destinations.some(d => d.route === route) ? route : null;
}
module.exports = {destinations, activeRoute};
