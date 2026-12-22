/* Desk radar practice: tests for static/practice-engine.js (run by tests/test_practice.py EngineInNode, or by hand:
   node tests/practice_engine_test.cjs fixtures.json). Plain Node, no packages. Money is in paise. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const E = require(path.join(__dirname, '..', 'india_terminal', 'static', 'practice-engine.js'));

const fx = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const FEES = fx.fees;
const T = (h, m, s = 0) => Date.UTC(2026, 8, 1, h, m, s) / 1000 - 19800;      // 1 Sep 2026, IST
const SS = {open: T(9, 15), entry_end: T(15, 10), trade_end: T(15, 15), close: T(15, 30)};
const SLIP = 3;
const ctx = (clock, ref, unlocked = ['AAA', 'BBB']) => ({clock, session: SS, unlocked, ref, fees: FEES, slipBps: SLIP});
const fresh = () => { const s = E.newDay('2026-09-01', 250000); s.started = true; s.clock = SS.open; return s; };
const bar = (t, o, c = o) => [t, o, Math.max(o, c) + 0.1, Math.min(o, c) - 0.1, c, 1000];

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test('charges match market.charges_inr to the paisa', () => {
  for (const [side, p, q, want] of fx.charges) assert.equal(E.charges(FEES, side, p, q), want, `${side} ${q} @ ${p / 100}`);
});

test('slippage moves the price against the trader in whole paise', () => {
  assert.equal(E.slipped(10000, 'BUY', 3), 10003);
  assert.equal(E.slipped(10000, 'SELL', 3), 9997);
  assert.equal(E.slipped(14530, 'BUY', 3), 14535);        // 145.3436 -> up to 145.35
  assert.equal(E.slipped(14530, 'SELL', 3), 14525);       // 145.2564 -> down to 145.25
});

test('long: buy then sell, cash and P&L exact', () => {
  const s = fresh();
  assert.ok(E.place(s, {symbol: 'AAA', action: 'BUY', qty: 100}, ctx(T(10, 3, 20), 10000)).ok);
  const bars = {AAA: [bar(T(10, 3), 99.5, 100), bar(T(10, 4), 100.5, 101), [T(10, 5), 101.2]]};
  E.fillPending(s, bars, ctx(T(10, 5, 30)));
  const buy = s.orders[0];
  assert.equal(buy.status, 'FILLED');
  assert.equal(buy.filled, T(10, 4), 'fills at the first candle starting after the click');
  assert.equal(buy.base, 10050);
  assert.equal(buy.price, E.slipped(10050, 'BUY', SLIP));
  const buyFee = E.charges(FEES, 'BUY', buy.price, 100);
  assert.equal(s.cash, 25000000 - buy.price * 100 - buyFee);
  assert.ok(E.place(s, {symbol: 'AAA', action: 'SELL', qty: 100}, ctx(T(10, 5, 40), 10120)).ok);
  E.fillPending(s, {AAA: [bar(T(10, 6), 102, 102.4), [T(10, 7), 102.5]]}, ctx(T(10, 7, 1)));
  const sell = s.orders[1];
  assert.equal(sell.status, 'FILLED');
  const sellFee = E.charges(FEES, 'SELL', sell.price, 100);
  assert.equal(sell.gross, (sell.price - buy.price) * 100);
  assert.equal(sell.net, sell.gross - buyFee - sellFee);
  assert.deepEqual(s.positions, {});
  assert.equal(s.cash, 25000000 + sell.net);
  const sm = E.summary(s, {});
  assert.equal(sm.net, sell.net);
  assert.equal(sm.realized, sell.gross);
  assert.equal(sm.fees, buyFee + sellFee);
});

test('short: sell short then buy back, profit when the price falls', () => {
  const s = fresh();
  assert.ok(E.place(s, {symbol: 'BBB', action: 'SHORT', qty: 40}, ctx(T(11, 0), 5000)).ok);
  E.fillPending(s, {BBB: [[T(11, 0), 50]]}, ctx(T(11, 0, 1)));
  const sh = s.orders[0];
  assert.equal(sh.price, E.slipped(5000, 'SELL', SLIP));
  assert.equal(s.positions.BBB.side, 'SHORT');
  assert.equal(E.summary(s, {BBB: 5000}).reserved, sh.price * 40, 'a short blocks its full value');
  assert.ok(E.place(s, {symbol: 'BBB', action: 'COVER', qty: 40}, ctx(T(11, 20), 4800)).ok);
  E.fillPending(s, {BBB: [[T(11, 30), 48]]}, ctx(T(11, 30, 5)));
  const cv = s.orders[1];
  assert.equal(cv.price, E.slipped(4800, 'BUY', SLIP));
  assert.equal(cv.gross, (sh.price - cv.price) * 40);
  assert.ok(cv.gross > 0);
  assert.equal(s.cash, 25000000 + cv.net);
  assert.deepEqual(s.positions, {});
});

test('short loses when the price rises', () => {
  const s = fresh();
  E.place(s, {symbol: 'AAA', action: 'SHORT', qty: 10}, ctx(T(10, 0), 10000));
  E.fillPending(s, {AAA: [[T(10, 0), 100]]}, ctx(T(10, 0, 1)));
  E.place(s, {symbol: 'AAA', action: 'COVER', qty: 10}, ctx(T(10, 1), 11000));
  E.fillPending(s, {AAA: [[T(10, 2), 110]]}, ctx(T(10, 2, 1)));
  assert.ok(s.orders[1].gross < 0);
  assert.equal(E.summary(s, {}).net, s.orders[1].net);
});

test('partial exits keep the average cost and add up', () => {
  const s = fresh();
  E.place(s, {symbol: 'AAA', action: 'BUY', qty: 100}, ctx(T(10, 0), 10000));
  E.fillPending(s, {AAA: [[T(10, 0), 100]]}, ctx(T(10, 0, 1)));
  E.place(s, {symbol: 'AAA', action: 'BUY', qty: 50}, ctx(T(10, 1), 10200));
  E.fillPending(s, {AAA: [[T(10, 2), 102]]}, ctx(T(10, 2, 1)));
  const p = s.positions.AAA;
  assert.equal(p.qty, 150);
  assert.equal(p.cost, s.orders[0].price * 100 + s.orders[1].price * 50);
  E.place(s, {symbol: 'AAA', action: 'SELL', qty: 30}, ctx(T(10, 3), 10300));
  E.fillPending(s, {AAA: [[T(10, 4), 103]]}, ctx(T(10, 4, 1)));
  assert.equal(s.positions.AAA.qty, 120);
  const r = E.place(s, {symbol: 'AAA', action: 'SELL', qty: 121}, ctx(T(10, 5), 10300));
  assert.equal(r.ok, false);
  assert.match(r.error, /at most 120/);
  E.place(s, {symbol: 'AAA', action: 'SELL', qty: 120}, ctx(T(10, 5), 10300));
  E.fillPending(s, {AAA: [[T(10, 6), 104]]}, ctx(T(10, 6, 1)));
  assert.deepEqual(s.positions, {});
  const nets = s.orders.filter(o => o.net != null).reduce((a, o) => a + o.net, 0);
  assert.equal(s.cash - s.start, nets, 'the exits\' net P&L adds up to the cash change');
  assert.equal(E.summary(s, {}).net, nets);
});

test('invalid quantities, missing positions and wrong directions are refused', () => {
  const s = fresh();
  for (const qty of [0, -5, 1.5, NaN, 'ten', 2000000]) assert.equal(E.place(s, {symbol: 'AAA', action: 'BUY', qty}, ctx(T(10, 0), 10000)).ok, false, String(qty));
  assert.match(E.place(s, {symbol: 'AAA', action: 'SELL', qty: 1}, ctx(T(10, 0), 10000)).error, /hold no AAA/);
  assert.match(E.place(s, {symbol: 'AAA', action: 'COVER', qty: 1}, ctx(T(10, 0), 10000)).error, /no AAA short/);
  assert.match(E.place(s, {symbol: 'ZZZ', action: 'BUY', qty: 1}, ctx(T(10, 0), 10000)).error, /no radar alert/);
  assert.equal(E.place(s, {symbol: 'AAA', action: 'HOLD', qty: 1}, ctx(T(10, 0), 10000)).ok, false);
  E.place(s, {symbol: 'AAA', action: 'BUY', qty: 10}, ctx(T(10, 0), 10000));
  assert.match(E.place(s, {symbol: 'AAA', action: 'BUY', qty: 10}, ctx(T(10, 0, 5), 10000)).error, /still waiting/);
  E.fillPending(s, {AAA: [[T(10, 0), 100]]}, ctx(T(10, 0, 9)));
  assert.match(E.place(s, {symbol: 'AAA', action: 'SHORT', qty: 10}, ctx(T(10, 1), 10000)).error, /Close that position first/);
  const idle = E.newDay('2026-09-02', 250000);
  idle.clock = SS.open;
  assert.match(E.place(idle, {symbol: 'AAA', action: 'BUY', qty: 1}, ctx(T(10, 0), 10000)).error, /Start/);
});

test('capital: orders beyond the free cash are refused, Max fits, pending orders block cash', () => {
  const s = fresh();
  const r = E.place(s, {symbol: 'AAA', action: 'BUY', qty: 2500}, ctx(T(10, 0), 10000));     // ~₹2,52,500 with the buffer
  assert.equal(r.ok, false);
  assert.match(r.error, /Not enough practice cash/);
  const max = E.maxQty(s, 10000, 'BUY', FEES, SLIP);
  assert.ok(max > 2400 && max < 2500, String(max));
  assert.ok(E.place(s, {symbol: 'AAA', action: 'BUY', qty: max}, ctx(T(10, 0), 10000)).ok);
  const sm = E.summary(s, {});
  assert.ok(sm.available >= 0 && sm.reserved > 0 && sm.available + sm.reserved === s.cash);
  assert.match(E.place(s, {symbol: 'BBB', action: 'SHORT', qty: 100}, ctx(T(10, 0, 1), 5000)).error, /Not enough practice cash/);
});

test('a gap at the fill beyond the free cash rejects the entry', () => {
  const s = fresh();
  const q = E.maxQty(s, 10000, 'BUY', FEES, SLIP);
  E.place(s, {symbol: 'AAA', action: 'BUY', qty: q}, ctx(T(10, 0), 10000));
  E.fillPending(s, {AAA: [[T(10, 1), 103]]}, ctx(T(10, 1, 1)));              // opens 3 % higher
  assert.equal(s.orders[0].status, 'REJECTED');
  assert.equal(s.cash, s.start);
  assert.equal(E.summary(s, {}).reserved, 0);
});

test('fills use only candles revealed before the clock', () => {
  const s = fresh();
  E.place(s, {symbol: 'AAA', action: 'BUY', qty: 5}, ctx(T(10, 3, 20), 10000));
  E.fillPending(s, {AAA: [bar(T(10, 3), 100), [T(10, 4), 101]]}, ctx(T(10, 4)));  // 10:04 has not started before 10:04:00
  assert.equal(s.orders[0].status, 'PENDING');
  E.fillPending(s, {AAA: [bar(T(10, 3), 100), [T(10, 4), 101]]}, ctx(T(10, 4, 1)));
  assert.equal(s.orders[0].filled, T(10, 4));
  const b = fresh();
  E.place(b, {symbol: 'AAA', action: 'BUY', qty: 5}, ctx(T(10, 4), 10000));       // placed exactly at a minute's start
  E.fillPending(b, {AAA: [bar(T(10, 3), 100), [T(10, 4), 101]]}, ctx(T(10, 4, 1)));
  assert.equal(b.orders[0].filled, T(10, 4));
  assert.equal(b.orders[0].base, 10100);
});

test('trading hours: no entries after 15:10, nothing after 15:15, nothing before the open', () => {
  const s = fresh();
  assert.match(E.place(s, {symbol: 'AAA', action: 'BUY', qty: 1}, ctx(T(9, 14), 10000)).error, /not open/);
  E.place(s, {symbol: 'AAA', action: 'BUY', qty: 10}, ctx(T(15, 0), 10000));
  E.fillPending(s, {AAA: [[T(15, 1), 100]]}, ctx(T(15, 1, 1)));
  assert.match(E.place(s, {symbol: 'BBB', action: 'BUY', qty: 1}, ctx(T(15, 10), 5000)).error, /No new positions after 15:10/);
  assert.ok(E.place(s, {symbol: 'AAA', action: 'SELL', qty: 4}, ctx(T(15, 12), 10000)).ok, 'exits stay open until 15:15');
  assert.match(E.place(s, {symbol: 'AAA', action: 'SELL', qty: 1}, ctx(T(15, 15), 10000)).error, /ended/);
});

test('15:15 square-off closes everything at the last close, cancels waiting orders, marks them', () => {
  const s = fresh();
  E.place(s, {symbol: 'AAA', action: 'BUY', qty: 10}, ctx(T(14, 0), 10000));
  E.place(s, {symbol: 'BBB', action: 'SHORT', qty: 20}, ctx(T(14, 0), 5000));
  E.fillPending(s, {AAA: [[T(14, 1), 100]], BBB: [[T(14, 15), 50]]}, ctx(T(14, 15, 1)));
  E.place(s, {symbol: 'AAA', action: 'SELL', qty: 5}, ctx(T(15, 14, 30), 10100));
  E.fillPending(s, {AAA: [[T(15, 15), 99]]}, ctx(T(15, 15, 30)));             // the 15:15 candle is after the market's end
  assert.equal(s.orders[2].status, 'PENDING');
  const forced = E.settle(s, {AAA: 10200, BBB: 4900}, ctx(T(15, 15)));
  assert.equal(s.orders[2].status, 'CANCELLED');
  assert.equal(forced.length, 2);
  for (const o of forced) {
    assert.equal(o.status, 'FILLED');
    assert.equal(o.forced, true);
    assert.equal(o.filled, SS.trade_end);
    assert.match(o.exit, /Simulator square-off/);
  }
  assert.equal(forced[0].price, E.slipped(10200, 'SELL', SLIP));
  assert.equal(forced[1].price, E.slipped(4900, 'BUY', SLIP));
  assert.deepEqual(s.positions, {});
  assert.equal(E.settle(s, {}, ctx(T(15, 16))).length, 0, 'settles once');
  assert.match(E.place(s, {symbol: 'AAA', action: 'BUY', qty: 1}, ctx(T(15, 20), 10000)).error, /ended/);
  assert.equal(E.summary(s, {}).net, s.cash - s.start);
});

test('replay data checks catch future candles, early companies and bad alerts', () => {
  const good = {day: '2026-09-01', open: SS.open, entry_end: SS.entry_end, trade_end: SS.trade_end, close: SS.close, until: T(10, 0, 30),
    stocks: [{symbol: 'AAA', interval: 60, unlocked_at: T(10, 0), full: true, bars: [bar(T(9, 58), 100), bar(T(9, 59), 100)], forming: [T(10, 0), 100.2]}],
    alerts: [{symbol: 'AAA', at: T(10, 0), kind: 'shock'}], others: [], others_total: 0};
  assert.deepEqual(E.checkChunk(good, null), []);
  const bad = mutate => { const c = JSON.parse(JSON.stringify(good)); mutate(c); return E.checkChunk(c, null); };
  assert.ok(bad(c => c.stocks[0].bars.push(bar(T(10, 0), 100))).length, 'a candle that has not closed');
  assert.ok(bad(c => { c.stocks[0].unlocked_at = T(10, 15); }).length, 'a company before its alert');
  assert.ok(bad(c => { c.alerts[0].at = T(10, 15); }).length, 'an alert after the clock');
  assert.ok(bad(c => { c.alerts[0].at = T(9, 50); }).length, 'an alert off the 15-minute grid');
  assert.ok(bad(c => { c.stocks[0].bars[0][3] = 200; }).length, 'low above high');
  assert.ok(bad(c => { c.stocks[0].forming = [T(10, 1), 100]; }).length, 'a forming candle from the future');
  assert.ok(bad(c => { c.until = T(16, 0); }).length, 'a clock past the close');
  assert.ok(E.checkChunk({...good, until: T(9, 30)}, {day: '2026-09-01', until: T(10, 0)}).length, 'going back in time');
  assert.deepEqual(E.checkChunk(null, null), ['The replay data is malformed.']);
});

test('merging answers appends new candles once and replaces a full history', () => {
  const c1 = {day: 'd', open: 0, entry_end: 1, trade_end: 2, close: 3, until: 120,
    stocks: [{symbol: 'AAA', interval: 60, full: true, bars: [[0, 1, 1, 1, 1, 1], [60, 1, 1, 1, 1, 1]], forming: null}],
    alerts: [{symbol: 'AAA', at: 900, kind: 'shock'}], others: [{symbol: 'X', at: 900}], others_total: 1};
  let v = E.merge(null, c1);
  v = E.merge(v, {...c1, until: 180, stocks: [{...c1.stocks[0], full: false, bars: [[60, 1, 1, 1, 1, 1], [120, 1, 1, 1, 1, 1]], forming: [180, 2]}]});
  assert.deepEqual(v.stocks.AAA.bars.map(b => b[0]), [0, 60, 120]);
  assert.equal(v.alerts.length, 1);
  assert.equal(v.others.length, 1);
  assert.equal(E.lastPrice(v.stocks.AAA), 200);
  assert.equal(E.closeBy(v.stocks.AAA, 120), 100);
});

test('5-minute candles are built only from closed minutes', () => {
  const m = [0, 1, 2, 3, 4, 5, 6].map(i => [i * 60, 10 + i, 11 + i, 9 + i, 10.5 + i, 100]);
  const five = E.resample(m, 300, 0);
  assert.deepEqual(five.map(b => b[0]), [0, 300]);
  assert.deepEqual(five[0], [0, 10, 15, 9, 14.5, 500]);
  assert.deepEqual(five[1], [300, 15, 17, 14, 16.5, 200]);
});

test('saving: a round trip keeps every day apart; damaged entries are set aside', () => {
  const a = fresh(); E.place(a, {symbol: 'AAA', action: 'BUY', qty: 3}, ctx(T(10, 0), 10000));
  const b = E.newDay('2026-09-02', 250000);
  const text = JSON.stringify({v: E.VERSION, current: '2026-09-02', days: {'2026-09-01': a, '2026-09-02': b, '2026-09-03': {v: 1, day: 'x'}}});
  const {store, dropped} = E.load(text);
  assert.equal(dropped, 1);
  assert.deepEqual(Object.keys(store.days), ['2026-09-01', '2026-09-02']);
  assert.deepEqual(store.days['2026-09-01'], JSON.parse(JSON.stringify(a)));
  assert.equal(store.days['2026-09-02'].orders.length, 0, 'days are independent');
  assert.equal(store.current, '2026-09-02');
  assert.deepEqual(E.load('{not json').store.days, {});
  assert.deepEqual(E.load(null).store.days, {});
});

test('CSV export: one row per order, IST times, rupees, quoted notes', () => {
  const s = fresh();
  E.place(s, {symbol: 'AAA', action: 'BUY', qty: 10}, ctx(T(10, 3, 20), 10000));
  E.fillPending(s, {AAA: [[T(10, 4), 100.5]]}, ctx(T(10, 4, 1)));
  E.place(s, {symbol: 'AAA', action: 'SELL', qty: 4}, ctx(T(10, 5), 10100));
  E.cancel(s, 2, 'Cancelled, "by" you');
  const csv = E.toCSV([s]).trim().split('\n');
  assert.equal(csv.length, 3);
  assert.match(csv[0], /^day,order,symbol,action,quantity,placed_ist,status,filled_ist/);
  assert.match(csv[1], /^2026-09-01,1,AAA,Buy,10,10:03:20,FILLED,10:04:00,100\.50,100\.54,/);
  assert.match(csv[2], /CANCELLED/);
  assert.match(csv[2], /"Cancelled, ""by"" you"$/);
});

test('session phases', () => {
  assert.equal(E.phase(null, SS), 'before');
  assert.equal(E.phase(T(9, 15), SS), 'open');
  assert.equal(E.phase(T(15, 10), SS), 'exits-only');
  assert.equal(E.phase(T(15, 15), SS), 'auction');
  assert.equal(E.phase(T(15, 30), SS), 'over');
});

let failed = 0;
for (const [name, fn] of tests) {
  try { fn(); console.log('ok  ', name); }
  catch (e) { failed += 1; console.log('FAIL', name, '\n     ', e.message); }
}
console.log(failed ? `${failed} of ${tests.length} failed` : `all passed (${tests.length})`);
process.exit(failed ? 1 : 0);
