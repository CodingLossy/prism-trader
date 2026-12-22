const {test} = require('node:test');
const assert = require('node:assert/strict');
const {todayBrief} = require('../today');
const now=Date.parse('2026-01-05T12:00:00Z');
const at=offset=>new Date(now+offset).toISOString();
const stock=(symbol,change_pct,age=0)=>({symbol,change_pct,quote_at:at(-age),price:10,expires_at:at(900000)});
const snapshot=(...stocks)=>({watch:{status:'ok',stocks,expires_at:at(900000)}});
const book={watch:['700.HK','A.US','B.US','C.US'],positions:[{symbol:'00700.HK'}]};

test('brief deduplicates, uses personal relevance, ranks by absolute change and caps items',()=>{
  const data=snapshot(stock('700.HK',-9),stock('A.US',3),stock('B.US',4),stock('C.US',2),stock('D.US',20));
  const rows=todayBrief(data,book,now,false);
  assert.deepEqual(rows.map(r=>r.symbol),['700.HK','B.US','A.US']);
  assert.match(rows[0].text,/你的持仓.*下跌9.00%/);
  assert.deepEqual(todayBrief(data,{watch:[],positions:[]},now,false),[]);
});

test('expired, future or missing quotes never imply a quiet market',()=>{
  const data=snapshot(stock('700.HK',5,900000),stock('A.US',-5,-1),stock('B.US',null),stock('C.US',2));
  const rows=todayBrief(data,book,now,false);
  assert.match(rows[0].text,/2 只缺有效报价，1 只缺涨跌幅/);
  assert.equal(rows[1].symbol,'C.US');
  assert.match(todayBrief(data,book,now+900000,false)[0].text,/4 只缺有效报价/);
  assert.match(todayBrief(snapshot(stock('A.US',1)),{positions:[],watch:['A.US']},now,false)[0].text,/未达到/);
});

test('offline simulation identifies historical fills and paired quotes identify the strategy',()=>{
  const account={id:'H111',positions:[{symbol:'A.US'}],fills:[
    {symbol:'B.US',date:'2024-02-02',side:'BUY',quantity:2},
    {symbol:'A.US',date:'2024-03-02',side:'SELL',quantity:1}]};
  const empty={positions:[],watch:[]};
  const rows=todayBrief({...snapshot(),local_paper:[account]},empty,now,true);
  assert.match(rows[0].text,/离线/);
  assert.match(rows[1].text,/历史模拟.*2024-03-02.*卖出/);
  const online=todayBrief({...snapshot(stock('A.US',4)),paired_paper:[account]},empty,now,false);
  assert.match(online[0].text,/H111 模拟持仓/);
});
