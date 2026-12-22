/* Avyakta Scanner: autopilot state, shortlist and every stock with its score or exclusion reasons. */
(() => {
'use strict';
const {$, num, pct, when, esc, cls, stockLink, kv, table, api} = Z;
Z.header('SCANNER');
let s = null;

function paint() {
  if (!s) return;
  const rot = s.rotation || {}, h = s.history || {};
  const waiting = s.running && rot.waiting && Date.now() / 1000 - (rot.checked || 0) < 600;
  const day = h.as_of ? new Date(`${h.as_of}T12:00:00+05:30`).toLocaleDateString('en-IN', {day: 'numeric', month: 'short', timeZone: 'Asia/Kolkata'}) : '';
  // The sweeps run at 09:20, 09:50 ... 14:20 while one more position could be opened.
  const hm = new Date().toLocaleTimeString('en-GB', {timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit'});
  const open = Z.status && Z.status.session.status === 'Open';
  const next = !s.running ? 'when the fleet runs: START ALL on the System page'
    : rot.next && rot.next > Date.now() / 1000 ? when(rot.next) + ' (every 30 min, while money and a position slot are free)'
    : open && hm < '09:20' ? 'today at 09:20'
    : open && hm < '14:30' ? 'as soon as money and a position slot are free'
    : 'at 09:20 on the next trading day (sweeps run every 30 min until 14:20)';
  $('auto').innerHTML = kv('Fleet', s.running ? `${s.mode} running` : 'stopped') + kv('Last rotation', when(rot.stamp)) +
    kv('Next rotation', waiting ? 'as soon as enough candle history is up to date (checked every 2 min)'
      : next) +
    (s.history ? kv('Candle history', h.as_of ? `${num(h.current)} of the ${num(h.top)} most-traded stocks up to ${day} (needs ${num(h.needed)})` : 'unknown',
       h.ok ? '' : 'dn') : '') +
    (waiting ? kv('New buys', 'PAUSED: the daily candles are behind; System → BACKFILL CANDLES', 'dn') : '') +
    kv('Market regime', s.risk_off === null || s.risk_off === undefined ? 'unavailable (run system checks)' : s.risk_off ? 'RISK-OFF · TREND tier only' : 'normal',
       s.risk_off ? 'dn' : '');
  $('pick-meta').textContent = `${s.picks.length} eligible`;
  $('picks').innerHTML = s.picks.length ? table(['Symbol', 'Tier', '#Score', '#Momentum', '#Week'], s.picks.map(r =>
    `<tr><td>${stockLink(r.symbol)}</td><td>${esc(r.tier)}</td><td class="num">${num(r.score, 2)}</td>` +
    `<td class="num ${cls(r.momentum)}">${pct(r.momentum, 1)}</td><td class="num ${cls(r.week)}">${pct(r.week, 1)}</td></tr>`))
    : '<p class="muted">No stock passes every control right now. The table below shows why each one is excluded.</p>';
  const term = $('search').value.trim().toUpperCase(), f = $('filter').value;
  const rows = s.rows.filter(r => r.symbol.includes(term) && (f === 'all' || (f === 'ok') === !r.reasons.length));
  $('row-meta').textContent = `${num(rows.length)} of ${num(s.rows.length)} rows`;
  $('rows').innerHTML = table(['Symbol', 'Tier', '#Score', '#Momentum', '#Week', '#ATR %', '#Delivery %', 'Eligibility'],
    rows.slice(0, 600).map(r => `<tr><td>${stockLink(r.symbol)}</td><td>${esc(r.tier || '—')}</td><td class="num">${num(r.score, 2)}</td>` +
      `<td class="num ${cls(r.momentum)}">${pct(r.momentum, 1)}</td><td class="num ${cls(r.week)}">${pct(r.week, 1)}</td>` +
      `<td class="num">${pct(r.atr_pct, 2)}</td><td class="num">${r.delivery_pct == null ? '—' : num(r.delivery_pct, 1)}</td>` +
      `<td class="${r.reasons.length ? 'muted' : 'up'}" style="white-space:normal;min-width:200px">${esc(r.reasons.join(' · ') || (r.book_pending ? 'Eligible · order book read when chosen' : 'Eligible'))}</td></tr>`),
    'No rows.', true);
}
async function load() {
  try { s = await api('scanner'); paint(); }
  catch (e) { $('rows').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
}
let pot = null;
function paintPotential() {
  if (!pot || pot.status === 'computing') { $('potential').innerHTML = '<p class="muted">Computing the ranking over the universe (about 20 s)…</p>'; return; }
  const rows = pot.rows.filter(r => !$('pot-trend').checked || r.above200);
  $('pot-meta').textContent = `${num(pot.count)} of ${num(pot.universe)} stocks have enough history · research ranking, not a buy list`;
  const z = (r, k) => r.z[k] == null ? '—' : num(r.z[k], 2);
  $('potential').innerHTML = table(['#Rank', 'Symbol', '#Score', '#Resid. mom z', '#Momentum z', '#52w-high z', '#Low-vol z', '#Delivery z', '#1M return', '#Volatility', 'Trend'],
    rows.slice(0, 150).map(r => `<tr><td class="num">${r.rank}</td><td>${stockLink(r.symbol)}</td><td class="num ${cls(r.score)}">${num(r.score, 2)}</td>` +
      `<td class="num">${z(r, 'resid_mom')}</td><td class="num">${z(r, 'mom_score')}</td><td class="num">${z(r, 'high52')}</td><td class="num">${z(r, 'low_vol')}</td>` +
      `<td class="num">${z(r, 'delivery')}</td><td class="num ${cls(r.ret_1m)}">${pct(r.ret_1m, 1)}</td><td class="num">${(r.vol * 100).toFixed(0)}%</td>` +
      `<td>${r.above200 ? '<span class="up">above 200d</span>' : '<span class="muted">below 200d</span>'}</td></tr>`), 'No stock has enough history yet.', true);
}
async function loadPotential() {
  try { pot = await api('potential?limit=2000'); paintPotential(); if (pot.status === 'computing') setTimeout(loadPotential, 5000); }
  catch (e) { $('potential').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
}
$('pot-trend').addEventListener('change', paintPotential);
loadPotential();
for (const id of ['search', 'filter']) $(id).addEventListener('input', paint);
load();
setInterval(() => { if (!document.hidden && !document.activeElement.matches('input,select')) load(); }, 75000);
})();
