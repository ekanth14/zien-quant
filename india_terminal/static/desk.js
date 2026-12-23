/* ZILLERS India Desk: one NSE stock, closed bars, EMAs + VWAP, volume, RSI, MACD, rule votes and flow. */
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
function chart(id) {
  if (charts[id]) return charts[id];
  const el = $(id), c = LightweightCharts.createChart(el, base(el));
  new ResizeObserver(() => c.applyOptions({width: el.clientWidth})).observe(el);
  charts[id] = {c, series: []};
  return charts[id];
}
function reset(id) { const ch = chart(id); ch.series.forEach(s => ch.c.removeSeries(s)); ch.series = []; return ch; }

let ruler = null, shown = null;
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
  candles.setData(bars.map(b => ({time: T(b), open: b.o, high: b.h, low: b.l, close: b.c})));
  p.series.push(candles);
  shown = {chart: p.c, series: candles, times: bars.map(b => b.t)};
  if (!ruler) { ruler = Z.measure($('price'), $('measure'), () => shown); p.c.timeScale().subscribeVisibleLogicalRangeChange(() => ruler.draw()); }
  for (const [k, color] of [['ema20', '#ffc56b'], ['ema50', '#6aa8ff'], ['ema200', '#b18cff'], ['vwap', '#4fe3ff']]) {
    const s = p.c.addLineSeries({color, lineWidth: k === 'vwap' ? 1 : 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false});
    s.setData(bars.filter(b => b[k] != null).map(b => ({time: T(b), value: b[k]})));
    p.series.push(s);
  }
  const v = reset('vol');
  const vs = v.c.addHistogramSeries({priceFormat: {type: 'volume'}, priceLineVisible: false});
  vs.setData(bars.map(b => ({time: T(b), value: b.v, color: b.c >= b.o ? 'rgba(46,230,166,.45)' : 'rgba(255,93,125,.45)'})));
  v.series.push(vs);
  const r = reset('rsi');
  const rs = r.c.addLineSeries({color: '#b18cff', lineWidth: 2, priceLineVisible: false});
  rs.setData(bars.filter(b => b.rsi != null).map(b => ({time: T(b), value: b.rsi})));
  for (const lvl of [30, 70]) rs.createPriceLine({price: lvl, color: 'rgba(220,225,235,.25)', lineStyle: 2, lineWidth: 1, axisLabelVisible: false});
  r.series.push(rs);
  const m = reset('macd');
  const mh = m.c.addHistogramSeries({priceLineVisible: false});
  mh.setData(bars.filter(b => b.hist != null).map(b => ({time: T(b), value: b.hist, color: b.hist >= 0 ? 'rgba(46,230,166,.5)' : 'rgba(255,93,125,.5)'})));
  const ml = m.c.addLineSeries({color: '#6aa8ff', lineWidth: 1, priceLineVisible: false, lastValueVisible: false});
  ml.setData(bars.filter(b => b.macd != null).map(b => ({time: T(b), value: b.macd})));
  const sl = m.c.addLineSeries({color: '#ffc56b', lineWidth: 1, priceLineVisible: false, lastValueVisible: false});
  sl.setData(bars.filter(b => b.signal != null).map(b => ({time: T(b), value: b.signal})));
  m.series.push(mh, ml, sl);
  syncPanes();
  if (!keep) ruler.clear();
  p.c.timeScale().setVisibleLogicalRange(kept || {from: Math.max(0, bars.length - 160), to: bars.length + 2});
  const lb = bars.at(-1);
  $('rsi-v').textContent = lb.rsi == null ? '' : num(lb.rsi, 1);
  $('macd-v').textContent = lb.macd == null ? '' : `${num(lb.macd, 2)} / ${num(lb.signal, 2)}`;
  $('src').textContent = `${d.count} closed bars · ${d.source} · last bar ${when(lb.t)}` + (LIVE[interval] ? ' · live, refreshing' : '');
}

function side(d) {
  const lb = d.chart.at(-1) || {};
  $('title').textContent = d.symbol;
  $('meta').textContent = `NSE · ${interval.toUpperCase()} · closed bars · ${d.source}`;
  $('quote').innerHTML = `<div><span>LAST CLOSE</span><b class="bigpx">${money(d.price)}</b></div>` +
    `<div><span>CHANGE (LAST BAR)</span><b class="${cls(d.change)}">${pct(d.change)}</b></div>` +
    `<div><span>RULE BIAS</span><b class="${d.rule_bias === 'BUY' ? 'up' : d.rule_bias === 'SELL' ? 'dn' : ''}">${esc(d.rule_bias)}</b></div>` +
    `<div><span>WEIGHTED SCORE</span><b>${num(d.score, 2)}</b></div>` +
    `<div><span>EMA 20 / 50 / 200</span><b>${num(lb.ema20, 1)} / ${num(lb.ema50, 1)} / ${num(lb.ema200, 1)}</b></div>`;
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
  try {
    const a = await api(`analytics?symbol=${encodeURIComponent(symbol)}`), g = a.garch || {};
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
  } catch (e) { $('qa').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
}

let tvChart, tvSeries, tvKey, tvBars = [], years = 0;
function tvRange() {
  if (!tvBars.length) return;
  const scale = tvChart.timeScale();
  if (!years) return scale.fitContent();
  const start = new Date(tvBars.at(-1).time*1000);
  start.setUTCFullYear(start.getUTCFullYear()-years);
  scale.setVisibleRange({from:Math.max(tvBars[0].time,start.getTime()/1000),to:tvBars.at(-1).time});
}
$('tv-range').addEventListener('click',e=>{
  const btn = e.target.closest('button');
  if (!btn) return;
  years = Number(btn.dataset.years);
  $('tv-range').querySelectorAll('button').forEach(b=>b.classList.toggle('on',b===btn));
  tvRange();
});
async function tradingView() {
  const host = $('tv-host');
  const valid = /^[A-Z0-9&-]{1,24}$/.test(symbol);
  const resolution = {'30s':'1','1m':'1','5m':'5','15m':'15','1h':'60','1d':'D','1wk':'W'}[interval] || 'D';
  const params = new URLSearchParams({symbol:'NSE:'+symbol, interval:resolution});
  $('tv-link').href = 'https://www.tradingview.com/chart/?' + params;
  if (!$('tv-panel').open || !valid || tvKey===symbol) return;
  if (!tvChart) {
    tvChart = LightweightCharts.createChart(host,{...base(host),autoSize:true,
      timeScale:{timeVisible:false,minBarSpacing:.01}});
    tvSeries = tvChart.addAreaSeries({lineColor:'#4fe3ff',topColor:'rgba(79,227,255,.35)',bottomColor:'rgba(79,227,255,0)'});
  }
  const selected = tvKey = symbol;
  tvBars = [];
  tvSeries.setData([]);
  $('tv-info').innerHTML = '<span class="wait">Loading history…</span>';
  try {
    const data = await api('daily-history?symbol='+encodeURIComponent(selected));
    if (tvKey!==selected) return;
    if (!data.bars.length) throw new Error('No daily history available');
    tvBars = data.bars.map(b=>({time:b.t+IST,value:b.c}));
    tvSeries.setData(tvBars);
    tvRange();
    const date = b=>new Date(b.time*1000).toISOString().slice(0,10);
    $('tv-info').textContent = selected+' · '+(data.exchange?'NSE adjusted':'Local archive')+' · '+tvBars.length+' closes · '+date(tvBars[0])+' – '+date(tvBars.at(-1));
  } catch (e) {
    if (tvKey===selected) { tvKey=null; $('tv-info').textContent=e.message; }
  }
}
$('tv-panel').addEventListener('toggle',tradingView);
async function load() {
  tradingView();
  history.replaceState(null, '', `/?symbol=${encodeURIComponent(symbol)}&interval=${interval}`);
  $('symbol').value = symbol;
  document.querySelectorAll('#intervals button').forEach(b => b.classList.toggle('on', b.dataset.iv === interval));
  $('src').textContent = 'Loading…';
  try {
    const [desk, bars] = await Promise.all([api(`desk?symbol=${encodeURIComponent(symbol)}&interval=${interval}`),
                                            api(`candles?symbol=${encodeURIComponent(symbol)}&interval=${interval}&limit=800`)]);
    last = desk; side(desk); draw(bars); analytics();
  } catch (e) {
    $('title').textContent = symbol;
    $('src').textContent = interval === '30s'
      ? '30-second bars are built live from real-time quotes while NSE is open (09:15–15:30 IST). The first bars appear about a minute after the open; this page refreshes by itself.'
      : interval === '1m' ? 'Fetching 1-minute bars through the chart feed (about 30 seconds). This page refreshes by itself.'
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
  try {
    const bars = await api(`candles?symbol=${encodeURIComponent(symbol)}&interval=${interval}&limit=800`);
    if (charts.price && charts.price.series.length) draw(bars, true); else load();
  } catch { /* still waiting for the first bars */ }
}

$('intervals').innerHTML = ['30s', '1m', '5m', '15m', '1h', '1d', '1wk'].map(iv => `<button data-iv="${iv}">${iv.toUpperCase()}</button>`).join('');
$('intervals').addEventListener('click', e => { const b = e.target.closest('button'); if (b) { interval = b.dataset.iv; load(); refreshLive(); } });
$('symbol').addEventListener('change', () => { const v = $('symbol').value.trim().toUpperCase(); if (/^[A-Z0-9&-]{1,24}$/.test(v)) { symbol = v; load(); } });
api('markets').then(m => {
  $('symbols').innerHTML = m.rows.filter(r => r.universe_rank).sort((a, b) => a.universe_rank - b.universe_rank)
    .map(r => `<option value="${esc(r.symbol)}">${esc(r.name)}</option>`).join('');
}).catch(() => {});
Z.on(k => { if (k === 'units' && last) side(last); });
load(); refreshLive();
setInterval(() => { if (!LIVE[interval] && !document.hidden && document.activeElement !== $('symbol')) load(); }, 60000);
})();
