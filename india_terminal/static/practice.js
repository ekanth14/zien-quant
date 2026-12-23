/* ZILLERS India Practice: replays a past session. The server sends only what was known at the clock's time (/api/practice/replay);
   the account lives in this browser (practice-engine.js, localStorage) and never reaches the ledger. */
(() => {
'use strict';
const {$, num, pct, share, money, esc, cls, table, api, toast} = Z, E = PracticeEngine;
Z.header('PRACTICE');
const KEY = 'zillers.practice.v1', IST = 19800;
let setup = null, saved = {}, s = null, known = null, symbol = null, timer = null, busy = false, chart = null, candles = null, volume = null, ruler = null, shown = '';

const at = hm => Date.parse(`${s.day}T${hm}:00+05:30`) / 1000;
const time = t => new Date((t + IST) * 1000).toISOString().slice(11, 16);
const dayName = d => new Date(d + 'T12:00:00Z').toLocaleDateString('en-IN', {weekday: 'short', day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC'});
const rules = () => ({fees: setup.fees, slip: setup.slip, flat: at(setup.flat)});
const bars = name => (known && known.stocks[name] || {bars: []}).bars;
const last = name => { const b = bars(name).filter(x => x[0] >= at('09:15')).at(-1); return b ? b[4] : null; };
const say = (text, bad = false) => { $('x-note').textContent = text; $('x-note').classList.toggle('dn', bad); };

function load() { try { saved = JSON.parse(localStorage.getItem(KEY)) || {}; } catch { saved = {}; } }
function save() {
  if (s.orders.length || s.trades.length || Object.keys(s.held).length || saved[s.day]) saved[s.day] = s;
  try { localStorage.setItem(KEY, JSON.stringify(saved)); } catch { toast('This browser cannot save your practice', false); }
}

async function show(until, seen) {                                   // fetches what is known at `until`, then moves the account there
  const wanted = [...new Set([symbol, ...Object.keys(s.held), ...s.orders.map(o => o.symbol)])].filter(Boolean).slice(0, 8), day = s.day;
  const got = await api('practice/replay?' + new URLSearchParams({day, until, symbols: wanted.join(',')}));
  if (day !== s.day) return;
  const before = seen ?? (known && known.day === day ? known.alerts.length : 0), trades = s.trades.length, done = s.done;
  known = got;
  E.advance(s, got.stocks, until, rules());
  save();
  if (!symbol && got.alerts.length) { symbol = got.alerts[0].symbol; return show(until, before); }
  const fresh = got.alerts.slice(before);
  if (s.done && !done) { pause(); say(`The day is over. Result after charges: ${money(E.worth(s) - s.start)}.`); }
  else if (fresh.length) say(`${time(until)}: ${fresh.map(a => `${a.symbol} (${a.side})`).join(', ')} on the radar.`);
  else if (s.trades.length > trades) say(`${time(until)}: ${s.trades.at(-1).symbol} closed, ${money(s.trades.at(-1).net)} after charges.`);
  paint();
}
async function go(seconds) {
  const end = at('15:30');
  if (busy || !s || s.clock >= end) return pause();
  busy = true;
  try { await show(Math.min(end, seconds === 900 ? Math.floor(s.clock / 900 + 1) * 900 : s.clock + seconds)); }
  catch (e) { pause(); say(e.message, true); }
  finally { busy = false; }
}
function pause() { clearInterval(timer); timer = null; $('x-play').textContent = 'PLAY'; $('x-play').setAttribute('aria-pressed', 'false'); }
function play() {
  pause();
  const step = symbol && known.stocks[symbol] && known.stocks[symbol].step === 60 ? 60 : 900;
  timer = setInterval(() => go(step), Number($('x-speed').value));
  $('x-play').textContent = 'PAUSE'; $('x-play').setAttribute('aria-pressed', 'true');
}
async function openDay(day, again = false) {
  pause();
  if (again) delete saved[day];
  s = saved[day] || E.fresh(day, setup.cash);
  known = null; symbol = Object.keys(s.held)[0] || null; shown = '';
  $('x-day').value = day;
  say(`${dayName(day)}. Press PLAY, or move the clock yourself. The first alerts come after 09:30.`);
  try { await show(s.clock || at('09:15')); } catch (e) { say(e.message, true); }
}

function draw() {
  if (!chart) {
    const el = $('x-chart');
    chart = LightweightCharts.createChart(el, {width: el.clientWidth, height: el.clientHeight, layout: {background: {color: 'transparent'}, textColor: '#8b919e', fontFamily: 'Consolas, monospace', fontSize: 10, attributionLogo: false},
      grid: {vertLines: {color: 'rgba(220,225,235,0.05)'}, horzLines: {color: 'rgba(220,225,235,0.05)'}}, rightPriceScale: {borderColor: 'rgba(220,225,235,0.16)', minimumWidth: 70, scaleMargins: {top: .08, bottom: .22}},
      timeScale: {borderColor: 'rgba(220,225,235,0.16)', timeVisible: true, rightOffset: 4}});
    candles = chart.addCandlestickSeries({upColor: '#2ee6a6', downColor: '#ff5d7d', borderVisible: false, wickUpColor: '#2ee6a6', wickDownColor: '#ff5d7d'});
    volume = chart.addHistogramSeries({priceScaleId: 'v', priceFormat: {type: 'volume'}, priceLineVisible: false, lastValueVisible: false});
    chart.priceScale('v').applyOptions({scaleMargins: {top: .82, bottom: 0}});
    new ResizeObserver(() => { chart.applyOptions({width: el.clientWidth, height: el.clientHeight}); ruler.draw(); }).observe(el);
    ruler = Z.measure(el, $('x-measure'), () => ({chart, series: candles, times: bars(symbol).map(b => b[0])}));
    chart.timeScale().subscribeVisibleLogicalRangeChange(() => ruler.draw());
  }
  const rows = bars(symbol);
  candles.setData(rows.map(b => ({time: b[0] + IST, open: b[1], high: b[2], low: b[3], close: b[4]})));
  volume.setData(rows.map(b => ({time: b[0] + IST, value: b[5], color: b[4] >= b[1] ? 'rgba(46,230,166,.35)' : 'rgba(255,93,125,.35)'})));
  const near = t => rows.filter(b => b[0] <= t).at(-1), marks = [];
  for (const a of known.alerts) if (a.symbol === symbol && near(a.t)) marks.push({time: near(a.t)[0] + IST, position: a.side === 'buying' ? 'belowBar' : 'aboveBar', color: '#ffc56b', shape: 'circle', text: a.tier === 'big' ? 'BIG' : ''});
  for (const t of s.trades) if (t.symbol === symbol) for (const [when, buys] of [[t.opened, t.side === 'LONG'], [t.closed, t.side !== 'LONG']])
    if (near(when)) marks.push({time: near(when)[0] + IST, position: buys ? 'belowBar' : 'aboveBar', color: buys ? '#2ee6a6' : '#ff5d7d', shape: buys ? 'arrowUp' : 'arrowDown'});
  const p = s.held[symbol];
  if (p && near(p.opened)) marks.push({time: near(p.opened)[0] + IST, position: p.side === 'LONG' ? 'belowBar' : 'aboveBar', color: p.side === 'LONG' ? '#2ee6a6' : '#ff5d7d', shape: p.side === 'LONG' ? 'arrowUp' : 'arrowDown'});
  candles.setMarkers(marks.sort((a, b) => a.time - b.time));
  if (shown !== s.day + symbol) { shown = s.day + symbol; ruler.clear(); chart.timeScale().setVisibleLogicalRange({from: Math.max(0, rows.length - 60), to: rows.length + 6}); }
  ruler.draw();
}
function estimate() {
  const price = last(symbol), qty = Number($('x-order').qty.value);
  $('x-estimate').textContent = price && qty > 0 ? `About ${money(price * qty)}, and ${money(E.charges(setup.fees, 'BUY', price, qty))} to ${money(E.charges(setup.fees, 'SELL', price, qty))} of charges. ${money(E.free(s))} is free.` : '';
}
function paint() {
  const net = E.worth(s) - s.start, tile = (k, v, c = '') => `<div><span>${k}</span><b class="${c}">${v}</b></div>`;
  $('x-clock').textContent = time(s.clock);
  $('x-tiles').innerHTML = tile('WORTH', money(E.worth(s))) + tile('RESULT', `${money(net)} · ${pct(net / s.start)}`, cls(net)) + tile('FREE', money(E.free(s))) + tile('TRADES', s.trades.length);
  $('x-alerts').innerHTML = known.alerts.length ? known.alerts.slice().reverse().map(a => `<button class="alert-row${a.symbol === symbol ? ' on' : ''}" data-symbol="${esc(a.symbol)}"><span class="muted">${time(a.known)}</span>` +
    `<b>${esc(a.symbol)}</b><span class="${a.side === 'buying' ? 'up' : 'dn'}">${a.side}${a.tier === 'big' ? ', big' : ''}</span></button>`).join('') : '<p class="muted">None yet.</p>';
  const held = known.stocks[symbol];
  $('x-symbol').textContent = symbol || 'No stock chosen';
  $('x-info').textContent = !symbol ? 'pick one, or wait for an alert' : last(symbol) ? `${num(last(symbol), 2)} · ${held.step === 60 ? '1-minute' : '15-minute'} candles` : 'no price yet today';
  $('x-held').innerHTML = table(['Stock', 'Side', '#Shares', '#Price paid', '#Price now', '#Result', ''], [...Object.entries(s.held).map(([name, p]) => {
    const gain = (p.side === 'LONG' ? 1 : -1) * (p.mark - p.entry) * p.qty - p.fee;
    return `<tr><td><button class="btn sm" data-symbol="${esc(name)}">${esc(name)}</button></td><td>${p.side === 'LONG' ? 'Bought' : 'Sold short'}</td><td class="num">${p.qty}</td><td class="num">${num(p.entry, 2)}</td>` +
      `<td class="num">${num(p.mark, 2)}</td><td class="num ${cls(gain)}">${money(gain)}</td><td><button class="btn sm danger" data-close="${esc(name)}">CLOSE</button></td></tr>`;
  }), ...s.orders.map(o => `<tr><td>${esc(o.symbol)}</td><td>${o.side === 'BUY' ? 'Buying' : 'Selling'}</td><td class="num">${o.qty}</td><td colspan="3" class="muted">fills at the next candle</td><td><button class="btn sm" data-cancel="${esc(o.symbol)}">CANCEL</button></td></tr>`)], 'Nothing held.');
  $('x-trades').innerHTML = table(['Stock', 'Side', '#Shares', '#In', '#Out', '#Charges', '#Result'], s.trades.slice().reverse().map(t => `<tr><td>${esc(t.symbol)}</td><td>${t.side === 'LONG' ? 'Bought first' : 'Sold first'}</td><td class="num">${t.qty}</td>` +
    `<td class="num">${num(t.entry, 2)}</td><td class="num">${num(t.exit, 2)}</td><td class="num">${money(t.charges)}</td><td class="num ${cls(t.net)}">${money(t.net)}</td></tr>`), 'No trades yet.');
  $('x-days').innerHTML = table(['Day', '#Trades', '#Won', '#Result', ''], Object.values(saved).sort((a, b) => b.day.localeCompare(a.day)).map(d => { const n = E.worth(d) - d.start;
    return `<tr><td>${dayName(d.day)}</td><td class="num">${d.trades.length}</td><td class="num">${d.trades.length ? share(d.trades.filter(t => t.net > 0).length / d.trades.length, 0) : '—'}</td><td class="num ${cls(n)}">${money(n)}</td><td class="muted">${d.done ? 'finished' : `stopped at ${time(d.clock)}`}</td></tr>`; }), 'None yet.');
  draw(); estimate();
}
function order(name, side, qty) {
  try { E.place(s, {symbol: name, side, qty}, last(name), s.clock, at(setup.flat)); save(); say(`${side === 'BUY' ? 'Buying' : 'Selling'} ${qty} ${name} at the next candle's opening price.`); paint(); }
  catch (e) { say(e.message, true); }
}
async function choose(name) {
  if (!s || busy) return;
  busy = true; symbol = name;
  try { await show(s.clock); if (!bars(name).length) say(`There are no saved prices of ${name} for this day.`, true); } catch (e) { say(e.message, true); } finally { busy = false; }
}

document.querySelectorAll('[data-go]').forEach(b => b.addEventListener('click', () => { pause(); go(Number(b.dataset.go)); }));
$('x-play').addEventListener('click', () => { if (timer) pause(); else if (s) play(); });
$('x-speed').addEventListener('change', () => { if (timer) play(); });
$('x-day').addEventListener('change', e => openDay(e.target.value));
$('x-reset').addEventListener('click', () => { if (s && (!saved[s.day] || confirm('Forget your trades of this day and start it again?'))) openDay(s.day, true); });
$('x-order').addEventListener('submit', e => { e.preventDefault(); if (!symbol) return say('Choose a stock first', true); order(symbol, e.submitter ? e.submitter.value : 'BUY', Number(e.target.qty.value)); });
$('x-order').addEventListener('input', () => { if (s && known) estimate(); });
$('x-find').addEventListener('change', e => { const name = e.target.value.trim().toUpperCase(); if (name) { e.target.value = ''; choose(name); } });
$('x-csv').addEventListener('click', () => Z.saveCsv(`practice-${s.day}`, s.trades.map(t => ({...t, opened: time(t.opened), closed: time(t.closed)}))));
document.addEventListener('click', e => {
  const b = e.target.closest('[data-symbol],[data-close],[data-cancel]');
  if (!b || !s) return;
  if (b.dataset.symbol) choose(b.dataset.symbol);
  if (b.dataset.close) { const p = s.held[b.dataset.close]; order(b.dataset.close, p.side === 'LONG' ? 'SELL' : 'BUY', p.qty); }
  if (b.dataset.cancel) { s.orders = s.orders.filter(o => o.symbol !== b.dataset.cancel); save(); paint(); }
});
Z.on(() => { if (known) paint(); });

(async () => {
  Z.refresh();
  load();
  try {
    setup = await api('practice');
    if (!setup.days.length) return say('There are no past days to replay yet: the 15-minute price archive needs 17 finished sessions.', true);
    $('x-day').innerHTML = setup.days.map(([d, n]) => `<option value="${d}">${dayName(d)} · ${n} stocks</option>`).join('');
    $('x-slip').textContent = `${num(setup.slip * 100, 2)} %`; $('x-flat').textContent = setup.flat;
    const waiting = Object.values(saved).find(d => !d.done && setup.days.some(([x]) => x === d.day));
    openDay(waiting ? waiting.day : setup.days[Math.floor(Math.random() * Math.min(60, setup.days.length))][0]);
    $('x-names').innerHTML = setup.names.map(x => `<option value="${esc(x)}">`).join('');
  } catch (e) { say(e.message, true); }
})();
})();
