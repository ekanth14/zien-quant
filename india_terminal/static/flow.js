/* ZILLERS India · Order Flow River: buyer vs seller volume streams for one stock, net flow by sector/stock, and the radar for unusual bars. */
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

// ------------------------------------------------------------------------------------------ peak watch and large deals
const PEAK = {rising: ['Still rising', 'up'], called: ['Top likely', 'dn'], confirmed: ['Top confirmed', 'dn'], held: ['Fell half-way back', 'dn'],
              'back at the start': ['Back at the start', 'muted'], 'session over': ['Session over', 'muted']};
function drawPeaks(peaks, clock) {
  const call = (c, name) => !c ? '' : `${name} ${clock(c.t)} at ${num(c.price, 2)}${c.outcome === 'held' ? ', right' : c.outcome ? ', wrong: new high' : ''}`;
  $('p-table').innerHTML = Z.table(['Stock', 'State', '#Rise', 'Top', '#Now', '#Given back', 'Calls', 'Buy-back zone', '#Such calls right before'], peaks.map(p => {
    const [word, cls] = PEAK[p.state] || [p.state, ''], used = p.strict ? p.past.strict : p.past.early, zone = p.dip && p.dip.to < p.price;
    return `<tr><td>${Z.stockLink(p.symbol)}</td><td class="${p.paused ? 'muted' : cls}">${word}${p.paused ? `, quiet since ${clock(p.paused - 3600)}` : ''}</td>` +
      `<td class="num up">+${Z.pct(p.top / p.base - 1)}</td><td>${num(p.top, 2)} at ${clock(p.top_t)}</td><td class="num">${num(p.price, 2)}</td><td class="num">${Math.round(p.back * 100)} %</td>` +
      `<td>${[call(p.early, 'Early'), call(p.strict, 'Strict')].filter(Boolean).join('<br>') || 'none yet'}</td>` +
      `<td>${!p.dip ? '—' : `${num(p.dip.to, 2)} to ${num(p.dip.from, 2)}${zone && p.price <= p.dip.from ? ' <b>(inside)</b>' : ''}`}</td>` +
      `<td class="num">${Math.round(used.held * 100)} % of ${num(used.calls)}</td></tr>`; }),
    'No share with a buying alert has risen 3 % within an hour today. Prices are collected while the paper bots run.', true);
}

async function loadDeals() {
  try {
    const d = await api('flow/deals');
    $('d-meta').textContent = d.day ? `${istDay(Date.parse(d.day + 'T12:00:00+05:30') / 1000)} · ${d.rows.length} deals${d.problem ? ' · NSE could not be reached at the last try' : ''}`
      : d.problem ? 'NSE could not be reached; ZILLERS tries again later' : 'not read yet';
    $('d-table').innerHTML = Z.table(['Stock', 'Client', 'Did', '#Shares', '#Price', '#Value', 'Kind'], d.rows.map(r =>
      `<tr><td>${Z.stockLink(r.symbol)}</td><td>${esc(r.client)}</td><td class="${r.side === 'bought' ? 'up' : 'dn'}">${r.side}${r.both ? ' <span class="muted">(both sides)</span>' : ''}</td>` +
      `<td class="num">${num(r.shares)}</td><td class="num">${num(r.price, 2)}</td><td class="num">₹${num(r.value / 1e7, 2)} Cr</td><td>${r.kind}</td></tr>`),
      'NSE publishes these in the evening.', true);
  } catch (e) { $('d-meta').textContent = e.message; }
}

// ------------------------------------------------------------------------------------------ radar
async function loadRadar() {
  try {
    const d = await api('flow/radar'), of100 = v => v == null ? '—' : Z.pct(v / 1e4);
    const word = a => `<span class="${a.side === 'buying' ? 'up' : 'dn'}">${{big: 'Big ' + a.side, all: 'All ' + a.side}[a.tier] || a.side[0].toUpperCase() + a.side.slice(1)}</span>`;
    const clock = t => new Date(t * 1000).toLocaleTimeString('en-IN', {timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', hour12: false});
    $('r-meta').textContent = d.day ? `${istDay(Date.parse(d.day + 'T12:00:00+05:30') / 1000)} · ${d.stocks} shares watched · ${d.alerts.length} alert${d.alerts.length === 1 ? '' : 's'}` : 'waiting for 15-minute prices';
    const signed = v => (v >= 0 ? '+' : '') + Z.pct(v), whole = v => Math.round(v * 100) + ' %';
    const further = a => { const f = a.further; return !f ? '<td class="num">—</td>' : `<td class="num" title="${esc(`From ${f.count} earlier big buying alerts, scaled by this bar's own rise. ` +
      `The highest price in the next hour: ${signed(f.middle)} in the middle case, above ${signed(f.top)} in one of ten. ${whole(f.one)} reached +1 %, ${whole(f.two)} reached +2 %.` +
      (f.again ? ' This share already had a big buying alert today.' : ''))}">${signed(f.low)} to ${signed(f.high)}</td>`; };
    const open = Z.status && Z.status.session && Z.status.session.status === 'Open', up = a => a.side === 'buying';
    const turn = ({turn: t, ...a}) => t.state === 'turned' ? `<span class="${up(a) ? 'dn' : 'up'}">${up(a) ? 'Turned down' : 'Recovered'} at ${clock(t.t)}</span>, ${Math.round(t.back * 100)} % of the move undone`
      : t.state === 'went on' ? `New ${up(a) ? 'high' : 'low'} at ${clock(t.t)}` : t.state === 'no turn' ? 'No turn within the hour' : open ? 'Watching' : '—';
    const book = b => !b ? '—' : `<span title="${esc(`${b.samples} order books during the bar. The side of the move had ${signed(b.lean)} more money waiting, and its best price level grew by ` +
      `${num(b.flow, 2)} usual sizes a minute more than the other.`)}">${{with: 'Behind the move', against: 'Against the move', unclear: 'Unclear'}[b.says]}</span>`;
    $('r-alerts').innerHTML = Z.table(['Bar from', 'Stock', 'What', '#Price', '#Vs market', '#Volume', 'Since then', 'Order books', '#Next hour’s high'], d.alerts.map(a =>
      `<tr><td>${clock(a.t)}</td><td>${Z.stockLink(a.symbol)}</td><td>${word(a)}</td><td class="num">${num(a.price, 2)}</td>` +
      `<td class="num ${Z.cls(a.move)}">${of100(a.move)}</td><td class="num">${num(a.volume, 1)}× usual</td><td>${turn(a)}</td><td>${book(a.book)}</td>${further(a)}</tr>`),
      d.day ? 'Nothing unusual in the latest session.' : 'The radar needs 15 sessions of 15-minute prices for at least 30 shares.', true);
    const median = (h, m) => { const x = h.after.find(a => a.minutes === m); return `<td class="num">${of100(x && x.median)}</td>`; };
    const rose = d.history.flatMap(h => h.after.map(a => a.rose)).filter(v => v != null), share = v => Math.round(v * 100);
    const line = (h, name, n) => `<tr><td>${name}</td><td class="num">${num(n)}</td>${[15, 30, 60].map(m => median(h, m)).join('')}</tr>`;
    $('r-history').innerHTML = !d.history.length ? '' : Z.table(['After earlier alerts', '#Alerts', '#15 min', '#30 min', '#60 min'], [
      ...d.history.map(h => line(h, word(h), h.alerts)),
      ...d.turns.filter(h => h.turned).map(h => line(h, `${word(h)}, once it ${h.side === 'buying' ? 'turned down' : 'recovered'}`, h.turned)),
      ...d.books.filter(h => h.alerts).map(h => line(h, `${word({...h, tier: 'all'})}, order books ${h.says === 'with' ? 'behind it' : 'against it'}`, h.alerts))]) +
      `<p class="note">The middle move against the market over the last ${d.sessions} sessions, before costs.` + (!rose.length ? '' : ` The share did better than the market after ` +
      `${share(Math.min(...rose))} to ${share(Math.max(...rose))} % of these alerts. Near 50 % means that an alert doesn't say where the price goes next: it is a reason to look, not to buy.`) + '</p>';
    drawPeaks(d.peaks, clock);
    const w = d.rules.watch, b = d.rules.big;
    $('r-rules').textContent = `Every 15-minute bar is compared with the middle move of all watched shares and with the same share's earlier sessions. An alert needs a move of at least ${w.move / 100} % ` +
      `against the market, ${w.unusual} times the usual size, on ${w.volume} times the usual volume. "Big" needs ${b.move / 100} %, ${b.unusual} times and ${b.volume} times. NSE doesn't publish who trades, so this shows that something happened, not who did it. ` +
      `"Since then" follows each alert for an hour: it has turned once a bar closes with ${Math.round(d.rules.turn.back * 100)} % of the move undone, before any new high or low. Selling such a turned rise short lost 0.14 % a trade after charges ` +
      'in a year of past prices (1,929 trades), and after big rises the result was no better than chance. The order books come with the prices while the paper bots run on Kite, about twice a minute; nobody has tested yet whether they help, so the table above will show it. ' +
      'The high of the next hour comes from what followed earlier alerts. On past prices it was a little too low: it expected 40 % of the shares to gain another 1 %, and 51 % did.';
  } catch (e) { $('r-meta').textContent = e.message; }
}

['interval', 'limit'].forEach(id => $(id).addEventListener('change', loadStock));
$('symbol').addEventListener('change', loadStock);
['by', 'm-interval', 'bars'].forEach(id => $(id).addEventListener('change', loadMarket));
api('markets').then(m => { $('symbols').innerHTML = m.rows.filter(r => r.universe_rank).sort((a, b) => a.universe_rank - b.universe_rank)
  .map(r => `<option value="${esc(r.symbol)}">${esc(r.name)}</option>`).join(''); }).catch(() => {});
loadStock(); loadMarket(); loadRadar(); loadDeals();
// Refresh during the NSE session (every 30 s; paused while the tab is hidden).
setInterval(() => { if (!document.hidden && Z.status && Z.status.session && Z.status.session.status === 'Open') { loadStock(); loadMarket(); loadRadar(); } }, 30000);
})();
