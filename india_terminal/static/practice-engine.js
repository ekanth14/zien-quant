/* Practice account: plain functions over one plain object. No page, no network, no order route.
   A market order fills at the open of the first candle that starts at or after the moment it was placed, a little against you, and pays
   the intraday (MIS) charges of config/india.json. A position blocks its full value, so there is no margin. */
(root => {
'use strict';
const round = x => Math.round((x + Math.sign(x) * 1e-9) * 100) / 100;
const fresh = (day, cash) => ({v: 1, day, start: cash, cash, clock: null, held: {}, orders: [], trades: [], done: false});

/** The charges of one fill in rupees, as in market.charges_inr. */
function charges(fees, side, price, qty) {
  const value = price * qty, brokerage = Math.min(fees.brokerage_cap, value * fees.brokerage);
  const taxed = brokerage + value * (fees.exchange + fees.sebi + fees.ipft);
  return round(taxed * (1 + fees.gst) + value * (side === 'BUY' ? fees.stt_buy + fees.stamp : fees.stt_sell));
}

const sign = p => p.side === 'LONG' ? 1 : -1;
const blocked = s => Object.values(s.held).reduce((a, p) => a + p.entry * p.qty, 0) + s.orders.reduce((a, o) => a + o.blocks, 0);
const free = s => s.cash - blocked(s);
const open = s => Object.values(s.held).reduce((a, p) => a + sign(p) * (p.mark - p.entry) * p.qty, 0);
const worth = s => s.cash + open(s);

/** Queues an order. It opens a position, adds to one, or closes (part of) the opposite one. `price` is the last known price. */
function place(s, {symbol, side, qty}, price, at, flat) {
  const p = s.held[symbol], closes = p && (p.side === 'LONG') === (side === 'SELL');
  if (s.done || at >= flat) throw new Error('New orders end when positions are closed for the day');
  if (!Number.isInteger(qty) || qty < 1) throw new Error('Enter a whole number of shares');
  if (!(price > 0)) throw new Error(`${symbol} has no price yet at this moment`);
  if (s.orders.some(o => o.symbol === symbol)) throw new Error(`An order for ${symbol} is already waiting`);
  if (closes && qty > p.qty) throw new Error(`You hold ${p.qty} shares. Close them first, then open the other side`);
  const blocks = closes ? 0 : round(price * qty * 1.01);                  // 1 % spare, for the move until it fills
  if (blocks > free(s)) throw new Error(`That needs ₹${blocks.toLocaleString('en-IN')}, and ₹${round(free(s)).toLocaleString('en-IN')} is free`);
  s.orders.push({symbol, side, qty, at, blocks});
}

function fill(s, {symbol, side, qty}, price, at, fees, why) {
  const fee = charges(fees, side, price, qty), way = side === 'BUY' ? 'LONG' : 'SHORT', p = s.held[symbol];
  s.cash = round(s.cash - fee);
  if (!p) s.held[symbol] = {side: way, qty, entry: price, mark: price, fee, opened: at};
  else if (p.side === way) Object.assign(p, {entry: (p.entry * p.qty + price * qty) / (p.qty + qty), qty: p.qty + qty, fee: round(p.fee + fee)});
  else {
    const gross = round(sign(p) * (price - p.entry) * qty), paid = round(p.fee * qty / p.qty);
    s.cash = round(s.cash + gross);
    s.trades.push({symbol, side: p.side, qty, entry: p.entry, exit: price, opened: p.opened, closed: at, charges: round(paid + fee), net: round(gross - paid - fee), why});
    p.qty -= qty; p.fee = round(p.fee - paid);
    if (!p.qty) delete s.held[symbol];
  }
}

/** Moves the account to `until`. `stocks` maps symbols to {step, bars: [t, open, high, low, close, volume]} known by then. */
function advance(s, stocks, until, {fees, slip, flat}) {
  const bars = symbol => (stocks[symbol] || {bars: []}).bars, worse = (price, side) => round(price * (1 + (side === 'BUY' ? slip : -slip)));
  for (const o of s.orders.slice()) {
    const bar = bars(o.symbol).find(b => b[0] >= o.at);
    if (!bar) continue;
    s.orders.splice(s.orders.indexOf(o), 1);
    if (bar[0] >= flat) continue;                                           // no trade before the day's end: it lapses
    fill(s, o, worse(bar[1], o.side), bar[0], fees, 'you');
  }
  for (const [symbol, p] of Object.entries(s.held)) {
    const seen = bars(symbol).filter(b => b[0] < Math.min(until, flat));
    if (seen.length) p.mark = seen[seen.length - 1][4];
    if (until < flat) continue;
    const side = p.side === 'LONG' ? 'SELL' : 'BUY';
    fill(s, {symbol, side, qty: p.qty}, worse(p.mark, side), flat, fees, 'end of the day');
  }
  if (until >= flat) { s.orders = []; s.done = true; }
  s.clock = until;
}

const PracticeEngine = {fresh, charges, place, advance, free, open, worth};
if (typeof module === 'object') module.exports = PracticeEngine; else root.PracticeEngine = PracticeEngine;
})(typeof self === 'undefined' ? globalThis : self);
