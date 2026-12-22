/* Avyakta · Order Flow River: buyer vs seller volume streams for one stock, and net flow by sector/stock. */
(() => {
'use strict';
const {$, num, pct, money, esc, api} = Z;
Z.header('FLOW');
const NS = 'http://www.w3.org/2000/svg';
const GREEN = '#2ee6a6', RED = '#ff5d7d', AMBER = '#ffc56b', BLUE = '#6aa8ff', MUTED = '#8b919e';
const PALETTE = ['#2ee6a6', '#6aa8ff', '#ffc56b', '#b18cff', '#4fe3ff', '#ff8f6b', '#9be35d', '#ff6bd5', '#e8e36b', '#6bffb8', '#8aa0ff', '#ffb36b', '#9aa3b2'];
const q = new URLSearchParams(location.search);
if (q.get('symbol')) $('symbol').value = q.get('symbol').toUpperCase();
const ist = t => new Date(t * 1000).toLocaleString('en-IN', {timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false});
const istDay = t => new Date(t * 1000).toLocaleDateString('en-IN', {timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short'});

function el(tag, attrs, parent) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, v);
  if (parent) parent.append(e);
  return e;
}
/** Smooth path through points (Catmull-Rom as cubic Béziers). */
function smooth(pts) {
  if (!pts.length) return '';
  let d = `M${pts[0][0].toFixed(1)},${pts[0][1].toFixed(1)}`;
  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = pts[Math.max(0, i - 1)], p1 = pts[i], p2 = pts[i + 1], p3 = pts[Math.min(pts.length - 1, i + 2)];
    const c1 = [p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6], c2 = [p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6];
    d += `C${c1[0].toFixed(1)},${c1[1].toFixed(1)} ${c2[0].toFixed(1)},${c2[1].toFixed(1)} ${p2[0].toFixed(1)},${p2[1].toFixed(1)}`;
  }
  return d;
}
/** A closed band between an upper and a lower edge. */
function band(top, bottom) {
  const back = bottom.slice().reverse();
  return smooth(top) + 'L' + smooth(back).slice(1) + 'Z';
}
function gradient(svg, id, color, up) {
  const defs = svg.querySelector('defs') || el('defs', {}, svg);
  const g = el('linearGradient', {id, x1: 0, x2: 0, y1: up ? 1 : 0, y2: up ? 0 : 1}, defs);
  el('stop', {offset: '0%', 'stop-color': color, 'stop-opacity': .85}, g);
  el('stop', {offset: '100%', 'stop-color': color, 'stop-opacity': .15}, g);
}
const tip = (box, svg, html, evt) => {
  const r = svg.getBoundingClientRect(), x = evt.clientX - r.left;
  box.innerHTML = html; box.style.display = 'block';
  box.style.left = Math.min(Math.max(8, x + 14), r.width - box.offsetWidth - 8) + 'px'; box.style.top = '10px';
};

// ------------------------------------------------------------------------------------------ stock river
function drawStock(d) {
  const svg = $('s-river'); svg.replaceChildren();
  const B = d.bars, n = B.length, W = 1000, L = 6, R = 940, xs = i => L + (R - L) * i / Math.max(1, n - 1);
  gradient(svg, 'gBuy', GREEN, true); gradient(svg, 'gSell', RED, false);
  // price band (top)
  const lo = Math.min(...B.map(b => b.c)), hi = Math.max(...B.map(b => b.c)), py = c => 20 + 110 * (1 - (c - lo) / (hi - lo || 1));
  el('path', {d: smooth(B.map((b, i) => [xs(i), py(b.c)])), fill: 'none', stroke: '#dfe3ea', 'stroke-width': 1.4}, svg);
  el('text', {x: R + 6, y: py(hi) + 4}, svg).textContent = num(hi, 2);
  el('text', {x: R + 6, y: py(lo) + 4}, svg).textContent = num(lo, 2);
  // the river: buy above, sell below the centre line
  const mid = 245, maxv = Math.max(...B.map(b => Math.max(b.buy, b.sell))) || 1, h = v => 88 * Math.sqrt(v / maxv);
  const centre = B.map((b, i) => [xs(i), mid]);
  el('path', {d: band(B.map((b, i) => [xs(i), mid - h(b.buy)]), centre), fill: 'url(#gBuy)'}, svg);
  el('path', {d: band(centre, B.map((b, i) => [xs(i), mid + h(b.sell)])), fill: 'url(#gSell)'}, svg);
  const maxd = Math.max(...B.map(b => Math.abs(b.delta))) || 1;
  el('path', {d: smooth(B.map((b, i) => [xs(i), mid - 60 * b.delta / maxd])), fill: 'none', stroke: '#ffffff', 'stroke-width': 1.2, 'stroke-opacity': .8}, svg);
  el('line', {x1: L, x2: R, y1: mid, y2: mid, stroke: 'rgba(220,225,235,.18)', 'stroke-dasharray': '3 4'}, svg);
  el('text', {x: R + 6, y: mid - 70}, svg).textContent = 'BUY';
  el('text', {x: R + 6, y: mid + 76}, svg).textContent = 'SELL';
  // cumulative delta + VPIN (bottom)
  const cmin = Math.min(...B.map(b => b.cum)), cmax = Math.max(...B.map(b => b.cum)), cy = v => 350 + 60 * (1 - (v - cmin) / (cmax - cmin || 1));
  el('path', {d: smooth(B.map((b, i) => [xs(i), cy(b.cum)])), fill: 'none', stroke: BLUE, 'stroke-width': 1.6}, svg);
  const vp = B.map((b, i) => b.vpin == null ? null : [xs(i), 410 - 60 * b.vpin]).filter(Boolean);
  if (vp.length) el('path', {d: smooth(vp), fill: 'none', stroke: AMBER, 'stroke-width': 1.2, 'stroke-dasharray': '4 3'}, svg);
  el('text', {x: L, y: 345}, svg).textContent = 'cumulative delta (blue) · VPIN (amber, dashed)';
  // time axis
  for (let k = 0; k <= 5; k++) {
    const i = Math.round((n - 1) * k / 5);
    el('text', {x: xs(i) - (k === 5 ? 60 : 0), y: 436}, svg).textContent = d.interval === '1d' ? istDay(B[i].t) : ist(B[i].t);
  }
  // hover
  const cursor = el('line', {y1: 10, y2: 420, stroke: 'rgba(220,225,235,.35)', visibility: 'hidden'}, svg);
  svg.onmousemove = e => {
    const r = svg.getBoundingClientRect(), x = (e.clientX - r.left) / r.width * W;
    const i = Math.max(0, Math.min(n - 1, Math.round((x - L) / (R - L) * (n - 1)))), b = B[i];
    cursor.setAttribute('x1', xs(i)); cursor.setAttribute('x2', xs(i)); cursor.setAttribute('visibility', 'visible');
    tip($('s-tip'), svg, `${esc(ist(b.t))} IST<br>close ${num(b.c, 2)}<br><span style="color:${GREEN}">buy ${num(b.buy, 0)}</span> · ` +
      `<span style="color:${RED}">sell ${num(b.sell, 0)}</span><br>net ${b.delta >= 0 ? '+' : ''}${num(b.delta, 0)} (${money(b.delta * b.c)})<br>` +
      `cum Δ ${num(b.cum, 0)} · VPIN ${b.vpin == null ? '—' : b.vpin.toFixed(3)}`, e);
  };
  svg.onmouseleave = () => { cursor.setAttribute('visibility', 'hidden'); $('s-tip').style.display = 'none'; };
}

async function loadStock() {
  const sym = $('symbol').value.trim().toUpperCase();
  if (!/^[A-Z0-9&-]{1,24}$/.test(sym)) return;
  history.replaceState(null, '', `/flow?symbol=${encodeURIComponent(sym)}`);
  try {
    const d = await api(`flow/river?symbol=${encodeURIComponent(sym)}&interval=${$('interval').value}&limit=${$('limit').value}`);
    const s = d.summary, tile = (k, v, c = '') => `<div><span>${k}</span><b class="${c}">${v}</b></div>`;
    const toxic = s.vpin_pct != null && s.vpin_pct >= .9;
    $('s-tiles').innerHTML = tile('BUYER SHARE', s.buy_share == null ? '—' : Z.share(s.buy_share, 1), s.buy_share >= .5 ? 'up' : 'dn') +
      tile('NET FLOW', money(s.net_value), s.net_value >= 0 ? 'up' : 'dn') + tile('CUMULATIVE Δ (shares)', num(s.cum_delta, 0), s.cum_delta >= 0 ? 'up' : 'dn') +
      tile('VPIN', s.vpin == null ? '—' : `${s.vpin.toFixed(3)} · ${Z.share(s.vpin_pct, 0)} pct`, toxic ? 'dn' : '') +
      tile('FLOW', toxic ? 'TOXIC · one-sided' : 'normal', toxic ? 'dn' : 'up');
    $('s-meta').textContent = `${sym} · ${d.interval} · ${d.bars.length} bars · ${d.source || ''}`;
    $('s-note').textContent = `Last bar ${ist(d.bars.at(-1).t)} IST. Green: buyer-initiated volume; red: seller-initiated; white: the net current.`;
    drawStock(d);
  } catch (e) {
    $('s-river').replaceChildren(); $('s-tiles').innerHTML = '';
    $('s-note').textContent = e.message + ($('interval').value === '1m' ? ' — 1-minute bars come from the chart feed while a Desk watches the stock.' : '');
  }
}

// ------------------------------------------------------------------------------------------ market river
function drawMarket(d) {
  const svg = $('m-river'); svg.replaceChildren();
  const T = d.times, n = T.length, W = 1000, L = 6, R = 940, xs = i => L + (R - L) * i / Math.max(1, n - 1), mid = 180;
  const color = g => PALETTE[d.groups.indexOf(g) % PALETTE.length];
  // stack positive values upward and negative downward, group by group
  const up = Array(n).fill(0), dn = Array(n).fill(0);
  let maxAbs = 1;
  for (let i = 0; i < n; i++) {
    let p = 0, m = 0;
    for (const g of d.groups) { const v = d.series[g][i]; if (v > 0) p += v; else m -= v; }
    maxAbs = Math.max(maxAbs, p, m);
  }
  const sc = v => 150 * v / maxAbs;
  for (const g of d.groups) {
    const s = d.series[g];
    const top = s.map((v, i) => [xs(i), mid - sc(up[i] + Math.max(0, v))]), base = up.map((u, i) => [xs(i), mid - sc(u)]);
    el('path', {d: band(top, base), fill: color(g), 'fill-opacity': .8, stroke: '#0b0d11', 'stroke-width': .5}, svg);
    s.forEach((v, i) => { if (v > 0) up[i] += v; });
    const bot = s.map((v, i) => [xs(i), mid + sc(dn[i] + Math.max(0, -v))]), base2 = dn.map((u, i) => [xs(i), mid + sc(u)]);
    el('path', {d: band(base2, bot), fill: color(g), 'fill-opacity': .55, stroke: '#0b0d11', 'stroke-width': .5}, svg);
    s.forEach((v, i) => { if (v < 0) dn[i] -= v; });
  }
  el('line', {x1: L, x2: R, y1: mid, y2: mid, stroke: 'rgba(220,225,235,.3)'}, svg);
  el('path', {d: smooth(d.net.map((v, i) => [xs(i), mid - sc(v)])), fill: 'none', stroke: '#ffffff', 'stroke-width': 1.6}, svg);
  el('text', {x: R + 6, y: 40}, svg).textContent = 'BUYING';
  el('text', {x: R + 6, y: 330}, svg).textContent = 'SELLING';
  for (let k = 0; k <= 5; k++) {
    const i = Math.round((n - 1) * k / 5);
    el('text', {x: xs(i) - (k === 5 ? 60 : 0), y: 372}, svg).textContent = d.interval === '1d' ? istDay(T[i]) : ist(T[i]);
  }
  $('m-legend').innerHTML = d.groups.map(g => `<span><i style="background:${color(g)}"></i>${esc(g)}</span>`).join('') +
    `<span><i style="background:#fff"></i>net market flow</span>`;
  const cursor = el('line', {y1: 10, y2: 350, stroke: 'rgba(220,225,235,.35)', visibility: 'hidden'}, svg);
  svg.onmousemove = e => {
    const r = svg.getBoundingClientRect(), x = (e.clientX - r.left) / r.width * W;
    const i = Math.max(0, Math.min(n - 1, Math.round((x - L) / (R - L) * (n - 1))));
    cursor.setAttribute('x1', xs(i)); cursor.setAttribute('x2', xs(i)); cursor.setAttribute('visibility', 'visible');
    const rows = d.groups.map(g => [g, d.series[g][i]]).filter(([, v]) => v).sort((a, b) => b[1] - a[1]).slice(0, 8);
    tip($('m-tip'), svg, `${esc(d.interval === '1d' ? istDay(T[i]) : ist(T[i]))}<br>net <b style="color:${d.net[i] >= 0 ? GREEN : RED}">${money(d.net[i])}</b><br>` +
      rows.map(([g, v]) => `<span style="color:${color(g)}">■</span> ${esc(g)} ${money(v)}`).join('<br>'), e);
  };
  svg.onmouseleave = () => { cursor.setAttribute('visibility', 'hidden'); $('m-tip').style.display = 'none'; };
}

async function loadMarket() {
  $('m-meta').textContent = 'computing…';
  try {
    const d = await api(`flow/market?interval=${$('m-interval').value}&bars=${$('bars').value}&by=${$('by').value}&top=60`);
    $('m-meta').textContent = `net buying above · net selling below · ${d.stocks} most liquid stocks · ${d.interval} · ₹ (net volume × price)`;
    drawMarket(d);
  } catch (e) { $('m-meta').textContent = e.message; $('m-river').replaceChildren(); }
}

// ------------------------------------------------------------------------------------------ big player radar
// Notification only (bigplayer.py): the paper fleet never reads it. New BIG alerts since the last look flash and are
// counted in the badge and the tab title.
const R = {tab: 'big', doc: null, seen: Number(localStorage.getItem('radarSeen') || 0), fresh: new Set(),
           peakSeen: Number(localStorage.getItem('peakSeen') || 0), peakFresh: new Set()};
const hm = t => new Date(t * 1000).toLocaleTimeString('en-IN', {timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', hour12: false});
const hms = t => new Date(t * 1000).toLocaleTimeString('en-IN', {timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false});
const bp = v => v == null ? '—' : `${v > 0 ? '+' : ''}${num(v, 1)} bp`;
const cr = v => '₹' + num(v / 1e7, 2) + ' Cr';
const after = a => a ? ['15', '30', '60'].map(m => `${m}m <span class="${a[m] == null ? '' : a[m] < 0 ? 'dn' : 'up'}">${a[m] == null ? '…' : bp(a[m])}</span>`).join(' · ') : '';
const REV = {confirmed: 'up', watching: 'warn', expired: 'muted', 'session ended': 'muted', 'data gap': 'muted'};

// Peak watch (peakwatch.py, notification only): after a spike, says when the top has most likely been made.
const share = (v, d = 1) => v == null ? '—' : `${num(v * 100, d)}%`;
function peakHistory(h, g) {
  if (g && g.n) return `spikes like this (${esc(g.group.replace('/', ' spike, ') + ' top')}): right on <b>${share(g.held_share, 0)}</b> of ${num(g.n, 0)} past calls` +
    ` (fell halfway back before a new high) · typical fall after a call ${num(g.median_drop_pct, 1)}% · all spikes: ${share(g.overall_held_share, 0)} of ${num(g.overall_calls, 0)}`;
  if (!h || !h.calls) return 'history: not measured yet';
  return `past year: right on <b>${share(h.held_share, 0)}</b> of ${num(h.calls, 0)} calls (fell halfway back before a new high)` +
    (h.median_drop_pct != null ? ` · typical further fall after a call ${num(h.median_drop_pct, 1)}%` : '') +
    (h.median_below_top_pct != null ? ` · calls come ~${num(h.median_below_top_pct, 1)}% below the top` : '');
}
function peakBlock(p, a) {
  if (!p) return '';
  if (p.state === 'error') return `<div class="pk">peak watch: unavailable (${esc(p.error || '')})</div>`;
  const c = p.call, rise = p.rise_pct != null ? `+${num(p.rise_pct, 1)}%` : '';
  const topTxt = `top <b>₹${num(p.top, 2)}</b> at ${hm(p.top_t)} (${rise} from ₹${num(p.base, 2)} at ${hm(p.base_t)})`;
  const give = Math.max(0, Math.min(1, p.giveback || 0));
  const bar = `<div class="pkbar" title="0% = at the top, 100% = back at the spike's start"><span style="width:${(give * 100).toFixed(0)}%"></span>` +
    `<i style="left:33%" title="peak call needs a third given back"></i><i style="left:50%" title="halfway back"></i></div>`;
  const now = `now ₹${num(p.price, 2)} · gave back <b>${share(p.giveback, 0)}</b> of the rise · ${p.minutes_since_top != null ? num(p.minutes_since_top, 0) + ' min since the top' : ''}` +
    (p.vol_fade != null ? ` · volume ${share(p.vol_fade, 0)} of the spike's busiest` : '') +
    (p.lean != null ? ` · book lean ${p.lean > 0 ? '+' : ''}${num(p.lean, 2)} ${p.lean < -0.15 ? '(sellers heavier)' : p.lean > 0.15 ? '(buyers heavier)' : ''}` : '');
  let cls = '', head;
  const callTxt = c ? `called ${hm(c.at)} at ₹${num(c.price, 2)} (${num(c.below_top_pct, 1)}% below the top, after a ${share(c.giveback, 0)} give-back)` : '';
  const k = p.confirmed, kh = k && k.history;
  const kTxt = k ? `confirmed ${hm(k.at)} at ₹${num(k.price, 2)} (${num(k.below_top_pct, 1)}% below the top, after a ${share(k.giveback, 0)} give-back)` : '';
  const kRate = kh && kh.n ? `right ${share(kh.held_share, 0)} of ${num(kh.n, 0)}${kh.group === 'all' ? '' : ' ' + esc(kh.group.replace('/', ' ') + ' spikes')} in the past year` : '';
  const ruleTip = 'PEAK CONFIRMED needs, on top of the early call: the close below the day\'s VWAP, a bounce after the pullback that failed (a lower high), before 12:30';
  const over = p.session_over ? ' · <span class="muted">session over</span>' : '';
  const held = [c, k].find(x => x && x.outcome === 'held');
  if (p.state === 'paused' && p.paused) {     // nothing new for an hour (peakwatch.QUIET_MINUTES): a new high or call reopens it
    const res = x => x.outcome === 'held' ? '✓ fell halfway' : x.outcome === 'new high' ? '✗ new high' : `not halfway yet (₹${num(x.halfway, 2)})`;
    const calls = [c && `${callTxt} · ${res(c)}`, k && `${kTxt} · ${res(k)}`].filter(Boolean).join('<br>');
    return `<div class="pk paused"><b>PEAK WATCH</b>${over} · <span class="st">◼ PAUSED</span> since ${hm(p.paused.at)}: ` +
      `no new high and no new call for ${num(p.paused.quiet_minutes, 0)} min · ${topTxt}<br>now ₹${num(p.price, 2)} · ` +
      `gave back <b>${share(p.giveback, 0)}</b> of the rise${calls ? '<br>' + calls : ''}<br><span class="muted">reopens on a new high ` +
      `above ₹${num(p.top, 2)} or a new peak call · notification only, not traded</span></div>`;
  }
  if (p.state === 'peak confirmed' && k) {
    cls = ' likely conf';
    head = `<span class="st dn">▼▼ PEAK CONFIRMED</span>${kRate ? ` <span class="tag peak" title="${ruleTip}">${kRate}</span>` : ''} · ${topTxt}<br>${kTxt} · halfway back ₹${num(k.halfway, 2)} · <b>a new high above ₹${num(p.top, 2)} cancels it</b>` +
      (c ? `<br><span class="muted">early call ${hm(c.at)} at ₹${num(c.price, 2)}${c.outcome === 'held' ? ' (already fell halfway)' : ''}</span>` : '');
  } else if (p.state === 'peak likely' && c && c.outcome == null) {
    cls = ' likely';
    const h = p.history, conf = h && h.confidence ? ` <span class="tag ${h.confidence === 'HIGH' ? 'peak' : h.confidence === 'MEDIUM' ? 'big' : ''}" title="how often early calls on spikes like this were right in the past year">confidence ${h.confidence} · ${share(h.held_share, 0)}</span>` : '';
    const ov = R.doc && R.doc.peak_watch && R.doc.peak_watch.history && R.doc.peak_watch.history.confirmed;
    head = `<span class="st dn">▼ PEAK LIKELY</span> <span class="muted">(early)</span>${conf} · ${topTxt}<br>${callTxt} · halfway back ₹${num(c.halfway, 2)} · <b>a new high above ₹${num(p.top, 2)} cancels it</b>` +
      (k ? '' : `<br><span class="muted" title="${ruleTip}">not confirmed yet: waits for the close below VWAP and a failed bounce, before 12:30${ov && ov.held_share ? ` (confirmed calls were right ${share(ov.held_share, 0)}, early calls ${share(R.doc.peak_watch.history.held_share, 0)})` : ''}</span>`);
  } else if (held && p.state !== 'rising') {
    cls = ' held';
    head = `<span class="st up">✓ PEAK HELD</span> · ${topTxt}<br>${held === k ? kTxt : callTxt} · fell halfway (₹${num(held.halfway, 2)}) at ${hm(held.held_at)}` +
      (k && held !== k ? `<br><span class="muted">${kTxt} · ${k.outcome === 'held' ? '✓ fell halfway' : 'open'}</span>` : '');
  } else if (p.state === 'rising') {
    const wrong = [c, k].filter(x => x && x.outcome === 'new high');
    cls = wrong.length ? ' wrong' : '';
    head = `<span class="st warn">▲ STILL RISING</span> · ${topTxt} · no peak call open` +
      wrong.map(x => `<br><span class="warn">✗ the ${hm(x.at)} ${x === k ? 'confirmed' : 'early'} call was wrong: new high at ${hm(x.cancelled_at)}</span>`).join('');
  } else {
    head = `<span class="st">${esc(p.state.toUpperCase())}</span> · ${topTxt}` + (c ? `<br>${callTxt} · ${c.outcome === 'held' ? '✓ fell halfway' : c.outcome === 'new high' ? '✗ new high' : 'open'}` : '') +
      (k ? `<br>${kTxt} · ${k.outcome === 'held' ? '✓ fell halfway' : k.outcome === 'new high' ? '✗ new high' : 'open'}` : '');
  }
  const dp = p.dip, dh = dp && dp.history;
  const dip = dp ? `<br><b>DIP ZONE</b> (buy-back after the top): ₹${num(dp.to, 2)} – ₹${num(dp.from, 2)} · line to hold ₹${num(dp.stop_ref, 2)} (spike start) · ` +
    (dp.failed ? '<span class="dn">fell through the spike start: the rise has failed</span>' : dp.in_zone ? '<span class="up">price is IN the dip zone now</span>' :
      dp.below_zone ? '<span class="warn">below the zone, above the spike start</span>' : 'not in the zone') +
    (dh && dh.n ? `<br><span class="muted">past year, buying in this zone with a stop below the spike start and selling at 15:00: ` +
      `${num(dh.avg_bp / 100, 2)}% average after costs, ${share(dh.win_share, 0)} winners, ${num(dh.n, 0)} cases</span>` : '') : '';
  const today = p.calls_today || p.confirmed_today ? ` · today on ${esc(a.symbol)}: ${num(p.calls_today, 0)} early call${p.calls_today === 1 ? '' : 's'} (${num(p.wrong_calls_today, 0)} wrong), ${num(p.confirmed_today || 0, 0)} confirmed` : '';
  const hist = peakHistory(R.doc && R.doc.peak_watch && R.doc.peak_watch.history, p.history);
  return `<div class="pk${cls}"><b>PEAK WATCH</b>${over} · ${head}${bar}${now}${dip}<br><span class="muted">${hist}${today} · notification only, not traded</span></div>`;
}

// Further rise after a BIG UP (notification only; Big Buy research, 16 Dec 2026). For 701 earlier first-of-the-day BIG
// UP alerts: the highest price in the 60 minutes after the alert close, divided by the alert candle's own open-to-high
// rise. RISE.grid holds percentiles 0-100 of that ratio; this candle's rise times a percentile gives its range. Tested
// month by month on later alerts (May-Dec 2026), it beat the plain average of all earlier alerts. A frozen table.
const RISE = {grid: [0, 0, 0.0067, 0.011, 0.0146, 0.0201, 0.0259, 0.0296, 0.0347, 0.04, 0.0468, 0.0586, 0.0652, 0.0705, 0.0795,
  0.0878, 0.0976, 0.1008, 0.1106, 0.1193, 0.1304, 0.1382, 0.1476, 0.1555, 0.1634, 0.1672, 0.1804, 0.1863, 0.1906, 0.1989, 0.2039,
  0.2165, 0.2246, 0.2355, 0.2406, 0.2584, 0.2713, 0.2767, 0.2822, 0.2892, 0.2974, 0.3122, 0.3192, 0.3276, 0.3333, 0.3425, 0.3593,
  0.3724, 0.379, 0.3865, 0.3962, 0.411, 0.4147, 0.4262, 0.4356, 0.4411, 0.4534, 0.4602, 0.4672, 0.4745, 0.4823, 0.4913, 0.5094,
  0.5231, 0.5332, 0.5439, 0.5564, 0.5683, 0.5849, 0.6031, 0.613, 0.6202, 0.6389, 0.6557, 0.6656, 0.6857, 0.6977, 0.7109, 0.7407,
  0.7731, 0.7965, 0.8164, 0.8306, 0.8833, 0.9244, 0.9565, 0.9932, 1.0142, 1.055, 1.1364, 1.1717, 1.2508, 1.2918, 1.3432, 1.4864,
  1.5814, 1.6948, 1.7851, 2.1455, 2.9263, 7.5874],
  alerts: 701, from: '19 Dec 2025', to: '15 Dec 2026', tested: 506, pin: 0.336, pinBase: 0.354, cov80: 0.81, cov50: 0.50,
  repeats: 103, repActual: 1.36, repForecast: 0.96, end60: -0.03};
function riseOver(x) {                         // share of past alerts whose ratio was at least x
  const g = RISE.grid;
  if (x <= g[0]) return 1;
  if (x >= g[100]) return 0;
  let i = 0;
  while (g[i + 1] < x) i++;
  return 1 - (i + (x - g[i]) / ((g[i + 1] - g[i]) || 1)) / 100;
}
function riseBlock(a) {
  if (a.direction !== 'UP' || a.strength !== 'big') return '';
  const lift = 100 * (a.high - a.open) / a.open;                     // the candle's own rise from open to high, %
  if (!(lift > 0) || !(a.close > 0)) return '';
  if (Math.floor(((a.bar_start + 19800) % 86400) / 60) > 855)        // candle started after 14:15 IST: under an hour left
    return '<div class="pk"><b>FURTHER RISE</b> · <span class="muted">under an hour of trading was left after this candle, so there is no 60-minute estimate</span></div>';
  const q = p => lift * RISE.grid[p], pc = v => `+${num(v, 1)}%`, at = v => `₹${num(a.close * (1 + v / 100), 2)}`;
  const repeat = R.doc && R.doc.alerts.some(b => b.symbol === a.symbol && b.direction === 'UP' && b.strength === 'big' && b.bar_start < a.bar_start);
  const how = `How: ${RISE.alerts} earlier BIG UP alerts (first of the day per stock, ${RISE.from} – ${RISE.to}). For each, the highest price ` +
    `in the 60 minutes after the alert close was divided by that candle's rise from open to high; this candle's rise (${num(lift, 2)}%) ` +
    `times those ratios gives the range. Tested month by month on later alerts (May–Dec 2026, ${RISE.tested} alerts): closer than the ` +
    `plain average of all earlier alerts (pinball loss ${RISE.pin} vs ${RISE.pinBase}); the 80% range held ${share(RISE.cov80, 0)} of ` +
    `outcomes and the middle half ${share(RISE.cov50, 0)}. Repeat BIG UP alerts went further than estimated (median +${num(RISE.repActual, 2)}% ` +
    `vs +${num(RISE.repForecast, 2)}%, ${RISE.repeats} cases). Touching a price is not holding it: the median close 60 minutes after the ` +
    `alert was about flat (${num(RISE.end60, 2)}%).`;
  return `<div class="pk" title="${esc(how)}"><b>FURTHER RISE</b> by ${hm(a.bar_start + 900 + 3600)} from ₹${num(a.close, 2)}: ` +
    `median <b>${pc(q(50))}</b> (${at(q(50))}) · middle half <b>${pc(q(25))} to ${pc(q(75))}</b> · 1 in 10 went above ${pc(q(90))} (${at(q(90))})<br>` +
    `chance to reach +1%: <b>${share(riseOver(1 / lift), 0)}</b> · +2%: <b>${share(riseOver(2 / lift), 0)}</b>` +
    (repeat ? ' · <span class="warn">repeat BIG UP today: past repeats often went further</span>' : '') +
    `<br><span class="muted">estimate from ${RISE.alerts} past BIG UP alerts, scaled by this candle's ${num(lift, 2)}% open-to-high rise · ` +
    `touching is not holding: the median close 60 min later was flat · not traded</span></div>`;
}

function alertCard(a) {
  const up = a.direction === 'UP', fresh = R.fresh.has(a.event_id);
  const verdict = a.flow_confirmed ? '· confirms' : '· does not confirm';
  const book = a.book.ofi != null ? `book flow ${a.book.ofi > 0 ? '+' : ''}${num(a.book.ofi, 2)} (Angel One) ${verdict}` :
    a.book.lean != null ? `book lean ${a.book.lean > 0 ? '+' : ''}${num(a.book.lean, 2)} (Upstox 5-level depth, ${num(a.book.samples, 0)} snapshots) ${verdict}` :
    `book: ${esc(a.book.why || 'no data')}`;
  const r = a.reversal;
  const rev = r ? `<div class="rev">reversal watch: <span class="${REV[r.state] || 'dn'}">${esc(r.state)}</span>` +
    (r.state === 'confirmed' ? ` at ${hm(r.at)} · ${esc(r.confirmation)} · gave back ${Z.share(r.retraced, 0)}<br>after it: ${after(r.after)}` : '') + ' · experimental, not traded</div>' : '';
  const pk = a.peak, pkAt = pk && (pk.state === 'peak confirmed' ? pk.confirmed.at : pk.call && pk.call.at);
  const pf = pkAt && R.peakFresh.has(a.symbol + ':' + pkAt);
  const ptag = !pk || pk.session_over ? '' : pk.state === 'peak confirmed' ? ' <span class="tag peak">PEAK ✓</span>' :
    pk.state === 'peak likely' && pk.call && pk.call.outcome == null ? ' <span class="tag peak">PEAK?</span>' : '';
  return `<div class="al${a.strength === 'big' ? ' big' : ''}${fresh ? ' fresh' : ''}${pf ? ' peakfresh' : ''}">` +
    `<div class="top"><span><button class="sym" data-sym="${esc(a.symbol)}">${esc(a.symbol)}</button> <span class="${up ? 'up' : 'dn'}">${up ? '▲' : '▼'}</span> ` +
    `${a.strength === 'big' ? '<span class="tag big">BIG</span>' : '<span class="tag">watch</span>'}${fresh ? ' <span class="tag big">NEW</span>' : ''}${ptag}</span>` +
    `<span class="muted" title="first seen by the radar at ${hms(a.first_seen)} IST">${hm(a.bar_start)}–${hm(a.bar_start + 900)} IST · seen ${hms(a.first_seen)}</span></div>` +
    `<div class="lab ${up ? 'up' : 'dn'}">${esc(a.label)}</div>` +
    `<div class="fig">${bp(a.residual_bps)} vs market · z ${num(a.z, 1)} · volume ${num(a.rvol, 1)}× usual · ${num(a.open, 2)} → ${num(a.close, 2)}<br>${book}</div>` +
    `${riseBlock(a)}<div class="aft">since then (vs market): ${after(a.after)}</div>${peakBlock(a.peak, a)}${rev}</div>`;
}

function dealsView(d) {
  if (!d.day) return `<p class="muted">No NSE bulk/block deals stored yet${d.error ? ' · ' + esc(d.error) : ''}. NSE publishes them each trading evening (by 21:00 IST); the server collects them every 30 minutes from 15:45.</p>`;
  const rows = d.rows.slice(0, 80).map(r => `<tr><td><button class="sym" data-sym="${esc(r.symbol)}" style="font:700 11px Consolas,monospace;background:none;border:0;color:var(--txt);cursor:pointer;padding:0">${esc(r.symbol)}</button>` +
    `${r.earlier_alert ? `<br><span class="tag big" title="our radar alerted on this stock earlier that day">alert ${hm(r.earlier_alert.bar_start)} ${r.earlier_alert.direction === 'UP' ? '▲' : '▼'}</span>` : ''}</td>` +
    `<td>${esc(r.client)}${r.both_sides ? ' <span class="tag" title="this client bought AND sold this stock today: likely trading, not a lasting stake">both sides</span>' : ''}${r.revised ? ' <span class="tag">revised</span>' : ''}</td>` +
    `<td class="${r.side === 'BUY' ? 'up' : 'dn'}">${r.side}<br><span class="muted">${r.kind}</span></td>` +
    `<td class="num">${num(r.qty, 0)}<br>@ ${num(r.price, 2)}</td><td class="num">${cr(r.value)}</td></tr>`).join('');
  return `<div class="muted" style="font-size:11px;margin-bottom:4px">NSE-reported deals · ${esc(d.day)} · ${d.rows.length} rows, biggest first${d.error ? ' · <span class="warn">' + esc(d.error) + '</span>' : ''}</div>` +
    `<table class="deals"><tr><th>Stock</th><th>Client (as NSE publishes it)</th><th>Side</th><th class="num">Qty</th><th class="num">Value</th></tr>${rows}</table>`;
}

function historyView(h, title) {
  const row = (k, x) => x && x.n ? `${k}m: median <b class="${x.median_bps < 0 ? 'dn' : 'up'}">${bp(x.median_bps)}</b>, fell ${Z.share(x.fell_share, 0)} of ${num(x.n, 0)}` : `${k}m: —`;
  const block = (name, s) => `<div style="margin:6px 0"><b>${name}</b><br>${['15', '30', '60'].map(m => row(m, s[m])).join('<br>')}</div>`;
  return `<div class="hist"><div><b>${title}</b> · ${num(h.sessions, 0)} sessions (${esc(h.from || '—')} → ${esc(h.to || '—')}) · ${num(h.up_shocks, 0)} rises, ${num(h.down_shocks, 0)} drops</div>` +
    block('After a rise (market-adjusted)', h.after_up_shock) + block('After a confirmed reversal (would-be short entry)', h.after_confirmed_reversal) +
    block('After a drop', h.after_down_shock) + `<div>${esc(h.note)}</div></div>`;
}

function paintRadar() {
  const d = R.doc; if (!d) return;
  const body = $('r-body');
  body.classList.toggle('cards', R.tab === 'big' || R.tab === 'all');     // alert cards side by side, full width
  if (R.tab === 'deals') body.innerHTML = dealsView(d.deals);
  else if (R.tab === 'history') body.innerHTML = historyView(d.history.big, 'BIG moves') + '<hr style="border-color:var(--line)">' + historyView(d.history.all, 'All alerts');
  else {
    const list = d.alerts.filter(a => R.tab === 'all' || a.strength === 'big');
    body.innerHTML = list.length ? list.map(alertCard).join('') :
      `<p class="muted">No ${R.tab === 'big' ? 'big ' : ''}alerts in the ${esc(d.day)} session so far${R.tab === 'big' && d.alerts.length ? ` (${d.alerts.length} smaller ones under All alerts)` : ''}.</p>`;
  }
  body.querySelectorAll('[data-sym]').forEach(b => b.onclick = () => {
    $('symbol').value = b.dataset.sym; $('interval').value = '15m'; loadStock();
    $('flow-panel').scrollIntoView({behavior: 'smooth', block: 'start'});      // the river sits at the bottom
  });
}

// The radar's own Upstox snapshots (radarfeed.py): fresh means a snapshot in the last 90 seconds.
function liveText(l) {
  const open = Z.status && Z.status.session && Z.status.session.status === 'Open';
  if (open && l.error) return `live feed: ${l.error}`;
  if (open && l.last_sample && Date.now() / 1000 - l.last_sample < 90) return `live: Upstox snapshot ${hms(l.last_sample)} (${num(l.last_count, 0)} stocks)`;
  if (open) return 'live feed not running: alerts wait for the evening candle refresh';
  const b = l.today_bars || {};
  return b.bars ? `today: ${num(b.stocks, 0)} stocks' bars from live snapshots until the evening refresh` : 'bars from the candle archive';
}

async function loadRadar() {
  try {
    const d = await api('flow/bigplayer');
    const big = d.alerts.filter(a => a.strength === 'big');
    R.fresh = new Set(big.filter(a => a.first_seen > R.seen).map(a => a.event_id));
    R.doc = d;
    const likely = (d.peak_watch && d.peak_watch.likely) || [];
    R.peakFresh = new Set(likely.filter(x => x.at > R.peakSeen).map(x => x.symbol + ':' + x.at));
    const n = R.fresh.size, np = R.peakFresh.size;
    $('r-new').textContent = n ? `${n} new` : ''; $('r-new').style.display = n ? 'inline-block' : 'none';
    $('r-peak').textContent = np ? `${np} peak call${np > 1 ? 's' : ''}` : ''; $('r-peak').style.display = np ? 'inline-block' : 'none';
    document.title = (n || np ? `(${[n ? n + ' new' : '', np ? np + ' peak' : ''].filter(Boolean).join(', ')}) ` : '') + 'Flow · Avyakta';
    $('r-meta').textContent = `${d.day} · last bar ${d.last_bar ? hm(d.last_bar) : '—'} · ${big.length} big / ${d.alerts.length} alerts · ${d.stocks} stocks · ${liveText(d.live || {})}`;
    paintRadar();
  } catch (e) { $('r-meta').textContent = e.message; }
}
document.querySelectorAll('[data-rt]').forEach(b => b.addEventListener('click', () => {
  document.querySelectorAll('[data-rt]').forEach(x => x.classList.toggle('on', x === b));
  R.tab = b.dataset.rt; paintRadar();
}));
// Looking at the radar marks its alerts as seen (badge and title cleared on the next refresh).
$('r-body').addEventListener('mouseenter', () => {
  if (!R.doc) return;
  R.seen = Math.max(R.seen, ...R.doc.alerts.map(a => a.first_seen), 0); localStorage.setItem('radarSeen', String(R.seen));
  const lk = (R.doc.peak_watch && R.doc.peak_watch.likely) || [];
  R.peakSeen = Math.max(R.peakSeen, ...lk.map(x => x.at), 0); localStorage.setItem('peakSeen', String(R.peakSeen));
  $('r-new').style.display = 'none'; $('r-peak').style.display = 'none'; document.title = 'Flow · Avyakta';
});

['interval', 'limit'].forEach(id => $(id).addEventListener('change', loadStock));
$('symbol').addEventListener('change', loadStock);
['by', 'm-interval', 'bars'].forEach(id => $(id).addEventListener('change', loadMarket));
api('markets').then(m => { $('symbols').innerHTML = m.rows.filter(r => r.universe_rank).sort((a, b) => a.universe_rank - b.universe_rank)
  .map(r => `<option value="${esc(r.symbol)}">${esc(r.name)}</option>`).join(''); }).catch(() => {});
loadStock(); loadMarket(); loadRadar();
// Refresh during the NSE session (every 30 s; paused while the tab is hidden). The radar also refreshes while the tab is
// hidden, so the tab title can show new big alerts.
setInterval(() => { if (!document.hidden && Z.status && Z.status.session && Z.status.session.status === 'Open') { loadStock(); loadMarket(); } }, 30000);
setInterval(() => { if (Z.status && Z.status.session && Z.status.session.status === 'Open') loadRadar(); }, 30000);
})();
