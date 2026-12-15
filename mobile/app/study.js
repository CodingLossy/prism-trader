const levels = ['p10', 'p25', 'p50', 'p75', 'p90'];
const events = ['tp_first', 'sl_first', 'timeout', 'ambiguous'];
const symbol = /^[A-Z0-9][A-Z0-9.-]{0,21}\.(US|HK)$/;
const count = n => Number.isSafeInteger(n) && n >= 0;
const numeric = n => Number.isFinite(n) && Math.abs(n) < 1e6;
const object = value => value && typeof value === 'object' && !Array.isArray(value);
function check(ok) { if (!ok) throw Error('snapshot'); }

function validateStudy(study, generated) {
  check(study?.schema === 'prism.study.v1');
  check(typeof study.at === 'string' && typeof study.expires_at === 'string');
  const at = Date.parse(study.at), until = Date.parse(study.expires_at);
  check(at <= generated && until > at && until-at <= 36*3600000);
  check(object(study.stocks) && object(study.radar) && object(study.risk));
  if (study.daily != null) {
    const d = study.daily;
    check(d.frequency === '1d' && ['csv','parquet','duckdb'].includes(d.kind));
    check(typeof d.source === 'string' && /^[A-Za-z0-9][A-Za-z0-9_.-]{0,47}$/.test(d.source));
    check(['ratio','forward'].includes(d.adjust));
    const sections = [study.radar, study.risk, study.journal,
      ...Object.values(study.stocks).flatMap(stock => [stock.analog, stock.events])];
    for (const section of sections) {
      const meta = section?.daily;
      if (meta == null) continue;
      check(['frequency','kind','source','adjust'].every(key => meta[key] === d[key]));
      if (meta.requested != null) {
        check(count(meta.requested) && count(meta.available) && meta.available <= meta.requested);
        check(count(meta.missing_vs_market_union));
      }
    }
  }
  const names = Object.keys(study.stocks);
  check(names.length >= 1 && names.length <= 6 && names.every(k => symbol.test(k)));
  for (const {analog, events: news} of Object.values(study.stocks)) {
    check(object(analog) && object(news));
    if (analog.status === 'ok') {
      check(numeric(analog.take) && numeric(analog.stop) && count(analog.validation?.periods));
      for (const group of [analog.baseline, analog.analogs]) {
        check(count(group?.n) && group.n > 0);
        let prev;
        for (const key of levels) {
          const row = group.fan?.[key];
          check(Array.isArray(row) && row.length === 20 &&
            row.every((n,i) => numeric(n) && (!prev || n >= prev[i])));
          prev = row;
        }
        check(events.every(k => count(group.events?.[k]?.count)));
        check(events.reduce((sum,k) => sum + group.events[k].count, 0) === group.n);
      }
      check(Array.isArray(analog.cases) && analog.cases.length <= 15 &&
        analog.cases.every(c => typeof c.signal === 'string' && events.includes(c.event) && numeric(c.change)));
    }
    if (news.status === 'available') {
      check(news.source === 'archive_first_seen' ||
        (news.source === 'sec_accepted_retrospective' && ['10-Q','10-K','8-K'].includes(news.form)));
      check(object(news.groups) && Object.keys(news.groups).length <= 12);
      for (const g of Object.values(news.groups)) {
        for (const h of [1,5,20]) {
          const w = g?.windows?.[h];
          check(count(w?.n));
          if (w.status === 'available') check(w.n >= 5 && numeric(w.mean_car) && numeric(w.mean_market_adjusted));
        }
      }
    }
  }
  for (const key of ['US','HK']) {
    const r = study.radar[key];
    if (!['ok','partial'].includes(r?.status)) continue;
    check(numeric(r.return20) && numeric(r.volatility20) && count(r.breadth?.total) &&
      count(r.breadth.usable) && r.breadth.usable <= r.breadth.total);
  }
  const p = study.risk;
  if (p.status === 'ok') {
    check(numeric(p.volatility) && numeric(p.daily_loss?.cvar95) && numeric(p.daily_loss.var95));
    check(object(p.contribution) && Object.keys(p.contribution).length <= 100 &&
      Object.entries(p.contribution).every(([name,n]) => symbol.test(name) && numeric(n)));
  }
  const j = study.journal;
  if (j != null) {
    check(count(j.total) && j.total <= 200 && count(j.reviewed) && j.reviewed <= j.total);
    check(Array.isArray(j.due20) && j.due20.length <= j.total-j.reviewed &&
      j.due20.every(n => count(n) && n > 0 && n <= j.total));
    check(object(j.markets) && ['支持','反驳','证据不足'].every(k => count(j.outcomes?.[k])));
  }
}

function usable(study, now) {
  return study?.schema === 'prism.study.v1' && Date.parse(study.expires_at) > now;
}

function chart(fan) {
  const min = Math.min(0, ...fan.p10), max = Math.max(0, ...fan.p90);
  const y = value => max === min ? 80 : 10 + 140*(max-value)/(max-min);
  const line = key => [0, ...fan[key]].map((v,i) => (i*15) + ',' + y(v).toFixed(2));
  const band = (a,b) => [...line(a), ...line(b).reverse()].join(' ');
  return {outer: band('p10','p90'), inner: band('p25','p75'), median: line('p50').join(' '),
    zero: y(0), min, max};
}

// Synthetic fixtures are constructed only by the existing demo data source.
function demoStudy(at, expires_at) {
  const session = at.slice(0,10);
  function distribution(counts, scale) {
    const fan = Object.fromEntries(levels.map((key, j) => [key, Array.from({length:20}, (_, i) =>
      .0006*(i+1) + .004*Math.sin(i*.65) + (j-2)*scale*Math.sqrt(i+1))]));
    return {n: counts.reduce((a,b) => a+b), fan,
      events: Object.fromEntries(events.map((key,i) => [key, {count: counts[i]}]))};
  }
  const analog = {status:'ok', session, take:.05, stop:.05,
    baseline:distribution([31,26,17,1],.012), analogs:distribution([7,5,3,0],.009),
    validation:{periods:42, baseline:{brier:.61,coverage80:32/42}, analogs:{brier:.65,coverage80:29/42}},
    cases:[{signal:'2024-02-01',event:'tp_first',change:.064},{signal:'2023-08-03',event:'sl_first',change:-.028}]};
  const windows = Object.fromEntries([1,5].map(h => [h, {status:'available', n:24-h,
    mean_car:.002*Math.sqrt(h), mean_market_adjusted:.001*Math.sqrt(h)}]));
  windows[20] = {status:'insufficient', n:4};
  const market = (trend, move, advancing) => ({status:'ok',session,trend,return20:move,
    volatility20:.18,volatility_percentile:.63,drawdown60:-.05,
    breadth:{status:'ok',total:20,usable:20,advancing20:advancing,above_ma20:.55}});
  return {schema:'prism.study.v1',at,expires_at,
    radar:{US:market('up',.028,.65),HK:market('mixed',-.012,.4)},
    stocks:{'ORBIT.US':{analog,events:{status:'available',source:'archive_first_seen',last_session:session,
      groups:{'产品/合作':{windows}}}}, 'BAY.US':{analog:{status:'unavailable'},events:{status:'insufficient'}}},
    risk:{status:'ok',session,source:'example',market:'US',usable:252,volatility:.16,
      daily_loss:{var95:.018,cvar95:.027,worst:.042},contribution:{'ORBIT.US':.62,'BAY.US':.38}},
    journal:{total:8,reviewed:5,outcomes:{支持:2,反驳:1,证据不足:2},due20:[2,6],markets:{}}};
}

module.exports = { events, chart, demoStudy, usable, validateStudy };
