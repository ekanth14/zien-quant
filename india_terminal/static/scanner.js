/* ZILLERS India Scanner: autopilot state, shortlist and every stock with its score or exclusion reasons. */
(() => {
'use strict';
const {$, num, pct, when, esc, cls, stockLink, kv, table, api} = Z;
Z.header('SCANNER');
let s = null;

function paint() {
  if (!s) return;
  const rot = s.rotation || {};
  $('auto').innerHTML = kv('Fleet', s.running ? `${s.mode} running` : 'stopped') + kv('Last rotation', when(rot.stamp)) +
    kv('Next rotation', s.running && rot.next ? when(rot.next) + ' (while flat)' : 'when the session opens and the fleet runs') +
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
      `<td class="${r.reasons.length ? 'muted' : 'up'}" style="white-space:normal;min-width:200px">${esc(r.reasons.join(' · ') || 'Eligible')}</td></tr>`),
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
