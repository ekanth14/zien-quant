/* Avyakta Desk: one NSE stock, closed bars, EMAs + VWAP, volume, RSI, MACD, rule votes and flow. */
(() => {
'use strict';
const {$, num, pct, money, when, esc, cls, kv, table, api} = Z;
Z.header('DESK');
const q = new URLSearchParams(location.search);
let symbol = (q.get('symbol') || 'RELIANCE').toUpperCase(), interval = q.get('interval') || '1d', last = null;
const IST = 19800;   // lightweight-charts shows UTC; shift so the axis reads Indian time
const base = el => ({width: el.clientWidth, height: el.clientHeight, layout: {background: {color: 'transparent'}, textColor: '#8b919e',
  fontFamily: 'Consolas, monospace', fontSize: 10, attributionLogo: false},
  grid: {vertLines: {color: 'rgba(220,225,235,0.05)'}, horzLines: {color: 'rgba(220,225,235,0.05)'}},
  rightPriceScale: {borderColor: 'rgba(220,225,235,0.16)', minimumWidth: 70}, timeScale: {borderColor: 'rgba(220,225,235,0.16)', timeVisible: true}});
const charts = {};
let measure = null;   // chart measurement tool (chart-measure.js); reads the chart only
function chart(id) {
  if (charts[id]) return charts[id];
  const el = $(id), c = LightweightCharts.createChart(el, base(el));
  new ResizeObserver(() => c.applyOptions({width: el.clientWidth})).observe(el);
  charts[id] = {c, series: []};
  return charts[id];
}
function reset(id) { const ch = chart(id); ch.series.forEach(s => ch.c.removeSeries(s)); ch.series = []; return ch; }

let synced = false, syncing = false;
function syncPanes() {   // keep the four panes scrolled together (subscribed once, guarded against ping-pong)
  if (synced) return;
  synced = true;
  const all = ['price', 'vol', 'rsi', 'macd'].map(id => charts[id].c);
  all.forEach(c => c.timeScale().subscribeVisibleLogicalRangeChange(range => {
    if (!range || syncing) return;
    syncing = true;
    all.forEach(o => { if (o !== c) o.timeScale().setVisibleLogicalRange(range); });
    syncing = false;
  }));
}

function draw(d, keep = false) {
  const bars = d.bars, T = b => b.t + IST;
  const kept = keep && charts.price ? charts.price.c.timeScale().getVisibleLogicalRange() : null;   // live refresh keeps the zoom
  Object.values(charts).forEach(x => x.c.applyOptions({timeScale: {secondsVisible: interval === '30s'}}));
  const p = reset('price');
  const candles = p.c.addCandlestickSeries({upColor: '#2ee6a6', downColor: '#ff5d7d', borderVisible: false, wickUpColor: '#2ee6a6', wickDownColor: '#ff5d7d'});
  const candleData = bars.map(b => ({time: T(b), open: b.o, high: b.h, low: b.l, close: b.c}));
  candles.setData(candleData);
  p.series.push(candles);
  if (window.ZMeasure) { measure = measure || ZMeasure.create($('price')); measure.bind(p.c, candles, candleData, symbol + '|' + interval); }
  for (const [k, color] of [['ema20', '#ffc56b'], ['ema50', '#6aa8ff'], ['ema200', '#b18cff'], ['vwap', '#4fe3ff']]) {
    const s = p.c.addLineSeries({color, lineWidth: k === 'vwap' ? 1 : 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false});
    s.setData(bars.filter(b => b[k] != null).map(b => ({time: T(b), value: b[k]})));
    p.series.push(s);
  }
  // A blank point where an indicator has no value yet (RSI's first 14 bars, MACD's first 25): the panes scroll together by
  // bar number, so a pane that skipped them drew every value that many bars too far left.
  const point = (b, k, extra) => b[k] == null ? {time: T(b)} : {time: T(b), value: b[k], ...extra};
  const v = reset('vol');
  const vs = v.c.addHistogramSeries({priceFormat: {type: 'volume'}, priceLineVisible: false});
  vs.setData(bars.map(b => ({time: T(b), value: b.v, color: b.c >= b.o ? 'rgba(46,230,166,.45)' : 'rgba(255,93,125,.45)'})));
  v.series.push(vs);
  const r = reset('rsi');
  const rs = r.c.addLineSeries({color: '#b18cff', lineWidth: 2, priceLineVisible: false});
  rs.setData(bars.map(b => point(b, 'rsi')));
  for (const lvl of [30, 70]) rs.createPriceLine({price: lvl, color: 'rgba(220,225,235,.25)', lineStyle: 2, lineWidth: 1, axisLabelVisible: false});
  r.series.push(rs);
  const m = reset('macd');
  const mh = m.c.addHistogramSeries({priceLineVisible: false});
  mh.setData(bars.map(b => point(b, 'hist', {color: b.hist >= 0 ? 'rgba(46,230,166,.5)' : 'rgba(255,93,125,.5)'})));
  const ml = m.c.addLineSeries({color: '#6aa8ff', lineWidth: 1, priceLineVisible: false, lastValueVisible: false});
  ml.setData(bars.map(b => point(b, 'macd')));
  const sl = m.c.addLineSeries({color: '#ffc56b', lineWidth: 1, priceLineVisible: false, lastValueVisible: false});
  sl.setData(bars.map(b => point(b, 'signal')));
  m.series.push(mh, ml, sl);
  syncPanes();
  p.c.timeScale().setVisibleLogicalRange(kept || {from: Math.max(0, bars.length - 160), to: bars.length + 2});
  const lb = bars.at(-1);
  $('rsi-v').textContent = lb.rsi == null ? '' : num(lb.rsi, 1);
  $('macd-v').textContent = lb.macd == null ? '' : `${num(lb.macd, 2)} / ${num(lb.signal, 2)}`;
  $('src').textContent = (d.behind ? 'OLD BARS · ' : d.status ? `${d.status.toUpperCase()} · ` : '') + `${d.count} closed bars · ${d.source}` +
    (d.method && d.method !== 'exchange candles' ? ` (${d.method.replace('_', ' ')})` : '') + ` · last bar ${when(lb.t)}` + (LIVE[interval] ? ' · live, refreshing' : '');
}

/** Bars from before the last session, or (while NSE is open) more than two bars late: not today's price. */
const isOld = b => !!b && !!(b.behind || b.status === 'Stale');
/** "22 Dec" for a daily or weekly bar, else "22 Dec, 15:10": the moment that bar closed. */
function barWhen(b) {
  const x = when(['1d', '1wk'].includes(interval) ? b.bars.at(-1).t : b.last_bar_end).replace(' IST', '');
  return ['1d', '1wk'].includes(interval) ? x.split(',')[0] : x;
}

function side(d, b) {
  const lb = d.chart.at(-1) || {}, old = isOld(b), at = b ? barWhen(b).toUpperCase() : '';
  $('title').textContent = d.symbol;
  $('meta').textContent = `NSE · ${interval.toUpperCase()} · closed bars · ${d.source}`;
  $('quote').innerHTML = `<div><span class="${old ? 'warn' : ''}">LAST CLOSE${at ? ' · ' + esc(at) : ''}</span><b class="bigpx ${old ? 'muted' : ''}">${money(d.price)}</b></div>` +
    `<div><span>CHANGE (LAST BAR)</span><b class="${old ? 'muted' : cls(d.change)}">${pct(d.change)}</b></div>` +
    `<div><span>RULE BIAS${old ? ' · OLD BARS' : ''}</span><b class="${old ? 'muted' : d.rule_bias === 'BUY' ? 'up' : d.rule_bias === 'SELL' ? 'dn' : ''}">${esc(d.rule_bias)}</b></div>` +
    `<div><span>WEIGHTED SCORE</span><b>${num(d.score, 2)}</b></div>` +
    `<div><span>EMA 20 / 50 / 200</span><b>${num(lb.ema20, 1)} / ${num(lb.ema50, 1)} / ${num(lb.ema200, 1)}</b></div>`;
  $('old-bars').hidden = !old;
  $('old-bars').textContent = old ? `These bars stop at ${barWhen(b)}: not the current price. ` + (LIVE[interval] || interval === '1d'
    ? 'The page keeps looking for newer ones.' : 'The chart feed is fetching newer ones (usually 10 to 30 seconds); the page looks again every 5 seconds.') : '';
  $('votes').innerHTML = table(['Model', '#Vote', '#Weight'], d.votes.map(m =>
    `<tr><td>${esc(m.name)}</td><td class="num ${m.vote > 0 ? 'up' : m.vote < 0 ? 'dn' : ''}">${m.vote == null ? '—' : m.vote > 0 ? '+1' : m.vote}</td><td class="num">${esc(m.weight)}</td></tr>`)) +
    kv('Weighted score', num(d.score, 3)) + kv('Rule bias', d.rule_bias);
  const f = d.flow || {}, o = d.overlay || {};
  $('flow').innerHTML = kv('Bulk-volume VPIN', num(f.vpin, 3)) + kv('VPIN percentile', pct(f.percentile, 0)) +
    kv('Toxic flow', f.toxic ? 'yes' : 'no', f.toxic ? 'dn' : '') + kv('Volatility vs 1y', f.vol_ratio == null ? '—' : num(f.vol_ratio, 2) + '×') +
    kv('Risk-size multiplier', num(f.multiplier, 2) + '×') + kv('Veto-only decision', o.action ?? d.rule_bias) +
    Object.entries(o.votes || {}).map(([k, v]) => kv(k, v)).join('') +
    `<p class="note">The multiplier only shrinks size (toxic flow or high volatility); it never adds trades. Decision models can veto, never initiate.</p>`;
  const fl = d.fleet || {};
  $('agents').innerHTML = kv('Last heartbeat', when(fl.stamp)) + table(['Agent', 'State', 'Last event'],
    Object.entries(fl.agents || {}).map(([n, a]) => `<tr><td>${esc(n)}</td><td>${esc(a.state)}</td><td>${esc(when(a.last))}</td></tr>`),
    'No fleet heartbeat yet: start the paper fleet on the System page.');
}

async function analytics() {
  const asked = symbol;
  try {
    const a = await api(`analytics?symbol=${encodeURIComponent(symbol)}`), g = a.garch || {};
    if (asked !== symbol) return;
    const share = (v, d = 1) => v == null ? '—' : (v * 100).toFixed(d) + '%';
    const tile = (k, v, c = '') => `<div><span>${k}</span><b class="${c}">${v}</b></div>`;
    $('qa').innerHTML = tile('BETA (1Y)', num(a.beta, 2)) + tile('CORRELATION 1Y / 60D', `${num(a.corr_252, 2)} / ${num(a.corr_60, 2)}`) +
      tile('REL. STRENGTH 63D', pct(a.rel_strength_63, 1), cls(a.rel_strength_63)) +
      tile('VOLATILITY 21D / 63D / 1Y', `${share(a.vol_21, 0)} / ${share(a.vol_63, 0)} / ${share(a.vol_252, 0)}`) +
      tile('GARCH NEXT-DAY VOL', g.next_vol_annual == null ? '—' : `${share(g.next_vol_annual, 0)} (α ${g.alpha} β ${g.beta})`) +
      tile('VaR / CVaR 95% (1D)', `${pct(a.var95, 2)} / ${pct(a.cvar95, 2)}`, 'dn') +
      tile('FROM 1Y HIGH', pct(a.from_high_252, 1), cls(a.from_high_252)) + tile('MAX DRAWDOWN 1Y', pct(a.max_dd_252, 1), 'dn') +
      tile('HURST', num(a.hurst, 2)) + tile('SHARPE 1Y', num(a.sharpe_252, 2), cls(a.sharpe_252)) +
      tile('HALF-KELLY (B&H)', a.half_kelly == null ? '—' : share(a.half_kelly, 0)) +
      tile('AMIHUD / ₹1 CR', a.amihud_per_cr == null ? '—' : a.amihud_per_cr.toExponential(2)) +
      tile('DELIVERY % LAST / 20D', a.delivery_last == null ? '—' : `${num(a.delivery_last, 1)} / ${num(a.delivery_avg20, 1)}`);
  } catch (e) { if (asked === symbol) $('qa').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
}

/** Old or missing bars: the chart feed fetches them in 10 to 30 seconds, so look again every 5 s (for 2 minutes, then with
    the page's usual minute) and reload once a newer bar is there. */
let oldTimer = null, oldTries = 0;
function recheck(seen) {
  clearTimeout(oldTimer);
  if (LIVE[interval] || oldTries >= 24) return;
  const key = symbol + '|' + interval;
  oldTimer = setTimeout(async () => {
    if (key !== symbol + '|' + interval) return;
    if (!document.hidden) {
      oldTries++;
      try {
        const b = await api(`candles?symbol=${encodeURIComponent(symbol)}&interval=${interval}&limit=60`);
        if (key !== symbol + '|' + interval) return;
        if (b.bars.at(-1).t !== seen) return load();
      } catch { /* none yet */ }
    }
    recheck(seen);
  }, 5000);
}

async function load() {
  const key = symbol + '|' + interval;
  history.replaceState(null, '', `/?symbol=${encodeURIComponent(symbol)}&interval=${interval}`);
  $('symbol').value = symbol;
  document.querySelectorAll('#intervals button').forEach(b => b.classList.toggle('on', b.dataset.iv === interval));
  $('src').textContent = 'Loading…';
  try {
    const [desk, bars] = await Promise.all([api(`desk?symbol=${encodeURIComponent(symbol)}&interval=${interval}`),
                                            api(`candles?symbol=${encodeURIComponent(symbol)}&interval=${interval}&limit=800`)]);
    if (key !== symbol + '|' + interval) return;          // another stock or interval was chosen while this one loaded
    last = [desk, bars]; side(desk, bars); draw(bars); analytics();
    if (isOld(bars)) recheck(bars.bars.at(-1).t); else { clearTimeout(oldTimer); oldTries = 0; }
  } catch (e) {
    if (key !== symbol + '|' + interval) return;
    $('title').textContent = symbol; $('meta').textContent = `NSE · ${interval.toUpperCase()}`;
    last = null; ['quote', 'votes', 'flow', 'rsi-v', 'macd-v', 'old-bars'].forEach(id => { $(id).innerHTML = ''; });   // never the previous stock's numbers
    analytics(); if (interval !== '1d' && interval !== '1wk') recheck(null);
    $('src').textContent = interval === '30s'
      ? '30-second bars are built live from real-time quotes while NSE is open (09:15–15:30 IST). The first bars appear about a minute after the open; this page refreshes by itself.'
      : interval === '1m' ? 'Fetching 1-minute bars through the chart feed (about 30 seconds). This page refreshes by itself.'
      : ['5m', '15m', '1h'].includes(interval) ? 'Fetching these bars from your broker through the chart feed (about 30 seconds). This page refreshes by itself.'
      : e.message + (interval !== '1d' ? ' — try the 1D interval, or wait for the backfill.' : ' — run the universe backfill on the System page.');
    ['price', 'vol', 'rsi', 'macd'].forEach(reset);
  }
}

// 30s / 1m: live intervals refresh in place (bars only; the zoom is kept). Paused while the tab is hidden.
const LIVE = {'30s': 5000, '1m': 20000};
let liveTimer = null;
async function refreshLive() {
  clearTimeout(liveTimer);
  if (!LIVE[interval]) return;
  liveTimer = setTimeout(refreshLive, LIVE[interval]);
  if (document.hidden) return;
  const key = symbol + '|' + interval;
  try {
    const [desk, bars] = await Promise.all([api(`desk?symbol=${encodeURIComponent(symbol)}&interval=${interval}`),
                                            api(`candles?symbol=${encodeURIComponent(symbol)}&interval=${interval}&limit=800`)]);
    if (key !== symbol + '|' + interval) return;
    if (charts.price && charts.price.series.length) { last = [desk, bars]; side(desk, bars); draw(bars, true); } else load();
  } catch { /* still waiting for the first bars */ }
}

$('intervals').innerHTML = ['30s', '1m', '5m', '15m', '1h', '1d', '1wk'].map(iv => `<button data-iv="${iv}">${iv.toUpperCase()}</button>`).join('');
$('intervals').addEventListener('click', e => { const b = e.target.closest('button'); if (b) { interval = b.dataset.iv; oldTries = 0; load(); refreshLive(); } });
$('symbol').addEventListener('change', () => { const v = $('symbol').value.trim().toUpperCase(); if (/^[A-Z0-9&-]{1,24}$/.test(v)) { symbol = v; oldTries = 0; load(); } });
api('markets').then(m => {
  $('symbols').innerHTML = m.rows.filter(r => r.universe_rank).sort((a, b) => a.universe_rank - b.universe_rank)
    .map(r => `<option value="${esc(r.symbol)}">${esc(r.name)}</option>`).join('');
}).catch(() => {});
Z.on(k => { if (k === 'units' && last) side(...last); });
load(); refreshLive();
setInterval(() => { if (!LIVE[interval] && !document.hidden && document.activeElement !== $('symbol')) load(); }, 60000);
})();
