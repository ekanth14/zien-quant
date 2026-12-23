/* ZILLERS India Strategy Lab: run every candidate on one stock, show the promotion gate, catalog and replay. */
(() => {
'use strict';
const {$, num, pct, share, money, when, esc, cls, stockLink, kv, table, api} = Z;
Z.header('LAB');
const q = new URLSearchParams(location.search);
if (q.get('symbol')) $('symbol').value = q.get('symbol').toUpperCase();
let last = null, lastReplay = null;

function paint(r) {
  last = r;
  document.dispatchEvent(new CustomEvent('lab:result', {detail: {...r, symbol: $('symbol').value.trim().toUpperCase()}}));
  const n = r.rows.length + r.missing.length;
  $('meta').textContent = `${$('symbol').value} · ${r.interval} · ${r.product} · ${r.source} · last bar ${when(r.as_of)}`;
  $('summary').innerHTML = `<div><span>CANDIDATES</span><b>${n}</b></div><div><span>PROMOTED</span><b class="${r.promoted.length ? 'up' : ''}">${r.promoted.length}</b></div>` +
    `<div><span>PBO (${r.splits} SPLITS)</span><b class="${r.pbo != null && r.pbo < .3 ? 'up' : 'dn'}">${share(r.pbo, 1)}</b></div>` +
    `<div><span>BEST OOS</span><b class="${cls(r.rows[0] && r.rows[0].oos)}">${r.rows[0] ? esc(r.rows[0].name) + ' ' + pct(r.rows[0].oos, 1) : '—'}</b></div>`;
  const tested = r.rows.filter(x => x.p != null);
  const warnings = [];
  if (r.timing && r.timing.available < r.timing.required) {
    warnings.push(`Only ${r.timing.available} timing shifts available. Testing ${n} candidates requires at least ${r.timing.required} shifts. More history is needed.`);
  } else if (tested.length && tested.every(x => x.p >= .05 / n)) {
    warnings.push(`No strategy beat random timing after correction for ${n} candidates.`);
  }
  const bestCount = Math.max(0, ...r.rows.map(x => x.oos_trades));
  if (bestCount < 100) warnings.push(`Largest out-of-sample trade count is ${bestCount} of 100 required.`);
  if (r.coverage) warnings.push(r.coverage);
  $('warn').textContent = warnings.join(' ');
  $('table').innerHTML = table(['Strategy', '#Net', '#CAGR', '#Sharpe', '#Sortino', '#Max DD', '#Calmar', '#Trades', '#Win', '#PF', '#Exposure', '#IS', '#OOS', '#OOS 2× slip', '#Charges', '#OOS trades', '#Expectancy', '#DSR p', 'Gate'],
    r.rows.map(s => `<tr><td>${esc(s.name)}</td><td class="num ${cls(s.net)}">${pct(s.net, 1)}</td><td class="num ${cls(s.cagr)}">${pct(s.cagr, 1)}</td>` +
      `<td class="num">${num(s.sharpe, 2)}</td><td class="num">${num(s.sortino, 2)}</td><td class="num dn">${pct(s.drawdown, 1)}</td><td class="num">${num(s.calmar, 2)}</td>` +
      `<td class="num">${s.trades}</td><td class="num">${share(s.win_rate, 0)}</td><td class="num">${num(s.profit_factor, 2)}</td><td class="num">${share(s.exposure, 0)}</td>` +
      `<td class="num ${cls(s.in_sample)}">${pct(s.in_sample, 1)}</td><td class="num ${cls(s.oos)}">${pct(s.oos, 1)}</td><td class="num ${cls(s.stress_oos)}">${pct(s.stress_oos, 1)}</td>` +
      `<td class="num">${money(s.charges)}</td><td class="num">${s.oos_trades}</td><td class="num ${cls(s.expectancy)}">${pct(s.expectancy, 2)}</td>` +
      `<td class="num">${s.dsr_p == null ? '—' : s.dsr_p.toFixed(3)}</td>` +
      `<td>${s.reasons.length ? `<span class="gate-no" title="${esc(s.reasons.join(' · '))}">✗ ${esc(s.reasons[0])}${s.reasons.length > 1 ? ' +' + (s.reasons.length - 1) : ''}</span>` : '<span class="gate-ok">PROMOTED</span>'}</td></tr>`),
    'No results.', true);
  const c = r.catalog || {};
  $('cat-meta').textContent = c.features ? `${c.indicators} indicators → ${c.features} no-lookahead features` : (c.status || '');
  $('catalog').innerHTML = c.latest ? `<p>Each value at bar t uses bars ≤ t only. Rule candidates built from the catalog appear in the table.</p>` +
    `<details><summary>Latest values (${c.features})</summary><div style="columns:2;max-height:260px;overflow:auto">` +
    Object.entries(c.latest).map(([k, v]) => `<div>${esc(k)} <b>${v == null ? '—' : Number(v).toPrecision(5)}</b></div>`).join('') + '</div></details>' : esc(c.error || 'Catalog unavailable');
  $('cands').innerHTML = `<p>${r.rows.map(x => esc(x.name)).join(' · ')}</p>` + (r.missing.length ? `<p class="warn">Not evaluated: ${esc(r.missing.join(', '))}</p>` : '');
}

async function run() {
  const sym = $('symbol').value.trim().toUpperCase();
  if (!/^[A-Z0-9&-]{1,24}$/.test(sym)) return;
  $('run').disabled = true; $('run').textContent = 'RUNNING…';
  $('meta').textContent = `Testing every candidate on ${sym}…`;
  try { paint(await api(`lab?symbol=${encodeURIComponent(sym)}&interval=${$('interval').value}&product=${$('product').value}`)); }
  catch (e) { $('table').innerHTML = `<p class="muted">${esc(e.message)}</p>`; $('meta').textContent = sym; }
  finally { $('run').disabled = false; $('run').textContent = 'RUN'; }
}

async function replaySetup() {
  try {
    const d = await api('portfolio-replay');
    $('r-symbols').value = d.symbols.join(', ');
    $('r-model').innerHTML = Object.entries(d.models).map(([k, v]) => `<option value="${esc(k)}">${esc(v)}</option>`).join('');
    $('r-run').dataset.start = d.start; $('r-run').dataset.capital = d.capital;
  } catch { /* replay unavailable */ }
}
function paintReplay(r) {
  lastReplay = r;
  const pts = r.curve.map(s => s.nav), lo = Math.min(...pts), hi = Math.max(...pts);
  const line = pts.map((v, i) => `${(8 + i * 584 / Math.max(1, pts.length - 1)).toFixed(1)},${(106 - 96 * (v - lo) / (hi - lo || 1)).toFixed(1)}`).join(' ');
  const lastPt = r.curve.at(-1);
  $('replay').innerHTML = `<div class="tiles"><div><span>RETURN</span><b class="${cls(r.net)}">${pct(r.net, 1)}</b></div>` +
    `<div><span>WATCHLIST BENCHMARK</span><b class="${cls(r.benchmark)}">${pct(r.benchmark, 1)}</b></div><div><span>MAX DRAWDOWN</span><b class="dn">${pct(r.drawdown, 1)}</b></div>` +
    `<div><span>CHARGES / SLIPPAGE</span><b>${money(r.fees)} / ${money(r.slippage)}</b></div><div><span>FILLS · UNFILLED</span><b>${r.fill_count} · ${r.unfilled}</b></div>` +
    `<div><span>CASH · RECEIVABLES</span><b>${money(lastPt.cash)} · ${money(lastPt.unsettled)}</b></div></div>` +
    `<svg viewBox="0 0 600 112" width="100%" height="160" role="img" aria-label="Portfolio value"><polyline stroke="#2ee6a6" stroke-width="2" fill="none" points="${line}"/></svg>` +
    `<p class="note">${esc(r.name)} · ${esc(r.start)} → ${esc(r.end)} · ${esc(r.sources.join(' · '))}</p>` +
    table(['Session', 'Symbol', 'Side', '#Shares', '#Price', '#Charges', '#Slippage'], r.fills.slice(-40).reverse().map(f =>
      `<tr><td>${esc(f.day)}</td><td>${stockLink(f.symbol)}</td><td>${esc(f.side)}</td><td class="num">${f.qty}</td><td class="num">${money(f.price)}</td><td class="num">${money(f.fee)}</td><td class="num">${money(f.slippage)}</td></tr>`));
}
$('r-run').addEventListener('click', async () => {
  const b = $('r-run'); b.disabled = true; b.textContent = 'REPLAYING…';
  try {
    paintReplay(await api('portfolio-replay?' + new URLSearchParams({symbols: $('r-symbols').value, model: $('r-model').value,
      start: b.dataset.start || '', capital: b.dataset.capital || '1000000', stress: $('r-stress').value})));
  } catch (e) { $('replay').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
  finally { b.disabled = false; b.textContent = 'RUN REPLAY'; }
});

$('run').addEventListener('click', run);
api('markets').then(m => { $('symbols').innerHTML = m.rows.filter(r => r.universe_rank).sort((a, b) => a.universe_rank - b.universe_rank)
  .map(r => `<option value="${esc(r.symbol)}">${esc(r.name)}</option>`).join(''); }).catch(() => {});
Z.on(k => { if (k === 'units') { if (last) paint(last); if (lastReplay) paintReplay(lastReplay); } });
replaySetup();
run();
})();
