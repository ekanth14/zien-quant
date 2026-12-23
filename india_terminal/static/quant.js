/* ZILLERS India · Quant: money flow, sector rotation, the research note's five strategies, portfolio risk and formula lab. */
(() => {
'use strict';
const {$, num, pct, money, esc, api, table, kv, toast} = Z;
Z.header('QUANT');
const NS = 'http://www.w3.org/2000/svg';
const GREEN = '#2ee6a6', RED = '#ff5d7d', AMBER = '#ffc56b', MUTED = '#8b919e', BLUE = '#6aa8ff';
const reduceMotion = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;
const ist = t => t ? new Date(t * 1000).toLocaleTimeString('en-IN', {timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', hour12: false}) : '—';
const f2 = (n, d = 2) => n == null || !Number.isFinite(Number(n)) ? '—' : Number(n).toFixed(d);
const cls = n => n == null ? '' : n >= 0 ? 'up' : 'dn';
const stock = s => `<a href="/?symbol=${encodeURIComponent(s)}">${esc(s)}</a>`;

function el(tag, attrs, parent) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, v);
  if (parent) parent.append(e);
  return e;
}
/** Small line chart into an <svg>: series = [{pts: [[x, y]...], color, width, dash}], optional y labels. */
function lineChart(svg, series, {w = 600, h = 160, pad = [6, 46, 14, 6], zero = false, fmt = v => f2(v), ticksLeft = false} = {}) {
  svg.replaceChildren();
  svg.setAttribute('viewBox', `0 0 ${w} ${h}`);
  svg.setAttribute('preserveAspectRatio', 'none');
  const all = series.flatMap(s => s.pts).filter(p => p && Number.isFinite(p[1]));
  if (all.length < 2) { el('text', {x: 8, y: h / 2}, svg).textContent = 'Not enough data'; return; }
  const xs = all.map(p => p[0]), ys = all.map(p => p[1]);
  let lo = Math.min(...ys), hi = Math.max(...ys);
  if (zero) { lo = Math.min(lo, 0); hi = Math.max(hi, 0); }
  if (hi === lo) { hi += 1; lo -= 1; }
  const x0 = Math.min(...xs), x1 = Math.max(...xs);
  const X = x => pad[3] + (w - pad[1] - pad[3]) * (x - x0) / ((x1 - x0) || 1);
  const Y = y => pad[0] + (h - pad[0] - pad[2]) * (1 - (y - lo) / (hi - lo));
  for (const v of [hi, (hi + lo) / 2, lo]) {
    el('line', {x1: pad[3], x2: w - pad[1], y1: Y(v), y2: Y(v), stroke: 'rgba(220,225,235,.08)'}, svg);
    el('text', ticksLeft ? {x: pad[3] - 4, y: Y(v) + 3, 'text-anchor': 'end'} : {x: w - pad[1] + 4, y: Y(v) + 3}, svg).textContent = fmt(v);
  }
  if (zero) el('line', {x1: pad[3], x2: w - pad[1], y1: Y(0), y2: Y(0), stroke: 'rgba(220,225,235,.25)', 'stroke-dasharray': '3 3'}, svg);
  for (const s of series) {
    const pts = s.pts.filter(p => p && Number.isFinite(p[1]));
    if (pts.length < 2) continue;
    el('path', {d: 'M' + pts.map(p => `${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join('L'), fill: 'none', stroke: s.color,
                'stroke-width': s.width || 1.4, 'stroke-dasharray': s.dash || '', 'vector-effect': 'non-scaling-stroke'}, svg);
  }
  return {X, Y};
}
function spark(svg, values, color) {
  svg.replaceChildren();
  const v = values.filter(Number.isFinite);
  if (v.length < 2) return;
  const lo = Math.min(...v), hi = Math.max(...v), W = 100, H = 22;
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`); svg.setAttribute('preserveAspectRatio', 'none');
  el('path', {d: 'M' + v.map((y, i) => `${(W * i / (v.length - 1)).toFixed(1)},${(2 + (H - 4) * (1 - (y - lo) / ((hi - lo) || 1))).toFixed(1)}`).join('L'),
              fill: 'none', stroke: color, 'stroke-width': 1.3, 'vector-effect': 'non-scaling-stroke'}, svg);
}

// ================================================================================================ money flow
const MF = {data: null, ribbons: [], particles: [], raf: 0, animate: !reduceMotion, hover: null, layout: null};
try { if (localStorage.getItem('quant.motion') === '0') MF.animate = false; } catch { /* private mode */ }
for (const b of $('mf-motion').querySelectorAll('button')) b.classList.toggle('on', (b.dataset.on === '1') === MF.animate);

function bezier(p0, p1, p2, p3, t) {
  const u = 1 - t;
  return [u * u * u * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t * t * t * p3[0],
          u * u * u * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t * t * t * p3[1]];
}

function layoutFlow(d) {
  const cv = $('mf-canvas'), W = cv.clientWidth || 900, narrow = W < 700;
  const sectors = d.sectors.slice(0, 24), n = sectors.length;
  const rowH = narrow ? 17 : 21, top = 18, H = Math.max(300, top + n * rowH + 24);
  const dpr = window.devicePixelRatio || 1;
  cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); cv.style.height = H + 'px';
  const ctx = cv.getContext('2d'); ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const labelW = narrow ? 62 : 78, barW = narrow ? 52 : 110, x0 = labelW + barW + 10;
  const cx = narrow ? W - 22 : Math.round(W * 0.66), stockX = cx + 26;
  const maxSide = Math.max(1, ...sectors.map(s => Math.max(s.inflow, -s.outflow)));
  const thick = narrow ? 10 : 16;
  const inTot = Math.max(1, d.inflow), outTot = Math.max(1, -d.outflow), avail = H - top - 30;
  const inH = Math.max(18, avail * inTot / (inTot + outTot)), outH = Math.max(18, avail - inH);
  const inTop = top, outTop = top + inH + 22;
  const ribbons = [];
  let inCursor = inTop, outCursor = outTop;
  sectors.forEach((s, i) => {
    const y = top + i * rowH + rowH / 2;
    for (const [val, color, coll] of [[s.inflow, GREEN, 'in'], [-s.outflow, RED, 'out']]) {
      if (val <= 0) continue;
      const share = coll === 'in' ? inH * val / inTot : outH * val / outTot;
      const ty = (coll === 'in' ? inCursor : outCursor) + share / 2;
      if (coll === 'in') inCursor += share; else outCursor += share;
      const wpx = Math.max(0.8, thick * Math.sqrt(val / maxSide));
      const p0 = [x0, y], p3 = [cx, ty], mid = (x0 + cx) / 2;
      ribbons.push({sector: s.sector, color, width: wpx, pts: [p0, [mid, y], [mid, ty], p3], value: val,
                    speed: Math.min(3, Math.max(0.35, s.relvol || 1)), surge: s.surge, coll});
    }
  });
  // collector -> top stocks
  const stocks = narrow ? [] : [...d.top_in.slice(0, 8).map(s => [s, 'in']), ...d.top_out.slice(0, 8).map(s => [s, 'out'])];
  const bySym = Object.fromEntries(d.stocks.map(s => [s.symbol, s]));
  const stockRows = [];
  const inStocks = stocks.filter(s => s[1] === 'in'), outStocks = stocks.filter(s => s[1] === 'out');
  inStocks.forEach(([sym], i) => stockRows.push({sym, coll: 'in', y: inTop + (i + 0.5) * inH / Math.max(1, inStocks.length)}));
  outStocks.forEach(([sym], i) => stockRows.push({sym, coll: 'out', y: outTop + (i + 0.5) * outH / Math.max(1, outStocks.length)}));
  const maxStock = Math.max(1, ...stockRows.map(r => Math.abs(bySym[r.sym]?.flow || 0)));
  for (const r of stockRows) {
    const s = bySym[r.sym]; if (!s) continue;
    const cy = r.coll === 'in' ? inTop + inH / 2 : outTop + outH / 2;
    ribbons.push({sector: s.sector, stock: r.sym, color: r.coll === 'in' ? GREEN : RED, width: Math.max(0.8, 6 * Math.sqrt(Math.abs(s.flow) / maxStock)),
                  pts: [[cx + 6, cy], [cx + 14, cy], [stockX - 10, r.y], [stockX, r.y]], value: Math.abs(s.flow),
                  speed: Math.min(3, Math.max(0.35, s.relvol || 1)), surge: s.surge, coll: r.coll, short: true});
  }
  MF.layout = {W, H, narrow, sectors, rowH, top, labelW, barW, x0, cx, stockX, inTop, inH, outTop, outH, stockRows, bySym, maxSide};
  MF.ribbons = ribbons;
  MF.particles = [];
  for (const [ri, r] of ribbons.entries()) {
    const count = Math.max(1, Math.min(r.short ? 4 : 14, Math.round(r.width * 1.1)));
    for (let k = 0; k < count; k++) MF.particles.push({ri, t: Math.random(), jitter: (Math.random() - 0.5) * r.width * 0.8});
  }
}

function drawFlow(dt) {
  const L = MF.layout, d = MF.data; if (!L || !d) return;
  const ctx = $('mf-canvas').getContext('2d');
  ctx.clearRect(0, 0, L.W, L.H);
  ctx.font = `${L.narrow ? 9.5 : 11}px Consolas, monospace`;
  ctx.textBaseline = 'middle';
  // sector rows: name, inflow and outflow bars
  L.sectors.forEach((s, i) => {
    const y = L.top + i * L.rowH + L.rowH / 2, hot = MF.hover === s.sector;
    ctx.fillStyle = hot ? '#fff' : '#cfd3db'; ctx.textAlign = 'right';
    ctx.fillText(s.sector.length > 11 ? s.sector.slice(0, 10) + '…' : s.sector, L.labelW - 6, y);
    if (s.surge) { ctx.fillStyle = AMBER; ctx.beginPath(); ctx.arc(6, y, 2.5, 0, 7); ctx.fill(); }
    const bx = L.labelW, inW = L.barW * s.inflow / L.maxSide, outW = L.barW * -s.outflow / L.maxSide;
    ctx.fillStyle = 'rgba(46,230,166,.85)'; ctx.fillRect(bx, y - 5, inW, 4);
    ctx.fillStyle = 'rgba(255,93,125,.85)'; ctx.fillRect(bx, y + 1, outW, 4);
  });
  // ribbons
  ctx.lineCap = 'round';
  for (const r of MF.ribbons) {
    const hot = MF.hover && MF.hover === r.sector;
    ctx.strokeStyle = r.color; ctx.globalAlpha = MF.hover ? (hot ? 0.55 : 0.07) : 0.22;
    ctx.lineWidth = r.width;
    if (r.surge) { ctx.shadowColor = AMBER; ctx.shadowBlur = 8; }
    ctx.beginPath(); ctx.moveTo(...r.pts[0]); ctx.bezierCurveTo(...r.pts[1], ...r.pts[2], ...r.pts[3]); ctx.stroke();
    ctx.shadowBlur = 0;
  }
  ctx.globalAlpha = 1;
  // particles
  for (const p of MF.particles) {
    const r = MF.ribbons[p.ri];
    if (MF.animate && dt) p.t = (p.t + dt * 0.00012 * r.speed * (r.short ? 1.6 : 1)) % 1;
    const [x, y] = bezier(...r.pts, p.t);
    const hot = !MF.hover || MF.hover === r.sector;
    ctx.globalAlpha = hot ? 0.95 : 0.15;
    ctx.fillStyle = r.surge ? AMBER : r.color;
    if (r.surge && hot) { ctx.shadowColor = AMBER; ctx.shadowBlur = 10; }
    ctx.beginPath(); ctx.arc(x, y + p.jitter * (1 - Math.abs(0.5 - p.t) * 2), r.short ? 1.4 : 1.8, 0, 7); ctx.fill();
    ctx.shadowBlur = 0;
  }
  ctx.globalAlpha = 1;
  // collectors
  ctx.fillStyle = GREEN; ctx.fillRect(L.cx, L.inTop, 6, L.inH);
  ctx.fillStyle = RED; ctx.fillRect(L.cx, L.outTop, 6, L.outH);
  ctx.textAlign = 'left'; ctx.font = `600 ${L.narrow ? 10 : 12}px Consolas, monospace`;
  if (!L.narrow) {
    ctx.fillStyle = GREEN; ctx.fillText('INFLOW ' + money(d.inflow), L.cx - 4, L.inTop - 9);
    ctx.fillStyle = RED; ctx.fillText('OUTFLOW ' + money(d.outflow), L.cx - 4, L.outTop - 9);
  }
  // stock labels
  ctx.font = '11px Consolas, monospace';
  for (const r of L.stockRows) {
    const s = L.bySym[r.sym]; if (!s) continue;
    ctx.fillStyle = r.coll === 'in' ? GREEN : RED;
    ctx.beginPath(); ctx.arc(L.stockX + 3, r.y, 3, 0, 7); ctx.fill();
    ctx.fillStyle = '#e6e8ee'; ctx.fillText(r.sym, L.stockX + 10, r.y);
    ctx.fillStyle = MUTED; ctx.fillText(money(s.flow), L.stockX + 10 + ctx.measureText(r.sym + ' ').width, r.y);
  }
}

function loop(ts) {
  if (document.hidden || !MF.animate) { MF.raf = 0; return; }
  const dt = MF.last ? Math.min(64, ts - MF.last) : 16;
  MF.last = ts;
  drawFlow(dt);
  MF.raf = requestAnimationFrame(loop);
}
function startLoop() { if (MF.animate && !MF.raf && !document.hidden) { MF.last = 0; MF.raf = requestAnimationFrame(loop); } }
document.addEventListener('visibilitychange', () => { if (!document.hidden) startLoop(); });
$('mf-motion').addEventListener('click', e => {
  const b = e.target.closest('button'); if (!b) return;
  MF.animate = b.dataset.on === '1';
  for (const x of $('mf-motion').querySelectorAll('button')) x.classList.toggle('on', x === b);
  try { localStorage.setItem('quant.motion', MF.animate ? '1' : '0'); } catch { /* private mode */ }
  drawFlow(0); startLoop();
});
$('mf-canvas').addEventListener('mousemove', e => {
  const L = MF.layout; if (!L) return;
  const rect = e.currentTarget.getBoundingClientRect(), x = e.clientX - rect.left, y = e.clientY - rect.top;
  const i = Math.floor((y - L.top) / L.rowH), s = x < L.cx && i >= 0 && i < L.sectors.length ? L.sectors[i] : null;
  const tip = $('mf-tip');
  MF.hover = s ? s.sector : null;
  if (s) {
    tip.innerHTML = `<b>${esc(s.sector)}</b> · ${s.stocks} stocks<br>inflow <span class="up">${money(s.inflow)}</span> · outflow <span class="dn">${money(s.outflow)}</span><br>` +
      `net <span class="${cls(s.net)}">${money(s.net)}</span> · move <span class="${cls(s.change)}">${pct(s.change)}</span>` +
      `<br>volume intensity ${s.relvol == null ? '—' : f2(s.relvol) + '×'}${s.surge ? ' · <span class="warn">surge</span>' : ''}`;
    tip.style.display = 'block';
    tip.style.left = Math.min(x + 14, rect.width - tip.offsetWidth - 6) + 'px'; tip.style.top = Math.max(4, y - 10) + 'px';
  } else tip.style.display = 'none';
  if (!MF.animate) drawFlow(0);
});
$('mf-canvas').addEventListener('mouseleave', () => { MF.hover = null; $('mf-tip').style.display = 'none'; if (!MF.animate) drawFlow(0); });
window.addEventListener('resize', () => { if (MF.data) { layoutFlow(MF.data); drawFlow(0); } });

function renderFlow(d) {
  MF.data = d;
  const live = d.mode === 'intraday';
  $('mf-meta').textContent = (live ? `intraday · ${d.snapshots} snapshot${d.snapshots === 1 ? '' : 's'} · as of ${ist(d.as_of)} IST` : `last session ${d.day} (daily bars) · intraday sweeps start at the open`);
  $('mf-source').textContent = 'sectors: ' + d.sector_source;
  const nifty = d.indices.NIFTY, vix = d.indices.INDIAVIX;
  $('mf-tiles').innerHTML = [['INFLOW', money(d.inflow), 'up'], ['OUTFLOW', money(d.outflow), 'dn'], ['NET', money(d.net), cls(d.net)],
    ['STOCKS', d.stocks.length, ''], ['NIFTY' + (nifty?.day ? ' · ' + nifty.day : ''), nifty ? `${num(nifty.price, 2)} ${pct(nifty.change)}` : '—', cls(nifty?.change)],
    ['INDIA VIX' + (vix?.day ? ' · ' + vix.day : ''), vix ? `${num(vix.price, 2)} ${pct(vix.change)}` : '—', vix && vix.change > 0 ? 'dn' : 'up']]
    .map(([k, v, c]) => `<div><span>${k}</span><b class="${c}">${v}</b></div>`).join('');
  if (!d.sectors.length) { $('mf-canvas').style.height = '80px'; return; }
  layoutFlow(d); drawFlow(0); startLoop();
  renderRotation(d);
}

// ============================================================================================ sector rotation
const ROT = {sel: null};
function renderRotation(d) {
  const svg = $('rot-lines');
  const lines = d.sectors.filter(s => s.line && s.line.length > 1);
  if (lines.length) {
    $('rot-meta').textContent = `turnover-weighted % change by sector through ${d.day} · ${d.snapshots} snapshots`;
    const ranked = [...lines].sort((a, b) => (b.change || 0) - (a.change || 0));
    const pick = [...ranked.slice(0, 7), ...ranked.slice(-7)].filter((s, i, a) => a.indexOf(s) === i);
    const axis = lineChart(svg, pick.map(s => ({pts: s.line.map(([t, v]) => [t, v * 100]), color: (s.change || 0) >= 0 ? GREEN : RED, width: 1.2})),
      {w: 640, h: 420, pad: [10, 132, 18, 46], zero: true, fmt: v => f2(v, 2) + '%', ticksLeft: true});
    if (axis) {                                   // end labels, nudged apart so close sectors stay readable
      const labels = pick.map(s => { const last = s.line[s.line.length - 1]; return {s, x: axis.X(last[0]) + 4, y: axis.Y(last[1] * 100) + 3}; })
        .sort((a, b) => a.y - b.y);
      for (let i = 1; i < labels.length; i++) labels[i].y = Math.max(labels[i].y, labels[i - 1].y + 12);
      const over = labels.length ? labels[labels.length - 1].y - 414 : 0;
      if (over > 0) for (let i = labels.length - 1; i >= 0; i--) labels[i].y = Math.min(labels[i].y, (labels[i + 1]?.y ?? 426) - 12);
      for (const l of labels) el('text', {x: l.x, y: l.y, fill: (l.s.change || 0) >= 0 ? GREEN : RED}, svg).textContent = `${l.s.sector} ${pct(l.s.change)}`;
    }
  } else {
    $('rot-meta').textContent = d.mode === 'intraday' ? `sector moves so far today · lines appear from the second five-minute sweep`
      : `sector moves · last session ${d.day} (intraday lines appear after the first sweeps)`;
    svg.replaceChildren(); svg.setAttribute('viewBox', '0 0 640 420');
    const rows = [...d.sectors].sort((a, b) => (b.change || 0) - (a.change || 0)).slice(0, 22);
    const max = Math.max(0.001, ...rows.map(s => Math.abs(s.change || 0))), rh = 400 / Math.max(1, rows.length), mid = 330;
    rows.forEach((s, i) => {
      const y = 10 + i * rh, w = 290 * Math.abs(s.change || 0) / max, up = (s.change || 0) >= 0;
      el('rect', {x: up ? mid : mid - w, y: y + 2, width: Math.max(1, w), height: Math.max(3, rh - 6), rx: 2, fill: up ? GREEN : RED, opacity: .8}, svg);
      el('text', {x: up ? mid - 6 : mid + 6, y: y + rh / 2 + 2, 'text-anchor': up ? 'end' : 'start'}, svg).textContent = `${s.sector} ${pct(s.change)}`;
    });
    el('line', {x1: mid, x2: mid, y1: 4, y2: 414, stroke: 'rgba(220,225,235,.25)'}, svg);
  }
  const movers = d.stocks.filter(s => s.change != null);
  const bull = [...movers].sort((a, b) => b.change - a.change).filter(s => s.change > 0).slice(0, 9);
  const bear = [...movers].sort((a, b) => a.change - b.change).filter(s => s.change < 0).slice(0, 9);
  const tile = s => `<div class="rtile${ROT.sel === s.symbol ? ' sel' : ''}" data-s="${esc(s.symbol)}" tabindex="0" role="button" aria-label="${esc(s.symbol)}">` +
    `<div class="s">${esc(s.symbol)}</div><div class="p ${cls(s.change)}">${pct(s.change)}</div><div class="l">${esc(s.label)}</div><svg></svg></div>`;
  $('rot-bull').innerHTML = bull.map(tile).join('') || '<p class="muted">No gainers.</p>';
  $('rot-bear').innerHTML = bear.map(tile).join('') || '<p class="muted">No decliners.</p>';
  const bySym = Object.fromEntries(d.stocks.map(s => [s.symbol, s]));
  for (const t of document.querySelectorAll('.rtile')) {
    const s = bySym[t.dataset.s];
    spark(t.querySelector('svg'), (s.line || []).map(p => p[1]), (s.change || 0) >= 0 ? GREEN : RED);
  }
  if (!ROT.sel || !bySym[ROT.sel]) ROT.sel = (bull[0] || bear[0] || {}).symbol;
  if (ROT.sel) card(bySym[ROT.sel]);
}
function card(s) {
  if (!s) return;
  ROT.sel = s.symbol;
  for (const t of document.querySelectorAll('.rtile')) t.classList.toggle('sel', t.dataset.s === s.symbol);
  const up = (s.change || 0) >= 0, pv = s.pivots;
  $('rot-card').innerHTML = `<div style="display:flex;justify-content:space-between;align-items:center;gap:8px">` +
    `<b>${stock(s.symbol)}</b><span class="badge ${up ? 'up' : 'dn'}">${up ? 'BULLISH' : 'BEARISH'}</span></div>` +
    `<div class="big ${cls(s.change)}">${pct(s.change)}</div><div class="muted" style="font:11px var(--mono)">₹${num(s.price, 2)} · ${esc(s.sector)} · ${esc(s.label)}</div>` +
    `<svg id="rot-mini"></svg>` +
    (pv ? '' : '<p class="note">Pivots need the previous session’s bar in the archive (backfilled after the close).</p>') +
    `<div class="levels"><div>SUPPORT<b>${pv ? num(pv.s1, 2) : '—'}</b></div><div>PIVOT ZONE<b>${pv ? num(pv.pivot, 2) : '—'}</b></div><div>RESISTANCE<b>${pv ? num(pv.r1, 2) : '—'}</b></div></div>` +
    kv('VWAP (avg traded price)', s.vwap ? '₹' + num(s.vwap, 2) : '—') + kv('Money flow', money(s.flow), cls(s.flow)) +
    kv('Close location (CLV)', f2(s.clv)) + kv('Volume intensity', s.relvol == null ? '—' : f2(s.relvol) + '×') +
    kv('Day range', s.low && s.high ? `${num(s.low, 2)} – ${num(s.high, 2)}` : '—');
  const pts = (s.line || []).map(p => [p[0], p[1]]);
  const mini = $('rot-mini');
  if (pts.length > 1) {
    const extra = [];
    if (pv) extra.push({pts: [[pts[0][0], pv.s1], [pts[pts.length - 1][0], pv.s1]], color: GREEN, dash: '3 3', width: 1},
                       {pts: [[pts[0][0], pv.r1], [pts[pts.length - 1][0], pv.r1]], color: RED, dash: '3 3', width: 1});
    lineChart(mini, [{pts, color: up ? GREEN : RED, width: 1.6}, ...extra], {w: 300, h: 90, pad: [4, 44, 6, 2], fmt: v => num(v, 1)});
  } else mini.outerHTML = '<p class="note">Intraday line appears after the first five-minute sweeps.</p>';
}
for (const id of ['rot-bull', 'rot-bear']) {
  $(id).addEventListener('click', e => { const t = e.target.closest('.rtile'); if (t && MF.data) card(MF.data.stocks.find(s => s.symbol === t.dataset.s)); });
  $(id).addEventListener('keydown', e => { if ((e.key === 'Enter' || e.key === ' ') && e.target.classList.contains('rtile')) { e.preventDefault(); e.target.click(); } });
}

async function loadFlow() {
  try { renderFlow(await api('quant/moneyflow')); }
  catch (e) { $('mf-meta').textContent = 'Money flow unavailable: ' + e.message; }
}

// ================================================================================================ blueprint
const BP = {data: null, open: null};
const icon = st => st === 'pass' ? '<span class="gi pass" title="pass">✓</span>' : st === 'fail' ? '<span class="gi fail" title="fail">✗</span>' : '<span class="gi na" title="data not available">–</span>';
function gatesHtml(gates) {
  return '<ul class="gates">' + gates.map(g => `<li>${icon(g.status)}<span>${esc(g.name)}` +
    (g.value != null && g.value !== '' ? ` <span class="v">${esc(typeof g.value === 'number' ? f2(g.value) : g.value)}</span>` : '') +
    (g.status === 'n/a' && g.need ? ` <span class="v">needs ${esc(g.need)}</span>` : '') + '</span></li>').join('') + '</ul>';
}
function summary(s) {
  const g = s.signal;
  if (!g) return 'No plan: inputs missing.';
  if (s.id === 'S1') return `${g.regime_name || '—'} · equity ${Math.round(g.equity * 100)}% / fixed income ${Math.round(g.fixed_income * 100)}% · ${g.holdings.length} holdings · rebalance ${g.next_rebalance}`;
  if (s.id === 'S2') return `${g.short_put}P / ${g.short_call}C · wings ${g.long_put}/${g.long_call} · credit ${f2(g.credit_points, 1)} pts (${money(g.credit_inr)}) · expiry ${g.expiry}`;
  if (s.id === 'S3') return `${g.short_put}P / ${g.short_call}C · wings ±150 · credit ${f2(g.credit_points, 1)} pts`;
  if (s.id === 'S4') return `${g.qualified} of ${g.tested} pairs qualify · hurdle ${f2(g.hurdle_pct)}% · Bank Nifty/Nifty: ${esc(g.banknifty_nifty?.signal || g.banknifty_nifty?.status || '—')}`;
  if (s.id === 'S5') return `${g.pead.length} recent filings · entries: ${g.entries.length ? g.entries.map(esc).join(', ') : 'none'}`;
  return '';
}
function renderBlueprint(d) {
  BP.data = d;
  const c = d.context, hmm = c.hmm || {}, rule = c.rule || {};
  const chip = (k, v, cl = '') => `<span class="chip">${k} <b class="${cl}">${v}</b></span>`;
  $('bp-context').innerHTML = chip('REGIME', esc(c.regime_name || '—')) +
    chip('RULE', rule.regime ? `R${rule.regime}` : '—') + chip('HMM', hmm.regime ? `R${hmm.regime} ${f2((hmm.probabilities || {})[hmm.regime] * 100, 0)}%` : '—') +
    chip('CONFIRMED', c.confirmed ? 'yes' : 'no', c.confirmed ? 'up' : 'warn') +
    chip('NIFTY', c.spot ? num(c.spot, 2) : '—') + chip('200-DMA', rule.sma200 ? num(rule.sma200, 0) : '—') +
    chip('INDIA VIX', c.vix ? f2(c.vix) + (c.vix_as_of && c.vix_as_of !== 'live' ? ` <span class="muted">${esc(c.vix_as_of)}</span>` : '') : '—') + chip('RV10', c.rv10 ? f2(c.rv10 * 100) + '%' : '—') +
    chip('VRP', c.vix && c.rv10 ? f2(c.vix - c.rv10 * 100) + ' pts' : '—', c.vix && c.rv10 && c.vix > c.rv10 * 100 ? 'up' : 'dn');
  $('bp-cards').innerHTML = d.strategies.map((s, i) => s.error ? `<div class="card"><h3>Strategy ${i + 1}</h3><p class="dn">${esc(s.error)}</p></div>` :
    `<div class="card" data-id="${s.id}"><div class="sid">${s.id} · SLEEVE ${esc(s.sleeve)}</div><h3>${esc(s.name)}</h3>${gatesHtml(s.gates)}` +
    `<div class="sig">${summary(s)}</div><div class="row"><button class="btn sm" data-act="detail">DETAILS</button>` +
    (s.id === 'S3' ? '<button class="btn sm" disabled title="needs intraday Nifty history">NO BACKTEST</button>' : '<button class="btn sm" data-act="bt">BACKTEST</button>') +
    '</div></div>').join('') + '<div class="detail" id="bp-detail" hidden></div>';
  renderPortfolio(d.portfolio);
  renderJournal(d.journal || []);
  if (BP.open) openDetail(BP.open.id, BP.open.kind);
}
function openDetail(id, kind) {
  const s = BP.data.strategies.find(x => x.id === id); if (!s) return;
  BP.open = {id, kind};
  const box = $('bp-detail'); box.hidden = false;
  if (kind === 'bt') { backtest(s, box); return; }
  const g = s.signal || {};
  let html = `<h4>${s.id} · ${esc(s.name)}</h4>`;
  if (s.id === 'S1') {
    html += `<div class="two">${kv('Regime', g.regime_name || '—')}${kv('Equity / fixed income', `${Math.round((g.equity || 0) * 100)}% / ${Math.round((g.fixed_income || 0) * 100)}%`)}` +
      `${kv('Factor weights', Object.entries(g.factor_weights || {}).map(([k, v]) => `${k} ${Math.round(v * 100)}%`).join(' · '))}` +
      `${kv('Fixed income', 'liquid / T-bill 50% · 8-13y G-Sec 50%')}${kv('Next rebalance', g.next_rebalance)}` +
      `${kv('Coverage (stocks)', Object.entries(g.coverage || {}).map(([k, v]) => `${k} ${v}`).join(' · '))}</div>` +
      `<p class="note">${esc(g.fixed_income_split?.note || '')}</p>` +
      table(['Stock', 'Sector', '#Weight', '#Momentum z', '#Low-vol z', '#Value z', '#Quality z', '#Composite', '#Rank'],
        (g.holdings || []).map(h => `<tr><td>${stock(h.symbol)}</td><td>${esc(h.sector)}</td><td class="num">${pct(h.weight, 1).replace('+', '')}</td>` +
          `<td class="num">${f2(h.momentum)}</td><td class="num">${f2(h.low_vol)}</td><td class="num">${f2(h.value)}</td><td class="num">${f2(h.quality)}</td>` +
          `<td class="num">${f2(h.composite)}</td><td class="num">${h.rank}</td></tr>`), 'No holdings.', true);
  } else if (s.id === 'S2' || s.id === 'S3') {
    if (!s.signal) html += '<p class="muted">No plan until the inputs are available.</p>';
    else {
      html += (g.legs ? table(['Side', 'Type', '#Strike', '#Model premium'], g.legs.map(l => `<tr><td class="${l[0] === 'SELL' ? 'dn' : 'up'}">${l[0]}</td><td>${l[1]}</td><td class="num">${num(l[2], 0)}</td><td class="num">${f2(l[3])}</td></tr>`)) : '') +
        '<div class="two">' + Object.entries(g).filter(([k]) => !['legs', 'exits'].includes(k)).map(([k, v]) =>
          kv(k.replace(/_/g, ' '), typeof v === 'number' ? (k.includes('inr') ? money(v) : k.includes('share') || k.includes('ratio') ? f2(v, 3) : f2(v)) : String(v))).join('') + '</div>' +
        `<p class="note">Exits: ${esc(g.exits)}</p>`;
    }
    html += `<p class="note">${esc(s.model || '')}</p>`;
  } else if (s.id === 'S4') {
    const ok = v => v ? '<span class="up">✓</span>' : '<span class="dn">✗</span>';
    html += `<p class="note">Two-leg futures round trip ${f2(g.two_leg_cost_bps, 1)} bp; the z 2.0 → 0.25 move must be ≥ ${f2(g.hurdle_pct)}%. ${esc(g.rules)}</p>` +
      table(['Pair', 'Sector', '#β', '#ADF p', '#Half-life', '#Hurst', '#z', '#Move %', 'FDR', 'H', 'HL', 'Cost', 'Signal'],
        (g.pairs || []).map(p => `<tr><td>${esc(p.pair)}</td><td>${esc(p.sector)}</td><td class="num">${f2(p.beta)}</td><td class="num">${f2(p.p, 4)}</td>` +
          `<td class="num">${p.half_life == null ? '∞' : f2(p.half_life, 1)}</td><td class="num">${f2(p.hurst)}</td><td class="num">${f2(p.z)}</td>` +
          `<td class="num">${f2(p.expected_move_pct)}</td><td>${ok(p.checks.fdr)}</td><td>${ok(p.checks.hurst)}</td><td>${ok(p.checks.half_life)}</td>` +
          `<td>${ok(p.checks.cost)}</td><td>${esc(p.signal || (p.qualified ? '' : 'not qualified'))}</td></tr>`), 'No pairs with a year of shared history.', true) +
      `<p class="note">Bank Nifty / Nifty log ratio: ${g.banknifty_nifty?.z != null ? 'z ' + f2(g.banknifty_nifty.z) + ' · ' + esc(g.banknifty_nifty.signal) : esc(g.banknifty_nifty?.status || '—')}</p>`;
  } else if (s.id === 'S5') {
    const ok = v => v === null || v === undefined ? '<span class="muted">–</span>' : v ? '<span class="up">✓</span>' : '<span class="dn">✗</span>';
    html += `<p class="note">${esc(g.rules)} · scheduled events: ${(g.events || []).map(esc).join(', ') || 'none listed'}</p>` +
      table(['Stock', 'Quarter', '#SUE', '#Cutoff', '#2-day abnormal', '#Delivery %', 'Top decile', '+2.5–12%', 'Dlv ≥ 50', 'Ex-Nifty 50', 'Enter'],
        (g.pead || []).map(p => `<tr><td>${stock(p.symbol)}</td><td>${esc(p.period_end)}</td><td class="num">${f2(p.sue)}</td><td class="num">${f2(p.cutoff)}</td>` +
          `<td class="num ${cls(p.abnormal_2d)}">${pct(p.abnormal_2d)}</td><td class="num">${f2(p.delivery_pct, 1)}</td><td>${ok(p.checks.top_decile_sue)}</td>` +
          `<td>${ok(p.checks.abnormal_2_12)}</td><td>${ok(p.checks.delivery_50)}</td><td>${ok(p.checks.ex_nifty50)}</td><td>${p.enter ? '<b class="up">ENTER</b>' : '—'}</td></tr>`),
        'No results filed in the last 21 days.', true);
  }
  box.innerHTML = html;
  box.scrollIntoView({block: 'nearest', behavior: reduceMotion ? 'auto' : 'smooth'});
}
async function backtest(s, box) {
  box.innerHTML = `<h4>${s.id} backtest · ${esc(s.name)}</h4><p class="muted">Running the backtest on the archive…</p>`;
  try {
    const r = await api(`quant/backtest?strategy=${s.id}`);
    if (BP.open?.id !== s.id || BP.open?.kind !== 'bt') return;
    if (r.error) { box.innerHTML = `<h4>${s.id} backtest</h4><p class="dn">${esc(r.error)}</p>`; return; }
    const dsr = r.dsr || {};
    const rows = [];
    if (r.cagr != null) rows.push(kv('Period', `${r.start} → ${r.end}`), kv('CAGR', pct(r.cagr), cls(r.cagr)), kv('Nifty CAGR (price)', pct(r.benchmark_cagr), cls(r.benchmark_cagr)),
      kv('Volatility', pct(r.vol).replace('+', '')));
    if (r.count != null) rows.push(kv('Trades', r.count), kv('Win rate', r.win_rate == null ? '—' : Math.round(r.win_rate * 100) + '%'),
      kv('Profit factor', f2(r.profit_factor)), kv('Average trade', pct(r.avg_return), cls(r.avg_return)));
    if (r.trade_count != null) rows.push(kv('Trades', r.trade_count), kv('Re-tests', r.retests ?? '—'), kv('Win rate', r.win_rate == null ? '—' : Math.round(r.win_rate * 100) + '%'));
    if (r.total_pnl != null) rows.push(kv('Net P&L', money(r.total_pnl), cls(r.total_pnl)));
    rows.push(kv('Sharpe (annual)', f2(r.sharpe)), kv('Max drawdown', pct(r.max_dd), 'dn'),
      kv('Deflated Sharpe', dsr.dsr == null ? '—' : f2(dsr.dsr, 3), dsr.pass ? 'up' : 'dn'),
      kv('Noise hurdle (N trials)', dsr.hurdle_annual == null ? '—' : `${f2(dsr.hurdle_annual)} (N=${dsr.n_trials})`),
      kv('Verdict at 95%', dsr.pass == null ? '—' : dsr.pass ? 'PASS' : 'FAIL', dsr.pass ? 'up' : 'dn'),
      kv('Min track record', dsr.min_track_record_years == null ? '∞' : f2(dsr.min_track_record_years, 1) + ' yrs'));
    let notes = [r.model, r.filters, r.survivorship ? 'survivorship: ' + r.survivorship : '', r.cost_drag != null ? `cost drag ${pct(r.cost_drag)}` : '',
                 r.gate_counts ? `gate passes over ${r.gate_counts.tested} pair tests: FDR ${r.gate_counts.fdr}, Hurst ${r.gate_counts.hurst}, half-life ${r.gate_counts.half_life}, cost ${r.gate_counts.cost}` : '']
      .filter(Boolean).map(esc).join(' · ');
    box.innerHTML = `<h4>${s.id} backtest · ${esc(s.name)}</h4><div class="bt"><div>${rows.join('')}</div><div><svg class="chart" id="bt-chart"></svg>` +
      `<p class="note">${notes}</p></div></div>` + (r.trades && r.trades.length ? table(Object.keys(r.trades[0]).map(k => k.replace(/_/g, ' ')),
        r.trades.slice(-12).reverse().map(t => '<tr>' + Object.entries(t).map(([k, v]) => `<td class="${typeof v === 'number' ? 'num' : ''}">${
          typeof v === 'number' ? (['return', 'excess'].includes(k) ? pct(v) : k === 'pnl' || k.includes('loss') || k === 'margin' ? money(v) : f2(v)) : esc(v)}</td>`).join('') + '</tr>'), 'No trades.', true) : '');
    const curve = (r.curve || []).filter(p => p[1] != null);
    const toT = p => Date.parse(p[0]) / 1000;
    const series = [{pts: curve.map(p => [toT(p), p[1]]), color: GREEN, width: 1.6}];
    if (curve.some(p => p[2] != null)) series.push({pts: curve.filter(p => p[2] != null).map(p => [toT(p), p[2]]), color: MUTED, width: 1, dash: '4 3'});
    lineChart($('bt-chart'), series, {w: 600, h: 200, fmt: v => f2(v, 2)});
  } catch (e) { box.innerHTML = `<h4>${s.id} backtest</h4><p class="dn">${esc(e.message)}</p>`; }
}
$('bp-cards').addEventListener('click', e => {
  const b = e.target.closest('button[data-act]'); if (!b) return;
  const id = b.closest('.card').dataset.id, kind = b.dataset.act;
  if (BP.open && BP.open.id === id && BP.open.kind === kind) { BP.open = null; $('bp-detail').hidden = true; return; }
  openDetail(id, kind);
});
async function loadBlueprint() {
  try { renderBlueprint(await api('quant/blueprint')); }
  catch (e) { $('bp-cards').innerHTML = `<p class="dn">${esc(e.message)}</p>`; }
}
$('bp-refresh').addEventListener('click', loadBlueprint);

// ================================================================================================ portfolio
function renderPortfolio(p) {
  if (!p) return;
  const s = p.stats, mc = p.monte_carlo, c = p.collateral;
  $('pf-body').innerHTML =
    table(['Sleeve', 'Strategies', '#Weight', '#Assumed return', '#Assumed vol'], p.sleeves.map(x =>
      `<tr><td>${x.sleeve}</td><td>${x.strategies.join(', ')}</td><td class="num">${Math.round(x.weight * 100)}%</td><td class="num">${pct(x.mu, 1)}</td><td class="num">${pct(x.vol, 1).replace('+', '')}</td></tr>`)) +
    `<div class="two" style="margin-top:8px">${kv('Expected return', pct(s.return))}${kv('Volatility', pct(s.vol).replace('+', ''))}${kv('Sharpe (rf 6.5%)', f2(s.sharpe))}` +
    `${kv('Daily 95% CVaR (t5)', pct(s.cvar95_daily), 'dn')}${kv('Full Kelly leverage', f2(p.kelly.leverage) + '×', 'warn')}${kv('Quarter Kelly', f2(p.quarter_kelly.leverage) + '×')}` +
    `${kv('Capital', money(p.capital))}${kv('Usable F&O margin (50:50)', money(c.usable_margin))}${kv('Peak margin ceiling (35%)', money(c.peak_margin_ceiling))}` +
    `${kv('Idle non-cash collateral', money(c.idle_non_cash))}</div>` +
    `<div class="ph sub"><span><b>3-YEAR MONTE CARLO</b> <em>${num(mc.paths)} Student-t${mc.df} paths · median and 5–95% band</em></span></div><svg class="chart" id="mc-chart"></svg>` +
    table(['', '#Median CAGR', '#95th pct drawdown', '#99th pct drawdown', '#P(loss)'], ['unmanaged', 'managed'].map(k =>
      `<tr><td>${k === 'managed' ? 'Drawdown deleveraging' : 'Unmanaged'}</td><td class="num">${pct(mc[k].median_cagr)}</td><td class="num dn">${pct(mc[k].dd_p95)}</td>` +
      `<td class="num dn">${pct(mc[k].dd_p99)}</td><td class="num">${Math.round(mc[k].prob_loss * 1000) / 10}%</td></tr>`)) +
    `<p class="note">Deleveraging: 1.0× until −5% drawdown, linear to 0.35× at −12%, 0.20× beyond; released capital earns the risk-free rate.</p>` +
    `<div class="ph sub"><span><b>KILL SWITCHES</b></span></div>${gatesHtml(p.kill_switches)}` +
    `<div class="ph sub"><span><b>DEPLOYMENT STAGES</b></span></div><ol class="steps">${p.deployment.map(x => `<li>${esc(x)}</li>`).join('')}</ol>`;
  const fan = k => mc[k].fan.map((r, i) => [i * 6, r]);
  const un = fan('unmanaged'), man = fan('managed');
  lineChart($('mc-chart'), [
    {pts: un.map(([x, r]) => [x, r[2]]), color: 'rgba(255,93,125,.35)', width: 1, dash: '2 3'},
    {pts: un.map(([x, r]) => [x, r[0]]), color: 'rgba(255,93,125,.35)', width: 1, dash: '2 3'},
    {pts: un.map(([x, r]) => [x, r[1]]), color: RED, width: 1.4},
    {pts: man.map(([x, r]) => [x, r[0]]), color: 'rgba(46,230,166,.45)', width: 1, dash: '2 3'},
    {pts: man.map(([x, r]) => [x, r[1]]), color: GREEN, width: 1.6}], {w: 600, h: 170, fmt: v => f2(v, 2) + '×'});
}

// ================================================================================================ journal
function renderJournal(rows) {
  $('jr-body').innerHTML = table(['Day', 'Regime', '#India VIX', 'S1', 'S2', 'S3', 'S4', 'S5'], [...rows].reverse().map(r => {
    const cell = id => { const s = (r.strategies || {})[id]; if (!s) return '<td>—</td>';
      const pass = s.gates.filter(g => g === 'pass').length; return `<td title="${esc(s.signal || '')}">${pass}/${s.gates.length} gates${s.signal ? ' · ' + esc(s.signal) : ''}</td>`; };
    return `<tr><td>${esc(r.day)}</td><td>R${r.regime ?? '—'}</td><td class="num">${f2(r.vix)}</td>${['S1', 'S2', 'S3', 'S4', 'S5'].map(cell).join('')}</tr>`;
  }), 'The first entry is written when this page is first opened each day.', true);
}

// ================================================================================================ formula lab
const LAB = {
  costs: {fields: [['segment', 'Segment', 'futures', ['delivery', 'intraday', 'futures', 'futures_pre', 'options']], ['value', 'Value per leg ₹', 1690000],
                   ['legs', 'Legs', 1], ['units', 'Units (qty)', 65], ['slip_bps', 'Slippage bp (one way)', 0], ['slip_points', 'Slippage pts/unit/leg', 0.75]],
          show: r => `<div class="two">${kv('STT', '₹' + num(r.stt, 2))}${kv('Exchange + SEBI + stamp + GST + DP', '₹' + num(r.other, 2))}${kv('Brokerage', '₹' + num(r.brokerage, 2))}` +
            `${kv('Explicit total', `₹${num(r.explicit, 2)} (${f2(r.explicit_bps)} bp)`)}${kv('Slippage', '₹' + num(r.slippage, 2))}${kv('All-in', `₹${num(r.all_in, 2)} (${f2(r.all_in_bps)} bp)`, 'warn')}` +
            `${r.breakeven_points != null ? kv('Breakeven', f2(r.breakeven_points) + ' pts' + (r.segment === 'options' ? '/leg' : ''), 'warn') : ''}${r.explicit_points != null ? kv('Explicit only', f2(r.explicit_points) + ' pts') : ''}</div>`,
          note: 'Post-April 2026 NSE schedule: STT 0.1% each side delivery, 0.025% intraday sell, 0.05% futures sell, 0.15% options sell; exchange 0.00307% / 0.00183% / 0.03553% of premium; SEBI ₹10/crore; stamp 0.015% / 0.003% / 0.002% buy side; GST 18%; ₹20/order F&O and intraday. Presets: 26,000 × 65 Nifty lot, 0.75-pt slippage → 16.93-pt breakeven (the note’s table).'},
  dsr: {fields: [['sr', 'Annual Sharpe', 1.5], ['n', 'Independent trials N', 50], ['v', 'Trial Sharpe variance', 0.25], ['t', 'Observations T', 1260],
                 ['skew', 'Skewness', 0], ['kurt', 'Kurtosis (raw)', 3], ['periods', 'Periods / year', 252]],
        show: r => `<div class="two">${kv('Noise hurdle SR₀*', f2(r.hurdle_annual))}${kv('Deflated Sharpe probability', f2(r.dsr, 4), r.pass ? 'up' : 'dn')}` +
          `${kv('95% verdict', r.pass ? 'PASS' : 'FAIL', r.pass ? 'up' : 'dn')}${kv('Min track record', r.min_track_record_years == null ? '∞' : f2(r.min_track_record_years, 2) + ' yrs')}</div>`,
        note: 'Bailey & López de Prado (2014). The note: annual Sharpe 1.5 over 50 trials on 1,260 days fails (DSR 0.7902, 20.76 years needed); short-vol returns (skew −1.5, kurtosis 8) need more.'},
  as: {fields: [['symbol', 'Stock', 'RELIANCE'], ['inventory', 'Inventory (shares)', 0], ['gamma', 'Risk aversion γ', 0.1], ['k', 'Order-arrival decay k', 1.5], ['horizon', 'Horizon (sessions)', 1]],
       show: r => `<div class="two">${kv('Mid', '₹' + num(r.mid, 2))}${kv('σ per session', '₹' + num(r.sigma_per_session, 2))}${kv('Reservation price', '₹' + num(r.reservation, 2))}` +
         `${kv('Inventory skew', '₹' + num(r.skew, 2), cls(r.skew))}${kv('Optimal spread', '₹' + num(r.spread, 2))}${kv('Bid / ask', `₹${num(r.bid, 2)} / ₹${num(r.ask, 2)}`)}</div>`,
       note: 'Avellaneda & Stoikov: r = s − qγσ²(T−t); δ = γσ²(T−t) + (2/γ)·ln(1 + γ/k). Market makers skew quotes against inventory; a teaching tool, not a quoting engine.'},
  bsm: {fields: [['kind', 'Type', 'call', ['call', 'put']], ['spot', 'Spot', 26000], ['strike', 'Strike', 26400], ['dte', 'Days to expiry', 6], ['iv', 'IV %', 15], ['rate', 'Rate %', 6.5]],
        show: r => `<div class="two">${kv('Price', f2(r.price))}${kv('Delta', f2(r.delta, 3))}${kv('Gamma', f2(r.gamma, 5))}${kv('Theta / day', f2(r.theta))}${kv('Vega / vol pt', f2(r.vega))}</div>`,
        note: 'Black-Scholes-Merton. Strategy 2 sells the ~16-delta call and ~15-delta put (with OTM put skew) and buys wings 300 points out.'},
  collateral: {fields: [['equity', 'Pledged equity ₹', 5500000], ['cash', 'Liquid / T-bill ETFs ₹', 4500000], ['equity_haircut', 'Equity haircut', 0.2], ['cash_haircut', 'Cash-equivalent haircut', 0.075], ['peak', 'Peak margin share', 0.35]],
               show: r => `<div class="two">${kv('Non-cash collateral', money(r.non_cash))}${kv('Cash-equivalent', money(r.cash_equivalent))}${kv('Usable F&O margin', money(r.usable_margin), 'up')}` +
                 `${kv('Peak margin ceiling', money(r.peak_margin_ceiling))}${kv('Idle (over 50:50)', money(r.idle_non_cash), r.idle_non_cash > 0 ? 'warn' : '')}</div>`,
               note: 'SEBI 1 Apr 2026: at least half of F&O collateral in cash or cash equivalents; pledged equity counts only up to that amount. The note: ₹55 L + ₹45 L → ₹83.2 L usable, ₹29 L peak.'},
  mc: {fields: [['mu', 'Expected return', 0.1746], ['vol', 'Volatility', 0.1003], ['paths', 'Paths', 4000]],
       show: r => table(['', '#Median CAGR', '#95th pct DD', '#99th pct DD'], ['unmanaged', 'managed'].map(k =>
         `<tr><td>${k}</td><td class="num">${pct(r[k].median_cagr)}</td><td class="num dn">${pct(r[k].dd_p95)}</td><td class="num dn">${pct(r[k].dd_p99)}</td></tr>`)),
       note: 'Three years of Student-t(5) daily returns; the note reports median 18.58% / 18.22% and 99th-percentile drawdowns −18.56% / −12.59%.'},
  vrp: {fields: [], show: r => r.error ? `<p class="dn">${esc(r.error)}</p>` :
         `<div class="two">${kv('India VIX', f2(r.latest.vix))}${kv('Nifty RV10 / RV21', `${f2(r.latest.rv10)}% / ${f2(r.latest.rv21)}%`)}` +
         `${kv('VRP (VIX − RV10)', f2(r.latest.vrp_points) + ' pts', cls(r.latest.vrp_points))}${kv('VIX ÷ RV10', f2(r.latest.ratio) + '×', r.latest.ratio > 1.1 ? 'up' : 'dn')}` +
         `${kv('Daily VRP t-stat', f2(r.tstat.t))}${kv('Days implied > realised', r.tstat.share_positive == null ? '—' : Math.round(r.tstat.share_positive * 100) + '%')}</div><svg class="chart" id="vrp-chart"></svg>`,
        after: r => { if (r.series) lineChart($('vrp-chart'), [{pts: r.series.map(x => [Date.parse(x[0]) / 1000, x[1]]), color: AMBER, width: 1.4},
          {pts: r.series.map(x => [Date.parse(x[0]) / 1000, x[2]]), color: BLUE, width: 1}], {w: 600, h: 170, fmt: v => f2(v, 1)}); },
        note: 'Amber: India VIX; blue: Nifty 10-day realised volatility. Strategy 2 trades only when VIX > 1.10 × RV10 and 12.5 ≤ VIX ≤ 28. The t-stat compares implied daily variance (VIX²/252) with the next day\'s squared return (the note: t = 18.3).'},
};
let labTab = 'costs';
function renderLab() {
  const spec = LAB[labTab];
  const field = ([name, label, value, options]) => options ?
    `<label>${esc(label)}<select name="${name}">${options.map(o => `<option${o === value ? ' selected' : ''}>${o}</option>`).join('')}</select></label>` :
    `<label>${esc(label)}<input name="${name}" value="${esc(value)}" ${typeof value === 'number' ? 'inputmode="decimal"' : 'spellcheck="false"'}></label>`;
  $('lab-body').innerHTML = (spec.fields.length ? `<form class="form" id="lab-form">${spec.fields.map(field).join('')}<label>&nbsp;<button class="btn primary sm" type="submit">CALCULATE</button></label></form>` : '') +
    `<div id="lab-out"><p class="muted wait">${spec.fields.length ? 'Calculating…' : 'Loading…'}</p></div><p class="note">${esc(spec.note)}</p>`;
  const form = $('lab-form');
  if (form) form.addEventListener('submit', e => { e.preventDefault(); calc(); });
  calc();
}
async function calc() {
  const spec = LAB[labTab], tab = labTab, params = new URLSearchParams({name: tab === 'mc' ? 'montecarlo' : tab});
  const form = $('lab-form');
  if (form) for (const [k, v] of new FormData(form)) params.set(k, String(v).trim());
  try {
    const r = await api('quant/formula?' + params);
    if (tab !== labTab) return;
    $('lab-out').innerHTML = spec.show(r);
    if (spec.after) spec.after(r);
  } catch (e) { if (tab === labTab) $('lab-out').innerHTML = `<p class="dn">${esc(e.message)}</p>`; }
}
$('lab-tabs').addEventListener('click', e => {
  const b = e.target.closest('button'); if (!b) return;
  labTab = b.dataset.tab;
  for (const x of $('lab-tabs').querySelectorAll('button')) x.classList.toggle('on', x === b);
  renderLab();
});

// ================================================================================================ start
renderLab();
loadFlow();
loadBlueprint();
setInterval(() => { if (!document.hidden) loadFlow(); }, 60000);
setInterval(() => { if (!document.hidden) loadBlueprint(); }, 300000);
})();
