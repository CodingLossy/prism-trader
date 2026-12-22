// Each connection owns its own in-memory history. Only validated full snapshots enter.
function advanceSession(auth, data, now) {
  const current = auth.snapshots?.[0];
  const at = Date.parse(data.generated);
  if (!Number.isFinite(at) || (current && at < Date.parse(current.data.generated))) {
    throw Error('rollback');
  }
  const older = auth.snapshots?.find(item => Date.parse(item.data.generated) < at);
  const snapshots = [{data, received:now}];
  if (older) snapshots.push(older);
  return {...auth, snapshots, feedback:auth.feedback || new Map(),
    syncedAt:now, retryAt:null, retryDelay:0};
}

function eventKey(row) {
  return JSON.stringify([row.at || null, row.text, row.explanation || null]);
}

function mark(feedback, row, label) {
  const key = eventKey(row);
  const old = feedback.get(key);
  feedback.delete(key);
  if (label !== old) feedback.set(key,label);
  if (feedback.size > 100) feedback.delete(feedback.keys().next().value);
}

function syncHistory(snapshots) {
  const {syncReceipt} = require('./bridge');
  return snapshots.slice(0,2).map(({data,received}) =>
    ({generated:data.generated,received,receipt:syncReceipt(data)}));
}

module.exports = {syncHistory, advanceSession, eventKey, mark};
