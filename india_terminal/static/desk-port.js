/* ZILLERS India · Desk panels ported from market-lab: the Smart-Money Structure read (swings, BOS / CHoCH, order
   blocks, fair-value gaps, liquidity levels, sweeps, S/R zones) and the Research Note (results, valuation against
   peers, price context, strengths / weaknesses, score). Both follow the Desk's symbol; local archive only. */
(() => {
'use strict';
const {$, num, pct, esc, api, table, when} = Z;
const {el, C} = ZP;
const IVS = ['5m', '15m', '1h', '1d', '1wk'];
const LAYERS = {swings: 'SWINGS', breaks: 'BOS / CHoCH', obs: 'ORDER BLOCKS', fvgs: 'FVG', levels: 'LEVELS', zones: 'ZONES'};
const st = {symbol: null, deskIv: null, iv: null, smc: null, note: null, layers: {}};
try { st.layers = JSON.parse(localStorage.getItem('india.smc.layers') || '{}'); } catch { st.layers = {}; }
for (const k of Object.keys(LAYERS)) if (st.layers[k] === undefined) st.layers[k] = true;
const cls = n => n == null ? '' : n >= 0 ? 'up' : 'dn';
const p1 = (v, d = 1) => v == null || !Number.isFinite(Number(v)) ? '—' : (v > 0 ? '+' : '') + (v * 100).toFixed(d) + '%';
const f2 = (v, d = 2) => v == null || !Number.isFinite(Number(v)) ? '—' : Number(v).toFixed(d);
const ist = t => t ? new Date(t * 1000).toLocaleString('en-IN', {timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false}) : '—';

// ---------------------------------------------------------------------------------------- follow the Desk's symbol
function fromUrl() {
  const p = new URLSearchParams(location.search);
  return {symbol: (p.get('symbol') || 'RELIANCE').toUpperCase(), interval: p.get('interval') || '1d'};
}
const replace = history.replaceState;
history.replaceState = function (...args) { replace.apply(this, args); window.dispatchEvent(new Event('zdesk:nav')); };
function sync() {
  const u = fromUrl();
  const iv = IVS.includes(u.interval) ? u.interval : u.interval === '30s' || u.interval === '1m' ? '5m' : '1d';
  const symChanged = u.symbol !== st.symbol, ivChanged = u.interval !== st.deskIv;
  st.symbol = u.symbol; st.deskIv = u.interval;
  if (ivChanged) st.iv = iv;
  if (symChanged || ivChanged) loadSmc();
  if (symChanged) loadNote();
}
window.addEventListener('zdesk:nav', sync);

// ---------------------------------------------------------------------------------------- smart-money structure
function smcTools() {
  $('smc-iv').innerHTML = IVS.map(iv => `<button data-iv="${iv}"${iv === st.iv ? ' class="on"' : ''}>${iv.toUpperCase()}</button>`).join('');
  $('smc-layers').innerHTML = Object.entries(LAYERS).map(([k, n]) => `<button data-l="${k}"${st.layers[k] ? ' class="on"' : ''} aria-pressed="${!!st.layers[k]}">${n}</button>`).join('');
}
$('smc-iv').addEventListener('click', e => { const b = e.target.closest('button'); if (b) { st.iv = b.dataset.iv; loadSmc(); } });
$('smc-layers').addEventListener('click', e => {
  const b = e.target.closest('button'); if (!b) return;
  st.layers[b.dataset.l] = !st.layers[b.dataset.l];
  try { localStorage.setItem('india.smc.layers', JSON.stringify(st.layers)); } catch { /* ignore */ }
  smcTools(); drawSmc();
});

let smcSeq = 0, noteSeq = 0;                     // a slower, older answer must not overwrite a newer one
async function loadSmc() {
  smcTools();
  const seq = ++smcSeq;
  $('smc-meta').textContent = `${st.symbol} · ${st.iv.toUpperCase()} · loading…`;
  try {
    const got = await api(`structure?symbol=${encodeURIComponent(st.symbol)}&interval=${st.iv}`);
    if (seq !== smcSeq) return;
    st.smc = got;
    paintSmc();
  } catch (e) {
    if (seq !== smcSeq) return;
    st.smc = null; $('smc-chart').replaceChildren(); $('smc-side').innerHTML = '';
    $('smc-meta').textContent = `${st.symbol} · ${st.iv.toUpperCase()}`;
    $('smc-msg').innerHTML = `<p class="muted">${esc(e.message)}${st.iv !== '1d' ? ' — try 1D.' : ''}</p>`;
  }
}

function paintSmc() {
  const d = st.smc, r = d.regime || {};
  $('smc-msg').innerHTML = '';
  $('smc-meta').textContent = `${d.symbol} · ${d.interval.toUpperCase()} · ${d.count} closed bars · ${d.source} · last ${ist(d.bars[d.bars.length - 1].t)}`;
  const chip = (k, v, c = '') => `<span class="chip">${esc(k)} <b class="${c}">${esc(v)}</b></span>`;
  const lv = d.levels || {};
  const nth = x => { const n = Math.round(x), t = n % 100; return n + (t >= 11 && t <= 13 ? 'th' : ['th', 'st', 'nd', 'rd'][n % 10] || 'th'); };
  $('smc-side').innerHTML =
    `<div class="chiprow">${chip('Structure', d.structure, d.structure === 'bullish' ? 'up' : d.structure === 'bearish' ? 'dn' : '')}` +
    `${chip('Trend', r.trend || '—', r.trend === 'uptrend' ? 'up' : r.trend === 'downtrend' ? 'dn' : '')}` +
    `${chip('Volatility', r.volatility ? `${r.volatility} · ${nth(r.percentile)} pct` : '—')}${chip('ATR', r.atr_pct ? f2(r.atr_pct) + '%' : '—')}` +
    `${chip('Swings', `k = ${d.pivot_k}`)}</div>` +
    `<ul class="bul">${d.summary.map(s => `<li>${esc(s)}</li>`).join('')}</ul>` +
    `<div class="two">${['PDH', 'PDL', 'PDC', 'CPR_TC', 'CPR_BC', 'PWH', 'PWL', 'ORH', 'ORL'].filter(k => lv[k] != null)
      .map(k => `<div class="kv"><span>${esc(k.replace('_', ' '))}</span><b>${num(lv[k], 2)}</b></div>`).join('')}</div>` +
    `<h4 class="sh">LATEST EVENTS</h4>` +
    table(['When', 'Event', '#Price'], d.timeline.map(e => `<tr><td>${ist(e.t)}</td><td class="${e.dir > 0 ? 'up' : 'dn'}">${esc(e.what)}</td><td class="num">${num(e.price, 2)}</td></tr>`), 'No events in view.', true) +
    `<h4 class="sh">ZONES</h4>` +
    table(['Zone', '#From', '#To', '#Touches', '#Score'], d.zones.map(z => `<tr><td class="${z.kind === 'support' ? 'up' : 'dn'}">${esc(z.kind)}</td><td class="num">${num(z.lo, 2)}</td>` +
      `<td class="num">${num(z.hi, 2)}</td><td class="num">${z.touches}</td><td class="num">${f2(z.score, 1)}</td></tr>`), 'No zones.');
  drawSmc();
}

function drawSmc() {
  const d = st.smc, svg = $('smc-chart');
  if (!d || !svg) return;
  const bars = d.bars, L = st.layers;
  const s = ZP.candles(svg, bars, {h: 400});
  if (!s) return;
  const index = new Map(bars.map((b, i) => [b.t, i]));
  const at = t => index.has(t) ? index.get(t) : (t < bars[0].t ? 0 : bars.length - 1);
  const yb = v => s.Y(Math.min(s.hi, Math.max(s.lo, v)));
  const back = el('g', {});                          // boxes sit behind the candles, labels above them
  svg.insertBefore(back, svg.querySelector('g'));
  const box = (x0, x1, top, bottom, color, op, dash) => {
    if (bottom > s.hi || top < s.lo) return;
    el('rect', {x: x0, y: yb(top), width: Math.max(2, x1 - x0), height: Math.max(1, yb(bottom) - yb(top)), fill: color, 'fill-opacity': op,
                stroke: color, 'stroke-opacity': dash ? .6 : .25, 'stroke-dasharray': dash || ''}, back);
  };
  if (L.zones) for (const z of d.zones) box(s.pad[3], s.right, z.hi + (z.hi === z.lo ? (s.hi - s.lo) * .002 : 0), z.lo, z.kind === 'support' ? C.green : C.red, .06);
  if (L.obs) for (const o of d.order_blocks) {
    const x1 = o.status === 'broken' && o.touched ? s.X(at(o.touched)) : s.right;
    box(s.X(at(o.t)) - s.step / 2, x1, o.top, o.bottom, o.dir > 0 ? C.green : C.red, o.status === 'broken' ? .05 : .16, o.status === 'broken' ? '3 3' : '');
  }
  if (L.fvgs) for (const g of d.fvgs) {
    const x1 = g.filled ? s.X(at(g.filled)) : s.right;
    box(s.X(at(g.t)) - s.step / 2, x1, g.top, g.bottom, C.violet, g.status === 'filled' ? .06 : .18, g.status === 'filled' ? '2 3' : '');
  }
  if (L.levels) {
    const lv = d.levels || {};
    const col = {PDH: C.amber, PDL: C.amber, PDC: C.muted, CPR_TC: C.blue, CPR_BC: C.blue, PWH: '#e0a3ff', PWL: '#e0a3ff', ORH: '#7fe3ff', ORL: '#7fe3ff'};
    for (const [k, v] of Object.entries(lv)) if (col[k]) ZP.level(svg, s, v, col[k], k.replace('_', ' '), k.startsWith('CPR') ? '2 3' : '5 3');
    for (const w of d.sweeps) {
      const i = at(w.t), y = w.dir > 0 ? s.Y(bars[i].l) + 10 : s.Y(bars[i].h) - 10;
      const t = el('text', {x: s.X(i), y, fill: C.amber, 'font-size': 11, 'text-anchor': 'middle', 'font-weight': 700}, svg);
      t.textContent = '×'; el('title', {}, t).textContent = `${w.kind} of ${w.level}`;
    }
  }
  if (L.breaks) for (const e of d.events) {
    const x0 = s.X(at(e.from_t)), x1 = s.X(at(e.t)), y = s.Y(e.level), col = e.dir > 0 ? C.green : C.red;
    el('line', {x1: x0, x2: x1, y1: y, y2: y, stroke: col, 'stroke-width': 1.2, 'stroke-dasharray': e.kind === 'CHoCH' ? '4 2' : ''}, svg);
    const t = el('text', {x: (x0 + x1) / 2, y: y + (e.dir > 0 ? -4 : 11), fill: col, 'font-size': 9.5, 'text-anchor': 'middle', 'font-family': 'var(--mono)', 'font-weight': 700}, svg);
    t.textContent = e.kind;
  }
  if (L.swings) for (const p of d.swings) {
    const i = at(p.t), hi = p.kind === 'high';
    const t = el('text', {x: s.X(i), y: hi ? s.Y(p.price) - 5 : s.Y(p.price) + 12, fill: p.label.startsWith('H') && p.label !== 'HL' ? (p.label === 'HH' ? C.green : C.muted) : p.label === 'LL' ? C.red : C.muted,
                          'font-size': 9, 'text-anchor': 'middle', 'font-family': 'var(--mono)'}, svg);
    t.textContent = p.label;
  }
}

// ---------------------------------------------------------------------------------------- research note
async function loadNote() {
  $('note-meta').textContent = `${st.symbol} · loading…`;
  const seq = ++noteSeq;
  try { const got = await api('note?symbol=' + encodeURIComponent(st.symbol)); if (seq !== noteSeq) return; st.note = got; paintNote(); }
  catch (e) { if (seq !== noteSeq) return; st.note = null; $('note-body').innerHTML = `<p class="muted">${esc(e.message)}</p>`; $('note-meta').textContent = st.symbol; }
}

function paintNote() {
  const n = st.note, px = n.price || {}, fin = n.financials || {}, sc = n.score || {}, val = n.valuation || {};
  $('note-meta').textContent = `${n.symbol} · ${n.sector || 'sector unknown'} · ${n.filings} archived filings` + (n.last_filing ? ` · latest ${n.last_filing}` : '') +
    ` · price to ${when(px.as_of)}`;
  const parts = (sc.parts || []).map(p => `<div class="part"><span>${esc(p.key)}</span><i><u style="width:${p.points == null ? 0 : Math.round(p.points / p.of * 100)}%"></u></i>` +
    `<b>${p.points == null ? `<small>no data</small>` : `${f2(p.points, 0)}<small>/${p.of}</small>`}</b></div>`).join('');
  const qs = n.quarters || [];
  const res = qs.length ? table(['Quarter', '#Revenue ₹ cr', '#YoY', '#Profit ₹ cr', '#YoY', '#Margin', '#EPS'], qs.map(r =>
    `<tr><td>${esc(r.label)} <span class="muted" style="font-size:10px">${esc((r.basis || '').slice(0, 4))}</span></td><td class="num">${num(r.revenue_cr, 0)}</td>` +
    `<td class="num ${cls(r.revenue_yoy)}">${p1(r.revenue_yoy)}</td><td class="num ${cls(r.profit_cr)}">${num(r.profit_cr, 0)}</td>` +
    `<td class="num ${cls(r.profit_yoy)}">${p1(r.profit_yoy)}</td><td class="num">${r.margin == null ? '—' : (r.margin * 100).toFixed(1) + '%'}</td><td class="num">${f2(r.eps)}</td></tr>`))
    : '';
  const rets = (px.returns || []).map(r => `<tr><td>${esc(r.label)}</td><td class="num ${cls(r.stock)}">${p1(r.stock)}</td><td class="num ${cls(r.nifty)}">${p1(r.nifty)}</td>` +
    `<td class="num ${cls(r.stock != null && r.nifty != null ? r.stock - r.nifty : null)}">${r.stock != null && r.nifty != null ? p1(r.stock - r.nifty) : '—'}</td></tr>`);
  $('note-body').innerHTML =
    `<div class="note-top"><div class="score" title="rule-based, over the parts with data (${sc.covered || 0} of 100 points covered)">` +
    `<b>${sc.total ?? '—'}</b><span>score / 100</span><small>${sc.covered || 0} of 100 points have data</small></div><div class="parts">${parts}</div></div>` +
    `<p class="drivers"><b>What moves ${esc(n.sector || 'it')}:</b> ${esc(n.drivers)}</p>` +
    `<div class="sw"><div><h4 class="up">STRENGTHS</h4><ul class="bul">${(n.strengths || []).map(s => `<li>${esc(s)}</li>`).join('') || '<li class="muted">None flagged by the rules.</li>'}</ul></div>` +
    `<div><h4 class="dn">WEAKNESSES</h4><ul class="bul">${(n.weaknesses || []).map(s => `<li>${esc(s)}</li>`).join('') || '<li class="muted">None flagged by the rules.</li>'}</ul></div></div>` +
    `<div class="bt3"><div><span>Trailing P/E</span><b>${f2(val.pe, 1)}</b></div><div title="${val.peers_with_pe} sector peers with archived filings"><span>Sector median P/E</span><b>${f2(val.sector_median_pe, 1)}</b></div>` +
    `<div><span>EPS (4 quarters)</span><b>${f2(fin.eps_ttm)}</b></div><div><span>Net margin (4q)</span><b>${fin.net_margin_ttm == null ? '—' : (fin.net_margin_ttm * 100).toFixed(1) + '%'}</b></div>` +
    `<div><span>From 52w high</span><b>${p1(px.from_high)}</b></div><div><span>Volatility (3m)</span><b>${px.vol63 == null ? '—' : (px.vol63 * 100).toFixed(0) + '%'}</b></div>` +
    `<div><span>Delivery</span><b>${n.delivery_pct == null ? '—' : f2(n.delivery_pct, 1) + '%'}</b></div><div><span>Liquidity rank</span><b>${n.rank ?? '—'}</b></div></div>` +
    (res ? `<h4 class="sh">QUARTERLY RESULTS · NSE XBRL filings</h4>${res}` : '') +
    `<div class="sw"><div><h4 class="sh">PRICE vs NIFTY 50</h4>${table(['Range', '#Stock', '#NIFTY', '#Gap'], rets, 'Not enough daily bars.')}</div>` +
    `<div><h4 class="sh">SECTOR PEERS · 3-month move ${n.sector_m3 != null ? '(sector ' + p1(n.sector_m3) + ')' : ''}</h4>` +
    table(['Stock', '#Price', '#1W', '#3M', '#P/E'], (n.peers || []).map(p => `<tr><td><a href="/?symbol=${encodeURIComponent(p.symbol)}">${esc(p.symbol)}</a></td>` +
      `<td class="num">${num(p.price)}</td><td class="num ${cls(p.w1)}">${p1(p.w1)}</td><td class="num ${cls(p.m3)}">${p1(p.m3)}</td><td class="num">${f2(p.pe, 1)}</td></tr>`), 'No peers.') + '</div></div>' +
    (n.notes || []).map(x => `<p class="note">${esc(x)}</p>`).join('');
}

ZP.onResize(drawSmc);
sync();
})();
