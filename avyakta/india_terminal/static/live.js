/* Avyakta Live view: tiles for held positions, pinned stocks and scanner picks, refreshed every 5 s. */
(() => {
'use strict';
const {$, num, pct, money, when, esc, cls, api} = Z;
Z.header('LIVE');
let data = null;
window.__live = () => data;   // read by the admin controls (live-admin.js)

function spark(values, up) {
  if (!values || values.length < 2) return '<svg viewBox="0 0 100 30"></svg>';
  const lo = Math.min(...values), hi = Math.max(...values), span = hi - lo || 1;
  const pts = values.map((v, i) => `${(i / (values.length - 1) * 100).toFixed(2)},${(28 - (v - lo) / span * 26).toFixed(2)}`).join(' ');
  return `<svg viewBox="0 0 100 30" preserveAspectRatio="none" aria-hidden="true"><polyline fill="none" stroke="${up ? '#2ee6a6' : '#ff5d7d'}" stroke-width="1.6" vector-effect="non-scaling-stroke" points="${pts}"/></svg>`;
}

function render() {
  const d = data; if (!d) return;
  const held = d.tiles.filter(t => t.position);
  const upnl = held.reduce((a, t) => a + (t.position.unrealised || 0), 0);
  const p = d.provider || {}, sees = d.signed_in || Z.canView();
  $('totals').innerHTML =
    `<div><span>OPEN POSITIONS</span><b>${sees ? held.length : '—'}</b></div>` +
    `<div><span>UNREALISED P&amp;L</span><b class="${sees ? cls(upnl) : ''}">${sees ? money(upnl) : 'sign in'}</b></div>` +
    `<div><span>NSE SESSION</span><b>${esc(d.session.status)}</b></div>` +
    `<div><span>DATA</span><b class="${p.realtime ? 'up' : 'warn'}">${p.active ? (p.realtime ? 'LIVE · ' : 'DELAYED · ') + esc(p.active) : 'run system checks'}</b></div>`;
  $('count').textContent = `${d.tiles.length} stocks · % is today's change; the line is the last 1½ trading days (15-minute closes)`;
  $('updated').textContent = 'updated ' + new Date().toLocaleTimeString('en-GB', {timeZone: 'Asia/Kolkata'}) + ' IST';
  $('tiles').innerHTML = d.tiles.map(t => {
    const pos = t.position;
    const up = t.spark && t.spark.length > 1 ? t.spark.at(-1) >= t.spark[0] : (t.change || 0) >= 0;
    return `<a class="ltile ${pos ? 'held' : ''}" href="/?symbol=${encodeURIComponent(t.symbol)}&interval=15m">` +
      `<div class="top"><span class="sym">${esc(t.symbol)}</span><span class="why">${esc(t.why)}</span></div>` +
      `<div class="top"><span class="px">${money(t.price)}</span><b class="${cls(t.change)}">${pct(t.change)}</b></div>` +
      spark(t.spark, up) +
      (pos ? `<div class="meta"><span><b class="${pos.direction === 'SHORT' ? 'dn' : 'up'}">${esc(pos.direction || 'LONG')}</b> ${esc(pos.qty)} sh @ ${money(pos.entry)}${(pos.leverage || 1) > 1 ? ` · ${esc(+(+pos.leverage).toFixed(2))}x` : ''}</span><b class="${cls(pos.unrealised)}">${money(pos.unrealised)}</b></div>` +
             `<div class="meta"><span>stop ${money(pos.stop)}</span><span>${pos.tier === 'LONGTERM' ? 'the rules sell' : 'target ' + money(pos.target)}</span></div>` : '') +
      `<div class="meta"><span>${esc(t.source)}</span><span>${t.stamp ? esc(when(t.stamp)) : ''}</span></div></a>`;
  }).join('') || '<p class="muted">No stocks yet: build the universe on the System page.</p>';
  document.dispatchEvent(new CustomEvent('live:data'));
}

async function load() {
  try {
    data = await api('live');
    if (!Z.status) await Z.refresh();                     // the page has only just opened: who is looking is still on its way
    render();
  }
  catch (e) { $('tiles').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
}
Z.on(() => load());
load();
setInterval(() => { if (!document.hidden) load(); }, 5000);
})();
