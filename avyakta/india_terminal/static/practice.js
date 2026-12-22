/* Avyakta Desk · Big Player Radar practice: a replay of 1 Sep – 30 Nov 2026. Pick a trading day; the radar alerts its
   companies when it would have, the chart fills in one closed candle at a time and you trade by hand with ₹2,50,000 of
   practice money, long (BUY → SELL) or short (SELL SHORT → BUY BACK).
   Data comes from /api/practice/replay and never runs ahead of the replay clock. Practice trades stay in this browser
   (localStorage): they never reach the paper fleet, the paper ledger or a broker. /?symbol=X still opens the stock chart. */
(() => {
'use strict';
if (new URLSearchParams(location.search).has('symbol')) { stockDetail(); return; }

const {$, num, money, esc, api, toast} = Z;
const E = PracticeEngine;
Z.header('PRACTICE');
const KEY = 'avyakta.practice.v1', UI_KEY = 'avyakta.practice.ui';
const IST = 19800;                                   // lightweight-charts shows UTC; shift so the axis reads IST
const SPEEDS = [1, 2, 5, 10, 30, 60, 120, 300];
const INTERVALS = [[60, '1m'], [180, '3m'], [300, '5m'], [900, '15m']];
const LAYOUTS = [1, 2, 3, 4];                        // charts shown at once
const WEEK = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
const MONTH = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

let cal = null;            // /api/practice/days
let store = {v: E.VERSION, days: {}, current: null};
let day = null;            // the chosen calendar row
let state = null;          // practice account of that day (engine state, saved)
let view = null;           // replay data received so far (never later than the clock)
let panes = [null];        // company on each chart (1 to 4 charts); null = waiting for a radar alert
let active = 0;            // the chart the order row and Next candle follow (blue edge when several are shown)
let paneViews = [];        // per chart: its element, lightweight-charts objects and what is drawn
let canTrade = false;
let ui = {speed: 1, interval: 60, autoPause: true, layout: 1};
let running = false, lastWall = performance.now(), epoch = 0;
let fetching = false, fetchKey = null, lastFetch = 0, dataError = null, saveTimer = null;
let storeReady = false;    // nothing is saved until the saved practice has been read: a failed start never overwrites it

try { Object.assign(ui, JSON.parse(localStorage.getItem(UI_KEY) || '{}')); } catch { /* defaults */ }
if (!SPEEDS.includes(ui.speed)) ui.speed = 1;
if (!INTERVALS.some(([s]) => s === ui.interval)) ui.interval = 60;
if (!LAYOUTS.includes(ui.layout)) ui.layout = 1;
panes = Array.from({length: ui.layout}, () => null);

// ------------------------------------------------------------------------------------------------ formatting
const rs = p => p == null ? '—' : '₹' + num(p / 100, 2);
const two = r => Math.abs(r) >= 1e5 ? money(r) : '₹' + num(r, 2);   // paise always shown below ₹1 lakh
const rsMoney = p => p == null ? '—' : (p < 0 ? '−' : '') + two(Math.abs(p) / 100);
const signed = p => p == null ? '—' : (p > 0 ? '+' : p < 0 ? '−' : '') + two(Math.abs(p) / 100);
const cls = p => p > 0 ? 'up' : p < 0 ? 'dn' : '';
const hms = t => t == null ? '—' : E.ist(t);
const hm = t => t == null ? '—' : E.ist(t).slice(0, 5);
const dayLabel = d => { const x = new Date(d + 'T12:00:00+05:30'); return `${WEEK[x.getUTCDay()]} ${String(x.getUTCDate()).padStart(2, '0')} ${MONTH[x.getUTCMonth()]}`; };
const status = (msg, bad = false) => { const el = $('pxStatus'); el.textContent = msg; el.classList.toggle('bad', bad); };
const session = () => ({open: day.open, entry_end: day.entry_end, trade_end: day.trade_end, close: day.close});
const unlocked = () => view ? view.order.slice() : [];
const cur = () => panes[active] || null;            // company on the active chart
const ltpOf = sym => view && E.lastPrice(view.stocks[sym]);
const ltps = () => Object.fromEntries(unlocked().map(s => [s, ltpOf(s)]));
const ctx = ref => ({clock: state.clock, session: session(), unlocked: unlocked(), ref, fees: cal.fees, slipBps: cal.slippage_bps});

// ------------------------------------------------------------------------------------------------ saving
function readSaved() {                               // saved practice; text that cannot be read is kept aside, never dropped
  let raw = null;
  try { raw = localStorage.getItem(KEY); } catch { return {store: {v: E.VERSION, days: {}, current: null}, dropped: 0}; }
  const out = E.load(raw);
  if (out.dropped && raw) try { localStorage.setItem(KEY + '.unreadable', raw); } catch { /* full storage */ }
  return out;
}

function save(now = false) {                     // at most every 0.4 s while the replay runs, at once when asked
  if (!storeReady) return;
  const write = () => {
    try {
      // Days another tab saved meanwhile are kept: only the day open here (and days only this page has) are written.
      const kept = readSaved().store.days;
      for (const [d, s] of Object.entries(store.days)) if (d === store.current || !kept[d]) kept[d] = s;
      store.days = kept;
      localStorage.setItem(KEY, JSON.stringify(store)); localStorage.setItem(UI_KEY, JSON.stringify(ui));
      $('pxSaved').textContent = 'Progress saved in this browser';
    } catch { $('pxSaved').textContent = 'This browser would not save the practice (private mode or full storage)'; }
  };
  if (now) { clearTimeout(saveTimer); saveTimer = null; write(); }
  else if (!saveTimer) saveTimer = setTimeout(() => { saveTimer = null; write(); }, 400);
}
addEventListener('pagehide', () => save(true));

// ------------------------------------------------------------------------------------------------ calendar
async function boot() {
  status('Loading the practice days…');
  try {
    cal = await api('practice/days');
  } catch (e) {
    $('pxBody').hidden = true;
    $('pxFatal').hidden = false;
    $('pxFatalMsg').textContent = e.message;
    status('Practice data unavailable.', true);
    return;
  }
  const loaded = readSaved();
  if (loaded.dropped) toast(`${loaded.dropped} saved practice day(s) could not be read. The saved text was kept aside in this browser (${KEY}.unreadable).`, false);
  store = loaded.store;
  storeReady = true;
  paintDays();
  const playable = cal.days.filter(d => d.status === 'ready' || d.status === 'partial');
  const first = cal.days.find(d => d.day === store.current && (d.status === 'ready' || d.status === 'partial')) || playable[0];
  $('pxBody').hidden = false;
  renderAbout();
  if (first) await openDay(first.day); else status('No practice day has data.', true);
  setInterval(tick, 100);
}

function paintDays() {
  const months = {};
  for (const d of cal.days) (months[d.day.slice(0, 7)] ||= []).push(d);
  $('day').innerHTML = Object.entries(months).map(([m, rows]) => `<optgroup label="${MONTH[+m.slice(5) - 1]} ${m.slice(0, 4)}">` +
    rows.map(d => {
      const ok = d.status === 'ready' || d.status === 'partial';
      const s = store.days[d.day];
      let tail = d.status === 'holiday' ? 'NSE holiday' : !ok ? 'unavailable' :
        d.status === 'partial' ? `${d.stocks} companies · ${d.stocks - d.minute_stocks} on 15-min` : `${d.stocks} companies`;
      if (s && s.orders.length) {
        const net = s.done || s.settled ? E.summary(s, {}).net : null;
        tail += net != null ? ` · done ${signed(net)}` : ' · in progress';
      }
      return `<option value="${d.day}"${ok ? '' : ' disabled'}>${dayLabel(d.day)} · ${esc(tail)}</option>`;
    }).join('') + '</optgroup>').join('');
  if (day) $('day').value = day.day;
}

function playableNeighbour(step) {
  const list = cal.days.filter(d => d.status === 'ready' || d.status === 'partial');
  const i = list.findIndex(d => d.day === day.day);
  return list[i + step];
}

async function openDay(d) {
  pause();
  if (state) save(true);
  const latest = readSaved().store.days[d];          // the newest save of that day, also from another tab
  if (latest) store.days[d] = latest;
  epoch += 1; fetching = false;                       // an answer still on its way belongs to the old day: ignored
  day = cal.days.find(x => x.day === d);
  store.current = d;
  state = store.days[d] || E.newDay(d, cal.start_cash);
  store.days[d] = state;
  if (state.clock == null) state.clock = day.open;
  view = null; dataError = null; fetchKey = null;
  restorePanes();
  chartReset();
  $('day').value = d;
  $('pxDayNote').textContent = day.note || '';
  status(state.started ? `${dayLabel(d)} restored at ${hms(state.clock)} IST, paused. Press Resume to continue.` :
    `${dayLabel(d)} 2026 · ${day.stocks} radar companies · press Start: the replay opens at ${hm(day.open)} IST.`);
  if (state.started) await fetchData(true, true);
  panes = panes.map(s => s && view && view.stocks[s] ? s : null);   // only companies already alerted at this time
  fillPanes();
  render();
  save();
}

// ------------------------------------------------------------------------------------------------ replay clock
function tick() {
  const now = performance.now();
  if (running && state && !state.done && !dataError) {
    state.clock = Math.min(day.close, state.clock + (now - lastWall) / 1000 * ui.speed);
    if (state.clock >= day.close) running = false;
    save();
  }
  lastWall = now;
  if (state && state.started) maybeFetch();
  paintClock();
}

function infoKey(t) {                                 // what is knowable changes when a minute starts or ends
  const u = Math.floor(t) - day.open;
  return `${Math.ceil(u / 60)}|${Math.floor(u / 60)}`;
}

function maybeFetch() {
  if (fetching || dataError) return;
  const key = infoKey(state.clock);
  if (key === fetchKey && view) return;
  if (performance.now() - lastFetch < 120) return;
  fetchData(false);
}

async function fetchData(full, quiet = false) {     // quiet: a restore, not news
  const mine = epoch, until = Math.floor(state.clock), key = infoKey(state.clock);
  const since = !full && view ? view.until : null;
  fetching = true; lastFetch = performance.now();
  try {
    const c = await api(`practice/replay?day=${encodeURIComponent(day.day)}&until=${until}` + (since != null ? `&since=${since}` : ''));
    if (mine !== epoch) return;                       // the day was changed or reset meanwhile
    const errs = E.checkChunk(c, full ? null : view);
    if (errs.length) throw new Error('The replay data failed its checks: ' + errs.join(' '));
    const before = new Set(view ? view.order : []);
    view = E.merge(full ? null : view, c);
    fetchKey = key;
    onData(quiet ? new Set(view.order) : before);
  } catch (e) {
    if (mine !== epoch) return;
    dataError = e.message;
    pause();
    status(`Could not load the replay data: ${String(e.message).replace(/[.\s]*$/, '.')} Trading is off until it loads: press Retry data.`, true);
  } finally {
    if (mine === epoch) { fetching = false; render(); }
  }
}

function revealedBars() {
  const out = {};
  for (const s of unlocked()) {
    const st = view.stocks[s];
    out[s] = st.forming ? st.bars.concat([st.forming]) : st.bars;
  }
  return out;
}

function onData(before) {
  const fresh = view.order.filter(s => !before.has(s));
  if (fresh.length) {
    const stop = ui.autoPause && running;                // the pause is for looking at the new company's chart
    const at = placeNew(fresh, stop);
    const first = view.alerts.find(a => a.symbol === fresh[0]);
    const msg = `Radar: ${fresh.join(', ')} alerted at ${hm(first ? first.at : view.until)} IST.`;
    if (stop) {
      pause();
      status(msg + (at >= 0 ? ` Replay paused on ${ui.layout > 1 ? `chart ${at + 1}` : 'its chart'}: look, then Resume.`
        : ` Replay paused. ${ui.layout > 1 ? 'Every chart shows a company' : 'The chart shows a company'} with an open position or a waiting order, so it stays: click the new card to see it.`));
    } else status(msg);
    flash(fresh);
  }
  for (const o of E.fillPending(state, revealedBars(), ctx(null))) {
    const a = E.ACTIONS[o.action], ok = o.status === 'FILLED';
    const text = ok ? `${a.label} ${o.qty} ${o.symbol} filled at ${rs(o.price)} (${hm(o.filled)} candle open).`
                    : `${a.label} ${o.qty} ${o.symbol} rejected: ${o.note}`;
    toast(text, ok); feedback(text, !ok);
  }
  if (view.until >= day.trade_end && !state.settled) {
    const closes = Object.fromEntries(unlocked().map(s => [s, E.closeBy(view.stocks[s], day.trade_end)]));
    const forced = E.settle(state, closes, ctx(null));
    if (forced.length) toast(`15:15: continuous trading ended. ${forced.length} open position(s) squared off by the simulator.`);
  }
  if (view.until >= day.close) {
    state.done = true; running = false;
    const sm = E.summary(state, ltps());
    status(`Session over. Practice result for ${dayLabel(day.day)}: ${signed(sm.net)} after charges.`);
    paintDays();
  }
  save();
}

function start() {
  if (!state || state.done || dataError) return;
  if (!state.started) { state.started = true; state.clock = day.open; status('Market open: the radar is watching. Companies appear here when they are alerted.'); }
  else status(`Replay running at ${ui.speed}× from ${hm(state.clock)} IST. Space pauses.`);
  running = true; lastWall = performance.now();
  render(); save();
}
function pause() { running = false; if (state) render(); }

function step() {
  if (!state || state.done || dataError) return;
  if (!state.started) { state.started = true; state.clock = day.open; }
  pause();
  const st = cur() && view && view.stocks[cur()];
  const len = st && st.interval === 900 ? 900 : Math.max(60, ui.interval);
  const k = Math.floor((state.clock - day.open) / len) + 1;
  // one second into the next candle: the candle in progress closes and the next one shows its opening price, so a
  // waiting order fills on this press (at that open), as it would a second after the minute turns at 1×
  state.clock = Math.min(day.close, day.open + k * len + 1);
  save(); maybeFetch(); render();
}

function resetDay() {
  if (!state) return;
  if (state.orders.length && !confirm(`Reset ${dayLabel(day.day)}? Its practice orders and positions are cleared and the replay starts again.`)) return;
  pause();
  store.days[day.day] = E.newDay(day.day, cal.start_cash);
  openDay(day.day);
  paintDays();
}

// ------------------------------------------------------------------------------------------------ orders
function placeOrder(action, symbolArg, qtyArg) {
  if (!state) return;
  if (dataError) return feedback('Trading is off while the replay data cannot be loaded. Press Retry data.', true);
  const symbol = symbolArg || $('tkSym').value, qty = qtyArg ?? Number($('tkQty').value);
  if (!symbol) return feedback('Wait for a radar alert: only alerted companies can be traded.', true);
  const res = E.place(state, {symbol, action, qty}, ctx(ltpOf(symbol)));
  if (!res.ok) return feedback(res.error, true);
  const o = res.order, a = E.ACTIONS[action];
  feedback(`${a.label} ${o.qty} ${symbol}: waiting for the next candle's open` + (running ? '.' : ' (resume or press Next candle).'));
  save(); render();
}

function feedback(msg, bad = false) { const el = $('tkMsg'); el.textContent = msg; el.classList.toggle('bad', bad); }

function quick(side, i) {                             // Kite-style chart buttons: BUY covers a short, SELL shorts when flat
  const sym = panes[i]; if (!sym) return;
  if (active !== i) { active = i; render(); }         // the order row follows the chart traded from
  const pos = state.positions[sym];
  const action = side === 'BUY' ? (pos && pos.side === 'SHORT' ? 'COVER' : 'BUY') : (pos && pos.side === 'LONG' ? 'SELL' : 'SHORT');
  $('tkSym').value = sym;
  placeOrder(action, sym);
}

// ------------------------------------------------------------------------------------------------ charts
// 1 to 4 charts. Each shows one alerted company with its own legend, live price, BUY / SELL buttons and marks. The
// active one (blue edge when several are shown) is what the order row, Next candle's length and a radar card follow.
function buildPanes() {
  for (const p of paneViews) if (p.chart) p.chart.remove();
  const box = $('pxCharts');
  box.className = `px-charts n${ui.layout}`;
  box.closest('.px-grid').classList.toggle('wide', ui.layout >= 3);
  box.innerHTML = panes.map((_, i) => `<div class="px-pane" data-pane="${i}">` +
    `<div class="px-chart" role="img" aria-label="Candlestick chart ${i + 1}"></div>` +
    `<div class="px-overlay"><div class="px-legend"></div><div class="px-quick" hidden>` +
    `<button type="button" class="q buy" data-quick="BUY" title="BUY at the next candle's open (buys back if you are short)"><b>—</b><span>BUY</span></button>` +
    `<span class="q-spread" title="Buy minus sell price with the 3 bp slippage">—</span>` +
    `<button type="button" class="q sell" data-quick="SELL" title="SELL at the next candle's open (sells short if you hold none)"><b>—</b><span>SELL</span></button>` +
    `</div></div><p class="px-empty">${esc(emptyText())}</p></div>`).join('');
  paneViews = [...box.children].map(el => ({el, chart: null, candles: null, volume: null, priceLine: null, key: '', drawn: 0, hover: null}));
}

function makeChart(p, i) {
  p.chart = LightweightCharts.createChart(p.el.querySelector('.px-chart'), {
    autoSize: true,
    layout: {background: {color: '#131722'}, textColor: '#b2b5be', fontSize: 11, attributionLogo: false,
             fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif'},
    grid: {vertLines: {color: 'rgba(42,46,57,.55)'}, horzLines: {color: 'rgba(42,46,57,.55)'}},
    crosshair: {mode: LightweightCharts.CrosshairMode.Normal},
    rightPriceScale: {borderColor: 'rgba(197,203,206,.2)', scaleMargins: ui.layout === 1 ? {top: 0.16, bottom: 0.24} : {top: 0.27, bottom: 0.2}},
    timeScale: {borderColor: 'rgba(197,203,206,.2)', timeVisible: true, secondsVisible: false, rightOffset: 8, barSpacing: 8,
                shiftVisibleRangeOnNewBar: true},
    localization: {priceFormatter: x => x.toFixed(2)},
  });
  p.candles = p.chart.addCandlestickSeries({upColor: '#26a69a', downColor: '#ef5350', borderVisible: false, wickUpColor: '#26a69a',
                                            wickDownColor: '#ef5350', priceLineVisible: false, lastValueVisible: false});
  p.volume = p.chart.addHistogramSeries({priceFormat: {type: 'volume'}, priceScaleId: 'vol', priceLineVisible: false, lastValueVisible: false});
  p.vwap = p.chart.addLineSeries({color: '#4fe3ff', lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false});
  p.chart.priceScale('vol').applyOptions({scaleMargins: {top: 0.8, bottom: 0}});
  p.chart.subscribeCrosshairMove(e => { p.hover = e && e.time != null ? e.seriesData.get(p.candles) : null; paintLegend(p, panes[i]); });
}

function resetPane(p) {
  p.key = ''; p.drawn = 0; p.hover = null;
  if (!p.chart) return;
  p.candles.setData([]); p.volume.setData([]); p.vwap.setData([]); p.candles.setMarkers([]);
  if (p.priceLine) { p.candles.removePriceLine(p.priceLine); p.priceLine = null; }
}
function chartReset() { paneViews.forEach(resetPane); }
function stepOf(st) { return st && st.interval === 900 ? 900 : ui.interval; }
function chartBars(sym) {
  const st = sym && view && view.stocks[sym];
  return st ? E.resample(st.bars, stepOf(st), view.open) : [];
}

// The day's VWAP (owner, 15 Dec 2026, for the peak-training drill): sum of typical price x volume over sum of volume
// from 09:15, built from the stock's own candles revealed so far (1-minute where it has them), read at each shown
// candle's close. It never looks ahead: only closed candles are in st.bars.
function vwapOf(st, bars, step) {
  const src = (st && st.bars) || [], out = [];
  let pv = 0, vol = 0, k = 0, dayKey = null;
  for (const b of bars) {
    const end = b[0] + step;
    while (k < src.length && src[k][0] < end) {
      const [t, , h, l, c, v] = src[k++], d = Math.floor((t + IST) / 86400);
      if (d !== dayKey) { dayKey = d; pv = 0; vol = 0; }
      if (v > 0) { pv += (h + l + c) / 3 * v; vol += v; }
    }
    if (vol > 0) out.push({time: b[0] + IST, value: pv / vol});
  }
  return out;
}

function emptyText() {
  if (!state || !state.started) return 'The chart opens when the radar alerts a company.';
  const n = unlocked().length;
  if (!n) return 'Waiting for the first radar alert. The radar works on 15-minute bars, so it can come at 09:30.';
  if (n >= day.stocks) return `All ${day.stocks} radar companies of the day are on the other charts.`;
  return `Waiting for the next radar alert (${n} of ${day.stocks} so far).`;
}

function drawCharts() { paneViews.forEach((_, i) => drawPane(i)); }

function drawPane(i) {
  const p = paneViews[i], sym = panes[i], st = sym && view && view.stocks[sym];
  if (!p) return;
  p.el.classList.toggle('on', ui.layout > 1 && i === active);
  const empty = p.el.querySelector('.px-empty'), quickBox = p.el.querySelector('.px-quick');
  empty.hidden = !!st; quickBox.hidden = !st;
  if (!st) { empty.textContent = emptyText(); resetPane(p); paintLegend(p, null); return; }
  if (!p.chart) makeChart(p, i);
  const step = stepOf(st), bars = chartBars(sym);
  const key = `${view.day}|${sym}|${step}`;
  const data = bars.map(b => ({time: b[0] + IST, open: b[1], high: b[2], low: b[3], close: b[4]}));
  const vols = bars.map(b => ({time: b[0] + IST, value: b[5], color: b[4] >= b[1] ? 'rgba(38,166,154,.5)' : 'rgba(239,83,80,.5)'}));
  if (key !== p.key || data.length < p.drawn) {
    p.candles.setData(data); p.volume.setData(vols); p.key = key; p.hover = null;
    p.chart.timeScale().applyOptions({barSpacing: step >= 900 ? 22 : step >= 300 ? 14 : ui.layout >= 3 ? 6 : 8});
    p.chart.timeScale().scrollToRealTime();
  } else {
    for (let k = Math.max(0, p.drawn - 1); k < data.length; k++) { p.candles.update(data[k]); p.volume.update(vols[k]); }
  }
  p.drawn = data.length;
  p.vwapData = vwapOf(st, bars, step);
  p.vwap.setData(p.vwapData);
  const last = bars.length ? bars[bars.length - 1][0] : -Infinity;
  const at = t => day.open + Math.floor((t - 1 - day.open) / step) * step;     // the candle that closed at t
  const marks = [];
  for (const a of view.alerts) if (a.symbol === sym && at(a.at) <= last)
    marks.push({time: at(a.at) + IST, position: 'aboveBar', shape: 'circle', color: a.kind === 'reversal' ? '#b18cff' : a.tier === 'BIG' ? '#ffc56b' : '#6aa8ff',
                text: a.kind === 'reversal' ? 'REV' : `${a.tier === 'BIG' ? 'BIG' : 'W'}${a.sign > 0 ? '↑' : '↓'}`});
  for (const o of state.orders) if (o.symbol === sym && o.status === 'FILLED') {
    const t = day.open + Math.floor((Math.min(o.filled, day.trade_end - 1) - day.open) / step) * step;
    if (t > last) continue;
    const buy = E.ACTIONS[o.action].side === 'BUY';
    marks.push({time: t + IST, position: buy ? 'belowBar' : 'aboveBar', shape: buy ? 'arrowUp' : 'arrowDown', color: buy ? '#2962ff' : '#ff6d00',
                text: `${o.forced ? 'SQ ' : ''}${buy ? 'B' : 'S'} ${o.qty}`});
  }
  marks.sort((a, b) => a.time - b.time);
  p.candles.setMarkers(marks);
  const ltp = ltpOf(sym), lastClose = bars.length ? bars[bars.length - 1][4] : null;
  const lineColor = lastClose == null || ltp / 100 >= (bars.length > 1 ? bars[bars.length - 2][4] : bars[0][1]) ? '#26a69a' : '#ef5350';
  if (p.priceLine) p.candles.removePriceLine(p.priceLine);
  p.priceLine = ltp ? p.candles.createPriceLine({price: ltp / 100, color: lineColor, lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: ''}) : null;
  const [qb, qs] = quickBox.querySelectorAll('.q');                // Kite-style prices: a fill now would be near these
  if (ltp) {
    const b = E.slipped(ltp, 'BUY', cal.slippage_bps), s = E.slipped(ltp, 'SELL', cal.slippage_bps);
    qb.firstChild.textContent = (b / 100).toFixed(2); qs.firstChild.textContent = (s / 100).toFixed(2);
    quickBox.querySelector('.q-spread').textContent = ((b - s) / 100).toFixed(2);
  }
  qb.disabled = qs.disabled = !canTrade;
  paintLegend(p, sym);
}

function paintLegend(p, sym) {
  const box = p.el.querySelector('.px-legend'), st = sym && view && view.stocks[sym];
  if (!st) { box.innerHTML = ''; return; }
  const bars = chartBars(sym), step = stepOf(st);
  let i = bars.length - 1;
  if (p.hover) i = bars.findIndex(b => b[0] + IST === p.hover.time);
  const b = bars[i], prev = bars[i - 1];
  const label = INTERVALS.find(([s]) => s === step)[1] + (st.interval === 900 ? ' <span class="px-15">15-min data only</span>' : '');
  if (!b) { box.innerHTML = `<b>${esc(sym)}</b> · ${label} · NSE <span class="muted">no closed candle yet</span>`; return; }
  const chg = b[4] - (prev ? prev[4] : b[1]), pc = chg / (prev ? prev[4] : b[1]);
  const vw = (p.vwapData || []).find(x => x.time === b[0] + IST), vd = vw ? b[4] / vw.value - 1 : null;
  const c = chg >= 0 ? 'up' : 'dn', f = !p.hover && st.forming && st.forming[0] > b[0] ? st.forming : null;
  box.innerHTML = `<div><b>${esc(sym)}</b> · ${label} · NSE <span class="muted">${hm(b[0])}</span> ` +
    `<span>O<i class="${c}">${num(b[1], 2)}</i> H<i class="${c}">${num(b[2], 2)}</i> L<i class="${c}">${num(b[3], 2)}</i> C<i class="${c}">${num(b[4], 2)}</i> ` +
    `<i class="${c}">${chg >= 0 ? '+' : ''}${num(chg, 2)} (${pc >= 0 ? '+' : ''}${(pc * 100).toFixed(2)}%)</i></span></div>` +
    `<div class="muted">Volume <i class="${c}">${num(b[5], 0)}</i>` +
    (vw ? ` · <span title="The day's volume-weighted average price from 09:15, from the candles revealed so far">VWAP</span> ` +
      `<i class="px-vw">${num(vw.value, 2)}</i>close <i class="${vd >= 0 ? 'up' : 'dn'}">${vd >= 0 ? '+' : ''}${(vd * 100).toFixed(2)}%</i>` : '') +
    (f ? ` · LTP <b class="px-ltp">${num(f[1], 2)}</b> <span title="The candle now forming shows only its opening price: its high, low and close appear when it ends (no ticks are archived)">(${hm(f[0])} open)</span>` : '') + `</div>`;
}

// ------------------------------------------------------------------------------------------------ rendering
function render() {
  if (!state || !cal) return;
  const ph = E.phase(state.started ? state.clock : null, session());
  const live = state.started && !state.done && !dataError;
  $('start').disabled = running || state.done || !!dataError;
  $('start').textContent = state.started ? 'Resume' : 'Start';
  $('pause').disabled = !running;
  $('step').disabled = state.done || !!dataError || running;
  $('reset').disabled = false;
  $('retry').hidden = !dataError;
  const prev = playableNeighbour(-1), next = playableNeighbour(1);
  $('prevDay').disabled = !prev; $('nextDay').disabled = !next;
  paintClock();
  // account
  const sm = E.summary(state, ltps());
  const kpi = (id, v, c = '') => { const el = $(id); el.textContent = v; el.className = 'v ' + c; };
  kpi('kCash', rsMoney(sm.available)); kpi('kRes', rsMoney(sm.reserved)); kpi('kEq', rsMoney(sm.equity));
  kpi('kReal', signed(sm.realized), cls(sm.realized)); kpi('kOpen', signed(sm.open), cls(sm.open));
  kpi('kFees', rsMoney(sm.fees)); kpi('kNet', signed(sm.net), cls(sm.net));
  // radar
  const syms = unlocked();
  $('pxSlots').textContent = `${syms.length} / ${day.stocks}`;
  $('pxCards').innerHTML = syms.length ? syms.map(card).join('') :
    `<p class="px-wait">${state.started ? 'The radar is watching. It works on 15-minute bars, so the first alert can appear at 09:30.' :
      'Press Start. Companies appear here only when the radar alerts them, as they would have on the day.'}</p>`;
  const log = view ? view.alerts.slice().reverse() : [];
  $('pxLog').innerHTML = log.length ? log.map(logLine).join('') : '<li class="muted">No alerts yet.</li>';
  const others = view ? view.others.slice().reverse() : [];
  $('pxOthersCount').textContent = view ? view.othersTotal : 0;
  $('pxOthers').innerHTML = others.slice(0, 300).map(o => `<li><time>${hm(o.at)}</time> ${esc(o.symbol)} <span class="tag ${o.tier === 'BIG' ? 'big' : 'watch'}">${o.tier}</span> ${o.sign > 0 ? '↑' : '↓'}</li>`).join('') || '<li class="muted">None yet.</li>';
  // ticket
  const sel = $('tkSym'), keep = sel.value || cur();
  sel.innerHTML = syms.length ? syms.map(s => `<option value="${esc(s)}">${esc(s)}</option>`).join('') : '<option value="">— no alerted company yet —</option>';
  sel.value = cur() && syms.includes(cur()) ? cur() : syms.includes(keep) ? keep : (syms[0] || '');
  canTrade = live && syms.length > 0 && ph !== 'auction' && ph !== 'over';
  for (const id of ['tkBuy', 'tkSell', 'tkShort', 'tkCover', 'tkMax']) $(id).disabled = !canTrade;
  paintEstimate();
  // positions and orders
  $('pxPositions').innerHTML = sm.positions.length ? Z.table(['Company', 'Side', '#Shares', '#Average', '#Last', '#Open P&L', '#Blocked', ''],
    sm.positions.map(p => `<tr><td><button class="lnk" data-pick="${esc(p.symbol)}">${esc(p.symbol)}</button></td><td class="${p.side === 'LONG' ? 'up' : 'dn'}">${p.side}</td>` +
      `<td class="num">${num(p.qty, 0)}</td><td class="num">${rs(Math.round(p.avg))}</td><td class="num">${rs(p.ltp)}</td>` +
      `<td class="num ${cls(p.open)}">${signed(p.open)}</td><td class="num">${rsMoney(p.cost)}</td>` +
      `<td class="num"><button class="btn mini" data-exit="${esc(p.symbol)}" ${live && ph !== 'auction' ? '' : 'disabled'}>Exit all</button></td></tr>`), 'No open practice positions.')
    : '<p class="muted">No open practice positions.</p>';
  const orders = state.orders.slice().reverse();
  $('pxOrders').innerHTML = Z.table(['#', 'Placed', 'Company', 'Order', '#Shares', 'Status', 'Filled', '#Fill price', '#Charges', '#Net P&L', 'Note', ''],
    orders.map(o => `<tr><td>${o.id}</td><td>${hms(o.placed)}</td><td>${esc(o.symbol)}</td><td class="${E.ACTIONS[o.action].side === 'BUY' ? 'up' : 'dn'}">${E.ACTIONS[o.action].label}</td>` +
      `<td class="num">${num(o.qty, 0)}</td><td><span class="st ${o.status.toLowerCase()}">${o.status}</span></td><td>${o.filled ? hms(o.filled) : '—'}</td>` +
      `<td class="num">${o.price ? rs(o.price) : '—'}</td><td class="num">${o.status === 'FILLED' ? rs(o.fee) : '—'}</td>` +
      `<td class="num ${cls(o.net)}">${o.net == null ? '—' : signed(o.net)}</td><td class="note-cell">${esc([o.exit, o.note].filter(Boolean).join(' · ') || '')}</td>` +
      `<td>${o.status === 'PENDING' ? `<button class="btn mini" data-cancel="${o.id}">Cancel</button>` : ''}</td></tr>`), 'No practice orders yet.');
  $('csvDay').disabled = !state.orders.length;
  $('csvAll').disabled = !Object.values(store.days).some(s => s.orders.length);
  state.panes = panes.slice(); state.active = active;  // saved with the day, so its charts come back as they were
  paintLayout(); paintIntervals(); paintSrc(); drawCharts();
}

function card(sym) {
  const st = view.stocks[sym], alerts = view.alerts.filter(a => a.symbol === sym);
  const first = alerts[0], last = alerts[alerts.length - 1] || {};
  const big = alerts.some(a => a.tier === 'BIG' && a.kind === 'shock');
  const p = ltpOf(sym), ref = last.close ? E.paise(last.close) : null;
  const since = p && ref ? (p - ref) / ref : null;
  const pos = state.positions[sym];
  const detail = last.kind === 'reversal' ? `${esc(last.label)} · fell back ${last.retraced != null ? Math.round(last.retraced * 100) + '%' : ''} of the rise` :
    `${esc(last.label || '')} · ${last.residual_bps > 0 ? '+' : ''}${num(last.residual_bps, 1)} bp vs market · z ${num(last.z, 1)} · volume ${num(last.rvol, 1)}× usual · ₹${num(last.open, 2)} → ₹${num(last.close, 2)}`;
  const pane = panes.indexOf(sym);
  return `<button type="button" class="px-card${pane >= 0 ? ' on' : ''}" data-pick="${esc(sym)}" aria-pressed="${pane >= 0}">` +
    `<span class="row1"><b>${esc(sym)}</b><span class="tag ${big ? 'big' : 'watch'}">${big ? 'BIG' : 'WATCH'}</span>` +
    (pane >= 0 && ui.layout > 1 ? `<span class="tag chart${pane === active ? ' act' : ''}">CHART ${pane + 1}</span>` : '') +
    `<span class="${first && first.sign > 0 ? 'up' : 'dn'}">${first && first.sign > 0 ? '▲ up' : '▼ down'}</span>` +
    `<span class="muted">first alert ${hm(st.unlocked_at)}</span>${pos ? `<span class="tag pos ${pos.side === 'LONG' ? 'long' : 'short'}">${pos.side} ${num(pos.qty, 0)}</span>` : ''}</span>` +
    `<span class="name muted">${esc(st.name)}</span>` +
    `<span class="detail">${hm(last.at)} · ${detail}</span>` +
    `<span class="row3"><span>Last ${rs(p)}</span><span class="${cls(since)}">${since == null ? '' : `${since >= 0 ? '+' : ''}${(since * 100).toFixed(2)}% since the last alert`}</span>` +
    `<span class="muted">${st.interval === 900 ? '15-minute candles only' : '1-minute candles'} · ${alerts.length} alert${alerts.length === 1 ? '' : 's'}</span>` +
    `<span class="origin" title="Rebuilt from the archived 15-minute candles with the radar's own rules. The live radar has saved its alerts only since 7 Dec 2026, so none of these was recorded live.">rebuilt</span></span></button>`;
}

function logLine(a) {
  const what = a.kind === 'reversal' ? `<span class="tag rev">REVERSAL WATCH</span> price-only, experimental` :
    `<span class="tag ${a.tier === 'BIG' ? 'big' : 'watch'}">${a.tier}</span> ${a.sign > 0 ? '▲' : '▼'} ${a.residual_bps > 0 ? '+' : ''}${num(a.residual_bps, 1)} bp · z ${num(a.z, 1)} · ${num(a.rvol, 1)}× vol`;
  return `<li><time>${hm(a.at)}</time> <button class="lnk" data-pick="${esc(a.symbol)}">${esc(a.symbol)}</button> ${what} <span class="origin">${a.origin === 'live' ? 'seen live' : 'rebuilt'}</span></li>`;
}

function paintEstimate() {
  const sym = $('tkSym').value, q = Number($('tkQty').value), p = ltpOf(sym);
  if (!sym || !p) { $('tkEst').textContent = 'Orders fill at the open of the next candle, 3 bp against you, with MIS charges.'; return; }
  const pos = state.positions[sym];
  const buyPx = E.slipped(p, 'BUY', cal.slippage_bps), sellPx = E.slipped(p, 'SELL', cal.slippage_bps);
  let txt = `${sym} last ${rs(p)} · at that price a buy would fill near ${rs(buyPx)}, a sell near ${rs(sellPx)}`;
  if (Number.isSafeInteger(q) && q > 0) {                 // the likely order: selling a long, else buying
    const side = pos && pos.side === 'LONG' ? 'SELL' : 'BUY', px = side === 'SELL' ? sellPx : buyPx;
    txt += ` · ${side === 'SELL' ? 'selling' : 'buying'} ${num(q, 0)} ≈ ${rs(px * q)} + ${rs(E.charges(cal.fees, side, px, q))} charges`;
  }
  if (pos) txt += ` · you are ${pos.side.toLowerCase()} ${num(pos.qty, 0)}`;
  $('tkEst').textContent = txt;
}

function paintClock() {
  if (!state || !day) return;
  $('pxClock').textContent = state.started ? hms(state.clock) : hms(day.open);
  const ph = E.phase(state.started ? state.clock : null, session());
  const words = {before: `Ready · opens ${hm(day.open)} IST`, open: running ? `Market open · ${ui.speed}× speed` : 'Market open · paused',
    'exits-only': 'No new positions after 15:10 · exits until 15:15', auction: '15:15: continuous trading over · closing auction until 15:30',
    over: 'Session over'};
  $('pxPhase').textContent = words[ph] || '';
  $('pxDate').textContent = `${dayLabel(day.day)} 2026`;
}

/** Chart a company (radar card, order-row company box, position link): if a chart already shows it, that chart becomes
    active; otherwise it replaces the active chart's company. */
function show(sym) {
  if (!sym || !state) return;
  const i = panes.indexOf(sym);
  if (i >= 0) active = i; else panes[active] = sym;
  render(); save();
}
function activate(i) { if (state && i !== active && i >= 0 && i < panes.length) { active = i; render(); save(); } }

/** 1 to 4 charts at once. Companies already charted stay (the active one always); empty charts take the other alerted
    companies in alert order. */
function setLayout(n) {
  if (!LAYOUTS.includes(n) || n === ui.layout) return;
  const keep = cur(), next = panes.filter(Boolean).slice(0, n);
  if (keep && !next.includes(keep)) next[n - 1] = keep;
  panes = Array.from({length: n}, (_, i) => next[i] || null);
  active = keep ? panes.indexOf(keep) : 0;
  ui.layout = n;
  buildPanes();
  if (state) { fillPanes(); render(); }
  save();
}

function fillPanes() {                                // empty charts take alerted companies not yet charted, in alert order
  const waiting = unlocked().filter(s => !panes.includes(s));
  for (let i = 0; i < panes.length && waiting.length; i++) if (!panes[i]) panes[i] = waiting.shift();
}

/** Newly alerted companies go on empty charts first. If the replay pauses for the alert and no chart is empty, the
    first one replaces a chart with no open position or waiting order (the active chart first). Returns the chart of
    fresh[0], or -1 when it is only on its card. */
function placeNew(fresh, stop) {
  fillPanes();
  let at = panes.indexOf(fresh[0]);
  if (at < 0 && stop) {
    const free = [active, ...panes.keys()].find(i => !busy(panes[i]));
    if (free != null) { panes[free] = fresh[0]; at = free; }
  }
  if (stop && at >= 0) active = at;
  return at;
}
function busy(sym) { return !!sym && (!!state.positions[sym] || state.orders.some(o => o.symbol === sym && o.status === 'PENDING')); }

function restorePanes() {                             // the day's saved charts, fitted to the number of charts chosen now
  const n = ui.layout, raw = Array.isArray(state.panes) ? state.panes : state.selected ? [state.selected] : [];
  const list = raw.map((s, i) => typeof s === 'string' && raw.indexOf(s) === i ? s : null);
  const keep = list[state.active] || list.find(Boolean) || null;
  if (list.length === n) panes = list;
  else {
    const next = list.filter(Boolean).slice(0, n);
    if (keep && !next.includes(keep)) next[n - 1] = keep;
    panes = Array.from({length: n}, (_, i) => next[i] || null);
  }
  active = keep ? panes.indexOf(keep) : Math.min(Number(state.active) || 0, n - 1);
}

let ivHtml = '';
function paintIntervals() {                           // one candle length for every chart; 15-minute-only companies stay 15m
  const shown = panes.map(s => s && view && view.stocks[s]).filter(Boolean);
  const minute = !shown.length || shown.some(st => st.interval !== 900);
  const html = INTERVALS.map(([s, l]) => {
    const on = minute ? s === ui.interval : s === 900;
    return `<button data-iv="${s}" class="${on ? 'on' : ''}" ${!minute && s !== 900 ? 'disabled' : ''}>${l}</button>`;
  }).join('');
  if (html !== ivHtml) { $('pxIntervals').innerHTML = html; ivHtml = html; }   // left alone while unchanged, so clicks land
}

function paintSrc() {                                 // where the active chart's candles come from
  const sym = cur(), st = sym && view && view.stocks[sym];
  $('pxSrc').textContent = !st ? '' : (ui.layout > 1 ? `Chart ${active + 1} · ${sym}: ` : '') + st.source +
    (st.interval === 900 ? ` · only 15-minute candles for this company-day (${st.checks.fallback || 'see data checks'}); no movement inside a candle is shown`
                         : ' · each candle appears when its minute closes; nothing inside a minute is shown (no ticks in the archive)');
}

function paintLayout() {
  for (const b of $('pxLayout').querySelectorAll('[data-layout]')) b.classList.toggle('on', Number(b.dataset.layout) === ui.layout);
}

function flash(syms) {
  requestAnimationFrame(() => syms.forEach(s => { const el = document.querySelector(`.px-card[data-pick="${CSS.escape(s)}"]`); if (el) el.classList.add('new'); }));
}

// ------------------------------------------------------------------------------------------------ export, about
function download(name, text) {
  const url = URL.createObjectURL(new Blob([text], {type: 'text/csv'}));
  const a = document.createElement('a'); a.href = url; a.download = name; document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

function renderAbout() {
  const m = cal.meta, ready = cal.days.filter(d => d.status === 'ready').length, partial = cal.days.filter(d => d.status === 'partial');
  const minuteStocks = cal.days.reduce((a, d) => a + (d.minute_stocks || 0), 0), stocks = cal.days.reduce((a, d) => a + (d.stocks || 0), 0);
  const off = cal.days.filter(d => d.status === 'unavailable' || d.status === 'holiday');
  $('pxAboutBody').innerHTML =
    `<h4>What you see</h4><p>Each practice day replays one real NSE session from 09:15 to 15:30 IST. The clock runs at the speed you choose (1× is real time). ` +
    `A company and its chart appear only when the radar alerts it; its chart then shows the session so far, one closed candle at a time. ` +
    `The page asks the server for data up to the replay clock only, so later candles, alerts and prices are not in this browser.</p>` +
    `<h4>How the four companies were chosen (selection bias)</h4><p>${esc(m.selection)}</p>` +
    `<h4>Alerts: rebuilt, not recorded live</h4><p>Every alert here was rebuilt from the archived 15-minute candles with the radar's own rules ` +
    `(bigplayer.scan: move against the market ≥ 30 bp, z ≥ 3 and volume ≥ 2.5× usual; BIG at ≥ 100 bp, z ≥ 8 and ≥ 6×), timed at the close of its 15-minute bar. ` +
    `The live radar has saved its alerts only since 7 Dec 2026, so none of these days has a live record to compare with. Price and volume cannot say who traded: no alert names a buyer or seller.</p>` +
    `<h4>Fills, charges and the end of the day</h4><p>${esc(m.fills)}</p>` +
    `<h4>Data coverage</h4><p>${ready} full days and ${partial.length} days with one company on 15-minute candles only, ${stocks} company-days in all, ` +
    `${minuteStocks} of them on Upstox's 1-minute candles (each checked: 375 candles from 09:15 to 15:29, and their 15-minute sums matched to the radar's own archive). ` +
    `Not playable: ${off.map(d => `${dayLabel(d.day)} (${d.status === 'holiday' ? 'NSE holiday' : 'Muhurat special session'})`).join(', ')}. ` +
    `No ticks or order books exist for these days, so nothing inside a candle is shown or used.</p>` +
    (partial.length ? `<p>15-minute-only company-days: ${partial.map(d => esc(dayLabel(d.day) + ': ' + d.note)).join(' · ')}</p>` : '') +
    `<h4>Practice only</h4><p>Orders here never reach a broker, the paper fleet or the P&amp;L page. They are kept in this browser (localStorage) and can be exported as CSV. ` +
    `Practice results show how you traded these days, not that a strategy makes money.</p>` +
    `<h4>Charts</h4><p>Show 1, 2, 3 or 4 charts at once with the Charts buttons above the chart. Each new radar company goes on the next ` +
    `empty chart; when none is empty and the replay pauses for an alert, it replaces a chart with no open position or waiting order. ` +
    `Click a chart to make it active (blue edge): the order row and Next candle follow it, and a radar card shows its company there ` +
    `(or makes its chart active if it is already shown). The candle length and the zoom buttons apply to every chart; each chart has ` +
    `its own BUY / SELL buttons, using the quantity in the order row.</p>` +
    `<h4>Keys</h4><p>Space: start / pause · → or N: next candle.</p>`;
}

// ------------------------------------------------------------------------------------------------ events
$('day').addEventListener('change', e => openDay(e.target.value));
$('prevDay').addEventListener('click', () => { const d = playableNeighbour(-1); if (d) openDay(d.day); });
$('nextDay').addEventListener('click', () => { const d = playableNeighbour(1); if (d) openDay(d.day); });
$('start').addEventListener('click', start);
$('pause').addEventListener('click', () => { pause(); status(`Paused at ${hms(state.clock)} IST.`); save(); });
$('step').addEventListener('click', step);
$('reset').addEventListener('click', resetDay);
$('retry').addEventListener('click', () => { dataError = null; status('Loading the replay data again…'); fetchData(true); });
$('pxFatalRetry').addEventListener('click', () => location.reload());
$('speed').innerHTML = SPEEDS.map(s => `<option value="${s}">${s}×${s === 1 ? ' (real time)' : ''}</option>`).join('');
$('speed').value = String(ui.speed);
$('speed').addEventListener('change', e => { ui.speed = Number(e.target.value); lastWall = performance.now(); save(); paintClock(); });
$('autoPause').checked = !!ui.autoPause;
$('autoPause').addEventListener('change', e => { ui.autoPause = e.target.checked; save(); });
$('pxIntervals').addEventListener('click', e => { const b = e.target.closest('[data-iv]'); if (!b || b.disabled) return; ui.interval = Number(b.dataset.iv); save(); paneViews.forEach(p => { p.key = ''; }); render(); });
$('pxLayout').addEventListener('click', e => { const b = e.target.closest('[data-layout]'); if (b) setLayout(Number(b.dataset.layout)); });
const allCharts = () => paneViews.map(p => p.chart).filter(Boolean);   // the chart tools act on every chart
$('fit').addEventListener('click', () => allCharts().forEach(c => c.timeScale().fitContent()));
$('live').addEventListener('click', () => allCharts().forEach(c => c.timeScale().scrollToRealTime()));
$('zoomIn').addEventListener('click', () => zoom(1.25));
$('zoomOut').addEventListener('click', () => zoom(0.8));
function zoom(f) { for (const c of allCharts()) { const ts = c.timeScale(); ts.applyOptions({barSpacing: Math.max(2, Math.min(40, ts.options().barSpacing * f))}); } }
$('pxCharts').addEventListener('pointerdown', e => { const el = e.target.closest('[data-pane]'); if (el) activate(Number(el.dataset.pane)); });
$('pxCharts').addEventListener('click', e => { const q = e.target.closest('[data-quick]'); if (q && !q.disabled) quick(q.dataset.quick, Number(q.closest('[data-pane]').dataset.pane)); });
$('tkSym').addEventListener('change', e => { if (e.target.value) show(e.target.value); });
$('tkQty').addEventListener('input', paintEstimate);
$('tkBuy').addEventListener('click', () => placeOrder('BUY'));
$('tkSell').addEventListener('click', () => placeOrder('SELL'));
$('tkShort').addEventListener('click', () => placeOrder('SHORT'));
$('tkCover').addEventListener('click', () => placeOrder('COVER'));
$('tkMax').addEventListener('click', () => {
  const sym = $('tkSym').value, pos = state.positions[sym];
  const q = pos ? pos.qty : E.maxQty(state, ltpOf(sym), 'BUY', cal.fees, cal.slippage_bps);
  $('tkQty').value = Math.max(1, q); paintEstimate();
  feedback(pos ? `Quantity set to your whole ${pos.side.toLowerCase()} position.` : `Largest buy the free cash allows now: ${num(q, 0)} shares.`);
});
document.addEventListener('click', e => {
  const pick = e.target.closest('[data-pick]'); if (pick) show(pick.dataset.pick);
  const ex = e.target.closest('[data-exit]');
  if (ex) { const p = state.positions[ex.dataset.exit]; if (p) placeOrder(p.side === 'LONG' ? 'SELL' : 'COVER', p.symbol, p.qty); }
  const c = e.target.closest('[data-cancel]');
  if (c && E.cancel(state, Number(c.dataset.cancel))) { feedback('Order cancelled.'); save(); render(); }
});
$('csvDay').addEventListener('click', () => download(`avyakta-practice-${day.day}.csv`, E.toCSV([state])));
$('csvAll').addEventListener('click', () => download('avyakta-practice-all-days.csv', E.toCSV(Object.values(store.days).filter(s => s.orders.length).sort((a, b) => a.day.localeCompare(b.day)))));
document.addEventListener('keydown', e => {
  if (e.target.closest('input, select, textarea, [contenteditable]') || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.code === 'Space') { e.preventDefault(); running ? pause() : start(); }
  else if (e.key === 'ArrowRight' || e.key === 'n' || e.key === 'N') { e.preventDefault(); step(); }
});
document.addEventListener('visibilitychange', () => {
  if (document.hidden && running && ui.speed > 1) { pause(); status(`Paused at ${hms(state.clock)} IST while the tab was hidden (speeds above 1× pause in the background).`); save(true); }
});

buildPanes();
boot();

// ------------------------------------------------------------------------------------------------ /?symbol=X
// Stock links across the site (Markets, Scanner, Live, Flow, P&L) open /?symbol=X: the original Desk chart.
function stockDetail() {
  const t = document.getElementById('stockDetail');
  document.getElementById('practice').replaceWith(t.content.cloneNode(true));
  const load = src => new Promise((res, rej) => { const s = document.createElement('script'); s.src = src; s.onload = res; s.onerror = rej; document.body.append(s); });
  load('/chart-measure.js').then(() => load('/desk.js')).catch(() => {
    const p = document.createElement('p'); p.className = 'note'; p.textContent = 'Could not load the stock chart. Reload to try again.';
    document.querySelector('main').prepend(p);
  });
}
})();
