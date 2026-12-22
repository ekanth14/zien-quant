/* Avyakta Desk · radar practice engine. Pure functions: no page, no network, no order routes. The Desk
   (practice.js) and the tests (tests/practice_engine_test.cjs) share this file. Money is kept in whole paise.

   Fill model (also shown on the page): a market order fills at the open of the first candle that starts at or after
   the moment it was placed, moved SLIP bp against you (no historical bid / ask exists for these days), and pays the
   app's MIS charges (market.charges_inr). Positions block their full order value (no leverage). At the end of
   continuous trading (15:15) anything still open is squared off at the last close before it. */
(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.PracticeEngine = api;
}(typeof self !== 'undefined' ? self : this, function () {
'use strict';
const VERSION = 1;
const SCALE = 1000000000n;                 // fee rates as whole numbers over 1e9 (config rates have at most 9 decimals)
const RESERVE_BUFFER = 0.01;               // an entry blocks 1 % more than its price now, for the move until it fills
const MAX_QTY = 1000000;
const ACTIONS = {
  BUY:   {side: 'BUY',  opens: 'LONG',   label: 'Buy'},
  SELL:  {side: 'SELL', closes: 'LONG',  label: 'Sell'},
  SHORT: {side: 'SELL', opens: 'SHORT',  label: 'Sell short'},
  COVER: {side: 'BUY',  closes: 'SHORT', label: 'Buy back'},
};

const paise = rupees => Math.round(Number(rupees) * 100);
const inr = p => '₹' + (p / 100).toLocaleString('en-IN', {minimumFractionDigits: 2, maximumFractionDigits: 2});
const rateInt = r => BigInt(Math.round(Number(r) * 1e9));

/** Per-fill MIS charges in paise: the same parts and rounding as market.charges_inr (half up to the paisa). */
function charges(fees, side, pricePaise, qty) {
  if (side !== 'BUY' && side !== 'SELL') throw new Error('Choose BUY or SELL');
  if (!Number.isSafeInteger(qty) || qty < 1 || !Number.isSafeInteger(pricePaise) || pricePaise < 1)
    throw new Error('A positive price and whole-share quantity are required');
  const m = fees.MIS, v = BigInt(pricePaise) * BigInt(qty);            // order value in paise
  let brokerage = v * rateInt(m.brokerage);
  const cap = BigInt(paise(fees.brokerage_cap)) * SCALE;
  if (brokerage > cap) brokerage = cap;
  const stt = v * rateInt(side === 'BUY' ? m.stt_buy : m.stt_sell);
  const exchange = v * rateInt(fees.exchange), sebi = v * rateInt(fees.sebi), ipft = v * rateInt(fees.ipft);
  const stamp = side === 'BUY' ? v * rateInt(m.stamp) : 0n;
  const gst = (brokerage + exchange + sebi + ipft) * rateInt(fees.gst);   // paise x 1e18
  const unit = SCALE * SCALE;
  const total = (brokerage + stt + exchange + sebi + ipft + stamp) * SCALE + gst;
  return Number((total + unit / 2n) / unit);
}

/** A price moved `bps` against the trader, in whole paise: a buyer pays up, a seller receives less. */
function slipped(pricePaise, side, bps) {
  const x = pricePaise * (1 + (side === 'BUY' ? bps : -bps) / 1e4);
  return side === 'BUY' ? Math.ceil(x - 1e-7) : Math.max(1, Math.floor(x + 1e-7));
}

// ------------------------------------------------------------------------------------------------ account
function newDay(day, startRupees) {
  const start = paise(startRupees);
  return {v: VERSION, day, start, cash: start, clock: null, started: false, settled: false, done: false,
          positions: {}, orders: [], seq: 0, realized: 0, fees: 0};
}
const pending = s => s.orders.filter(o => o.status === 'PENDING');
const pendingReserve = s => pending(s).reduce((a, o) => a + o.reserve, 0);

/** Account figures in paise at the given last prices ({symbol: paise}). */
function summary(s, ltp) {
  const blocked = pendingReserve(s);
  let cost = 0, open = 0;
  const rows = Object.values(s.positions).map(p => {
    const px = ltp[p.symbol] ?? Math.round(p.cost / p.qty);
    const unreal = p.side === 'LONG' ? px * p.qty - p.cost : p.cost - px * p.qty;
    cost += p.cost; open += unreal;
    return {...p, ltp: px, avg: p.cost / p.qty, open: unreal};
  });
  const equity = s.cash + cost + open;
  return {available: s.cash - blocked, reserved: cost + blocked, equity, open, realized: s.realized, fees: s.fees,
          net: equity - s.start, positions: rows};
}

/** Largest whole quantity an entry can take with the cash free now (same reserve as place()). */
function maxQty(s, refPaise, action, fees, slipBps) {
  const a = ACTIONS[action];
  if (!a || !a.opens || !(refPaise > 0)) return 0;
  const free = s.cash - pendingReserve(s);
  const px = slipped(Math.ceil(refPaise * (1 + RESERVE_BUFFER)), a.side, slipBps);
  let q = Math.max(0, Math.min(MAX_QTY, Math.floor(free / px)));
  while (q > 0 && q * px + charges(fees, a.side, px, q) > free) q -= 1;
  return q;
}

/** Queue a market order. ctx: {clock, session: {open, entry_end, trade_end, close}, unlocked: [symbols],
    ref: last price in paise, fees, slipBps}. Returns {ok, order} or {ok: false, error}. */
function place(s, req, ctx) {
  const a = ACTIONS[req.action];
  const fail = error => ({ok: false, error});
  if (s.done || s.settled) return fail('Trading has ended for this practice day.');
  if (!s.started) return fail('Press Start to begin the session first.');
  if (!a) return fail('Unknown order type.');
  if (!ctx.unlocked.includes(req.symbol)) return fail('This company has no radar alert yet.');
  const qty = Number(req.qty);
  if (!Number.isSafeInteger(qty) || qty < 1 || qty > MAX_QTY) return fail('Enter a whole number of shares (1 or more).');
  const t = ctx.clock, ss = ctx.session;
  if (t < ss.open) return fail('The market is not open yet.');
  if (t >= ss.trade_end) return fail('Continuous trading has ended for the day.');
  if (pending(s).some(o => o.symbol === req.symbol))
    return fail(`An order for ${req.symbol} is still waiting for the next candle. Cancel it or wait.`);
  const pos = s.positions[req.symbol];
  let reserve = 0;
  if (a.opens) {
    if (t >= ss.entry_end) return fail('No new positions after 15:10. You can still exit until 15:15.');
    if (pos && pos.side !== a.opens)
      return fail(`You are ${pos.side.toLowerCase()} ${req.symbol}. Close that position first.`);
    if (!(ctx.ref > 0)) return fail('No price yet for this company.');
    const px = slipped(Math.ceil(ctx.ref * (1 + RESERVE_BUFFER)), a.side, ctx.slipBps);
    reserve = px * qty + charges(ctx.fees, a.side, px, qty);
    const free = s.cash - pendingReserve(s);
    if (reserve > free)
      return fail(`Not enough practice cash: this order needs about ${inr(reserve)}, ${inr(Math.max(0, free))} is free.`);
  } else {
    if (!pos || pos.side !== a.closes)
      return fail(a.closes === 'LONG' ? `You hold no ${req.symbol} shares to sell.` : `You have no ${req.symbol} short to buy back.`);
    if (qty > pos.qty) return fail(`You can close at most ${pos.qty} shares of ${req.symbol}.`);
  }
  s.seq += 1;
  const order = {id: s.seq, symbol: req.symbol, action: req.action, qty, placed: t, ref: ctx.ref, reserve,
                 status: 'PENDING', filled: null, base: null, price: null, fee: 0, gross: null, net: null,
                 exit: a.closes ? 'Manual exit' : null, note: ''};
  s.orders.push(order);
  return {ok: true, order};
}

function cancel(s, id, note = 'Cancelled by you') {
  const o = s.orders.find(x => x.id === id && x.status === 'PENDING');
  if (!o) return false;
  o.status = 'CANCELLED'; o.reserve = 0; o.note = note;
  return true;
}

function execute(s, o, at, basePaise, ctx) {
  const a = ACTIONS[o.action];
  const price = slipped(basePaise, a.side, ctx.slipBps);
  const fee = charges(ctx.fees, a.side, price, o.qty);
  const value = price * o.qty;
  const pos = s.positions[o.symbol];
  const reject = note => { o.status = 'REJECTED'; o.reserve = 0; o.note = note; return false; };
  if (a.opens) {
    const free = s.cash - (pendingReserve(s) - o.reserve);
    if (value + fee > free) return reject('Not enough practice cash at the fill price.');
    if (pos && pos.side !== a.opens) return reject('An opposite position is open.');
    s.cash -= value + fee;
    if (pos) { pos.qty += o.qty; pos.cost += value; pos.fees += fee; }
    else s.positions[o.symbol] = {symbol: o.symbol, side: a.opens, qty: o.qty, cost: value, fees: fee, opened: at};
  } else {
    if (!pos || pos.side !== a.closes || pos.qty < o.qty) return reject('The position changed before the fill.');
    const whole = o.qty === pos.qty;
    const released = whole ? pos.cost : Math.round(pos.cost * o.qty / pos.qty);
    const entryFees = whole ? pos.fees : Math.round(pos.fees * o.qty / pos.qty);
    const gross = a.closes === 'LONG' ? value - released : released - value;
    s.cash += released + gross - fee;
    pos.qty -= o.qty; pos.cost -= released; pos.fees -= entryFees;
    o.gross = gross; o.net = gross - entryFees - fee;
    s.realized += gross;
    if (pos.qty === 0) delete s.positions[o.symbol];
  }
  s.fees += fee;
  Object.assign(o, {status: 'FILLED', filled: at, base: basePaise, price, fee, reserve: 0});
  return true;
}

/** Fill waiting orders from candles already revealed: bars {symbol: [[t, o, ...], ...]} (closed ones plus the open of
    the candle now forming), all starting before ctx.clock. Returns the orders filled or rejected. */
function fillPending(s, bars, ctx) {
  const done = [];
  for (const o of pending(s)) {
    const next = (bars[o.symbol] || []).find(b => b[0] >= o.placed && b[0] < ctx.session.trade_end && b[0] < ctx.clock);
    if (!next) continue;
    execute(s, o, next[0], paise(next[1]), ctx);
    done.push(o);
  }
  return done;
}

/** End of continuous trading: waiting orders are cancelled and open positions closed at `closes` ({symbol: paise},
    the last close before trade_end), slippage and charges included. Marked as simulator square-offs. */
function settle(s, closes, ctx) {
  if (s.settled) return [];
  for (const o of pending(s)) cancel(s, o.id, 'Not filled before 15:15');
  const out = [];
  for (const p of Object.values(s.positions)) {
    s.seq += 1;
    const o = {id: s.seq, symbol: p.symbol, action: p.side === 'LONG' ? 'SELL' : 'COVER', qty: p.qty,
               placed: ctx.session.trade_end, ref: closes[p.symbol] ?? null, reserve: 0, status: 'PENDING', filled: null,
               base: null, price: null, fee: 0, gross: null, net: null, exit: 'Simulator square-off at 15:15', note: '',
               forced: true};
    s.orders.push(o);
    if (closes[p.symbol] > 0) execute(s, o, ctx.session.trade_end, closes[p.symbol], ctx);
    else { o.status = 'REJECTED'; o.note = 'No price to square off at'; }
    out.push(o);
  }
  s.settled = true;
  return out;
}

// ------------------------------------------------------------------------------------------------ replay data
/** Problems with one /api/practice/replay answer, before anything is shown or traded on (empty list = fine). */
function checkChunk(c, prev) {
  const errs = [];
  if (!c || typeof c !== 'object' || !Array.isArray(c.stocks) || !Array.isArray(c.alerts)) return ['The replay data is malformed.'];
  const intOk = x => Number.isInteger(x);
  if (![c.open, c.entry_end, c.trade_end, c.close, c.until].every(intOk)) return ['The session times are missing.'];
  if (!(c.open < c.entry_end && c.entry_end <= c.trade_end && c.trade_end <= c.close)) errs.push('The session times are out of order.');
  if (c.until < c.open || c.until > c.close) errs.push('The replay time is outside the session.');
  if (prev && (c.day !== prev.day || c.until < prev.until)) errs.push('The replay data went back in time.');
  const syms = new Set();
  for (const st of c.stocks) {
    if (!/^[A-Z0-9&-]{1,24}$/.test(st.symbol || '')) { errs.push('A company symbol is malformed.'); continue; }
    syms.add(st.symbol);
    if (st.interval !== 60 && st.interval !== 900) errs.push(`${st.symbol}: unknown candle length.`);
    if (!(st.unlocked_at <= c.until)) errs.push(`${st.symbol}: shown before its first radar alert.`);
    let last = -Infinity;
    for (const b of st.bars || []) {
      const [t, o, h, l, cl, v] = b;
      if (!intOk(t) || t < c.open || (t - c.open) % st.interval || t + st.interval > c.until || t <= last) {
        errs.push(`${st.symbol}: a candle is out of time order or not yet closed.`); break;
      }
      if (![o, h, l, cl, v].every(Number.isFinite) || !(l > 0 && l <= Math.min(o, cl) && Math.max(o, cl) <= h && v >= 0)) {
        errs.push(`${st.symbol}: a candle has impossible prices.`); break;
      }
      last = t;
    }
    const f = st.forming;
    if (f && !(intOk(f[0]) && f[0] < c.until && f[0] + st.interval > c.until && f[1] > 0 && (f[0] - c.open) % st.interval === 0))
      errs.push(`${st.symbol}: the candle in progress is malformed.`);
  }
  for (const a of c.alerts) {
    if (!syms.has(a.symbol)) errs.push('An alert names a company that is not shown.');
    else if (!intOk(a.at) || a.at > c.until || a.at < c.open + 900 || (a.at - c.open) % 900)
      errs.push(`${a.symbol}: an alert is timed off the radar's 15-minute bars.`);
  }
  return [...new Set(errs)];
}

/** Fold a checked answer into the page's view of the day: {until, stocks: {sym: {...meta, bars, forming}}, alerts,
    others, othersTotal}. */
function merge(view, c) {
  const v = view && view.day === c.day ? view : {day: c.day, until: c.open, stocks: {}, order: [], alerts: [], others: [], othersTotal: 0};
  for (const st of c.stocks) {
    const had = v.stocks[st.symbol];
    if (!had) v.order.push(st.symbol);
    const bars = had && !st.full ? had.bars.concat(st.bars.filter(b => b[0] > (had.bars.length ? had.bars[had.bars.length - 1][0] : -1))) : st.bars;
    v.stocks[st.symbol] = {...st, bars, forming: st.forming};
  }
  const seen = new Set(v.alerts.map(a => `${a.symbol}|${a.at}|${a.kind}`));
  for (const a of c.alerts) if (!seen.has(`${a.symbol}|${a.at}|${a.kind}`)) v.alerts.push(a);
  const seenO = new Set(v.others.map(o => `${o.symbol}|${o.at}`));
  for (const o of c.others || []) if (!seenO.has(`${o.symbol}|${o.at}`)) v.others.push(o);
  v.othersTotal = c.others_total ?? v.others.length;
  v.until = c.until; v.open = c.open; v.entry_end = c.entry_end; v.trade_end = c.trade_end; v.close = c.close;
  return v;
}

/** Last known price in paise: the open of the candle now forming, else the last close. */
function lastPrice(st) {
  if (!st) return null;
  if (st.forming) return paise(st.forming[1]);
  const b = st.bars[st.bars.length - 1];
  return b ? paise(b[4]) : null;
}

/** The close (paise) of the last candle that had closed by time t. */
function closeBy(st, t) {
  let out = null;
  for (const b of st.bars) if (b[0] + st.interval <= t) out = paise(b[4]); else break;
  return out;
}

/** Candles of `step` seconds from 1-minute ones (only candles already revealed; a bucket still filling shows what is
    known so far, like a live chart). */
function resample(bars, step, open) {
  if (!step || step <= 60) return bars.slice();
  const out = [];
  for (const [t, o, h, l, c, v] of bars) {
    const b = open + Math.floor((t - open) / step) * step, x = out[out.length - 1];
    if (x && x[0] === b) { x[2] = Math.max(x[2], h); x[3] = Math.min(x[3], l); x[4] = c; x[5] += v; }
    else out.push([b, o, h, l, c, v]);
  }
  return out;
}

function phase(t, ss) {
  if (t == null || t < ss.open) return 'before';
  if (t < ss.entry_end) return 'open';
  if (t < ss.trade_end) return 'exits-only';
  if (t < ss.close) return 'auction';
  return 'over';
}

// ------------------------------------------------------------------------------------------------ saving, export
function validState(s) {
  const int = x => Number.isSafeInteger(x);
  return !!s && s.v === VERSION && typeof s.day === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(s.day) && int(s.cash) && int(s.start)
    && int(s.realized) && int(s.fees) && int(s.seq) && Array.isArray(s.orders) && s.positions && typeof s.positions === 'object'
    && (s.clock === null || Number.isFinite(s.clock))
    && s.orders.every(o => int(o.id) && int(o.qty) && o.qty > 0 && ACTIONS[o.action] && typeof o.symbol === 'string'
                          && ['PENDING', 'FILLED', 'REJECTED', 'CANCELLED'].includes(o.status))
    && Object.values(s.positions).every(p => int(p.qty) && p.qty > 0 && int(p.cost) && (p.side === 'LONG' || p.side === 'SHORT'));
}

/** Saved practice (localStorage text) -> {days: {day: state}, current}, dropping anything malformed. */
function load(text) {
  let raw;
  try { raw = JSON.parse(text || 'null'); } catch { return {store: {v: VERSION, days: {}, current: null}, dropped: 1}; }
  const store = {v: VERSION, days: {}, current: null};
  let dropped = 0;
  if (raw && raw.v === VERSION && raw.days && typeof raw.days === 'object') {
    for (const [day, s] of Object.entries(raw.days)) if (validState(s) && s.day === day) store.days[day] = s; else dropped += 1;
    if (typeof raw.current === 'string') store.current = raw.current;
  } else if (raw) dropped += 1;
  return {store, dropped};
}

const ist = t => t == null ? '' : new Date((Math.round(t) + 19800) * 1000).toISOString().slice(11, 19);
const rupees = p => p == null ? '' : (p / 100).toFixed(2);
function csvCell(x) {
  const s = String(x ?? '');
  return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

/** Every practice order of the given days as CSV text (prices and money in rupees, times in IST). */
function toCSV(states) {
  const head = ['day', 'order', 'symbol', 'action', 'quantity', 'placed_ist', 'status', 'filled_ist', 'price_before_slippage',
                'fill_price', 'charges', 'gross_pnl', 'net_pnl_after_both_legs_charges', 'exit', 'note'];
  const rows = [head.join(',')];
  for (const s of states) for (const o of s.orders) {
    rows.push([s.day, o.id, o.symbol, ACTIONS[o.action].label, o.qty, ist(o.placed), o.status, ist(o.filled), rupees(o.base),
               rupees(o.price), rupees(o.fee), rupees(o.gross), rupees(o.net), o.exit || '', o.note || ''].map(csvCell).join(','));
  }
  return rows.join('\n') + '\n';
}

return {VERSION, ACTIONS, RESERVE_BUFFER, charges, slipped, paise, newDay, summary, maxQty, place, cancel, fillPending, settle,
        checkChunk, merge, lastPrice, closeBy, resample, phase, load, validState, toCSV, ist};
}));
