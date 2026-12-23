/* ZILLERS India Lab: Algorithm Framework backtest (QuantConnect LEAN's universe -> alpha -> portfolio -> risk -> execution). */
(() => {
'use strict';
const {$, num, pct, esc, api, toast, table, money, stockLink} = Z;
const panel = $('framework-panel');
panel.innerHTML = `<div class="ph"><span><b>ALGORITHM FRAMEWORK</b> <em>LEAN's design: universe → alpha → portfolio construction → risk → execution</em></span></div>
  <div class="tools" style="flex-wrap:wrap;gap:8px;margin:6px 0">
    <label class="muted">Universe <select id="fw-universe"><option value="pit20" selected>top 20 by liquidity, point-in-time</option><option value="pit40">top 40 by liquidity, point-in-time</option><option value="10">top 10 potential (today's list)</option><option value="20">top 20 potential (today's list)</option><option value="list">my list…</option></select></label>
    <input id="fw-symbols" placeholder="RELIANCE, TCS, INFY, HDFCBANK" style="width:240px;display:none" aria-label="Stocks">
    <label class="muted">Alpha <select id="fw-alpha"></select></label>
    <label class="muted">Portfolio <select id="fw-pcm"></select></label>
    <label class="muted">Rebalance <select id="fw-rebalance"><option value="1">daily</option><option value="5" selected>weekly</option><option value="21">monthly</option></select></label>
    <label class="muted">Years <select id="fw-years"><option>1</option><option selected>3</option><option>5</option></select></label>
    <button id="fw-run" class="btn primary">RUN FRAMEWORK</button></div>
  <div class="tools" id="fw-risks" style="flex-wrap:wrap;gap:12px;margin:2px 0 8px"></div>
  <div id="fw-out"><p class="muted">Pick the models and press RUN FRAMEWORK. Every stock trades at the next open with slippage, the 1 %-of-volume cap and NSE delivery charges; statistics use LEAN's definitions against NIFTY 50.</p></div>`;

api('framework').then(o => {
  $('fw-alpha').innerHTML = Object.entries(o.alphas).map(([k, v]) => `<option value="${esc(k)}"${k === 'momentum' ? ' selected' : ''}>${esc(v)}</option>`).join('');
  $('fw-pcm').innerHTML = Object.entries(o.pcms).map(([k, v]) => `<option value="${esc(k)}">${esc(v)}</option>`).join('');
  $('fw-risks').innerHTML = Object.entries(o.risks).map(([k, v]) =>
    `<label class="muted"><input type="checkbox" value="${esc(k)}"${k === 'trailing' ? ' checked' : ''} style="width:16px"> ${esc(v)}</label>`).join('');
}).catch(e => { $('fw-out').innerHTML = `<p class="muted">${esc(e.message)}</p>`; });
$('fw-universe').addEventListener('change', () => { $('fw-symbols').style.display = $('fw-universe').value === 'list' ? '' : 'none'; });

const f2 = v => v == null ? '—' : v.toFixed(2);
function paint(r) {
  const s = r.statistics, c = r.curve;
  const all = c.flatMap(p => [p.nav, p.nifty]), lo = Math.min(...all), hi = Math.max(...all);
  const line = key => c.map((p, i) => `${(8 + i * 584 / Math.max(1, c.length - 1)).toFixed(1)},${(106 - 96 * (p[key] - lo) / (hi - lo || 1)).toFixed(1)}`).join(' ');
  const tile = (k, v, cl = '') => `<div><span>${k}</span><b class="${cl}">${v}</b></div>`;
  const kv = (k, v) => `<tr><td>${esc(k)}</td><td class="num">${v}</td></tr>`;
  $('fw-out').innerHTML = `<div class="tiles">` + tile('RETURN', pct(s.total_return, 1), s.total_return >= 0 ? 'up' : 'dn') +
    tile('NIFTY 50', pct(s.benchmark_return, 1), s.benchmark_return >= 0 ? 'up' : 'dn') + tile('SHARPE', f2(s.sharpe)) +
    tile('PROBABILISTIC SHARPE', s.probabilistic_sharpe == null ? '—' : Z.share(s.probabilistic_sharpe, 0)) +
    tile('MAX DRAWDOWN', pct(s.max_drawdown, 1), 'dn') + tile('CHARGES', money(s.total_fees)) + `</div>` +
    `<svg viewBox="0 0 600 112" width="100%" height="170" role="img" aria-label="Portfolio value versus NIFTY 50">` +
    `<polyline stroke="#8a93a6" stroke-width="1.5" stroke-dasharray="4 3" fill="none" points="${line('nifty')}"/>` +
    `<polyline stroke="#2ee6a6" stroke-width="2" fill="none" points="${line('nav')}"/></svg>` +
    `<p class="note"><span style="color:#2ee6a6">━</span> framework portfolio · <span class="muted">┅ NIFTY 50 (same capital)</span> · ${esc(r.start)} → ${esc(r.end)} · ` +
    `${esc(r.models.alpha)} · ${esc(r.models.portfolio)} · ${esc(r.models.risk.join(', ') || 'no risk model')} · rebalance every ${num(r.rebalance)} session(s) · ${esc(r.sources.join(' · '))}</p>` +
    `<div class="split" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px">` +
    table(['Statistic (LEAN definitions)', '#Value'], [
      kv('Compounding annual return', pct(s.cagr, 1)), kv('Annual standard deviation', pct(s.annual_std, 1)),
      kv('Sortino ratio', f2(s.sortino)), kv('Alpha (vs NIFTY)', pct(s.alpha, 1)), kv('Beta (vs NIFTY)', f2(s.beta)),
      kv('Information ratio', f2(s.information_ratio)), kv('Tracking error', pct(s.tracking_error, 1)), kv('Treynor ratio', f2(s.treynor)),
      kv('Drawdown recovery (sessions)', s.drawdown_recovery_days == null ? 'not recovered' : num(s.drawdown_recovery_days)),
      kv('Closed trades', num(s.trades)), kv('Win rate', s.win_rate == null ? '—' : Z.share(s.win_rate, 0)),
      kv('Profit-loss ratio', f2(s.profit_loss_ratio)), kv('Expectancy', f2(s.expectancy)), kv('Annual turnover', s.turnover == null ? '—' : s.turnover.toFixed(1) + '×')]) +
    table(['Session', 'Stock', 'Side', '#Shares', '#Price', '#Charges'], r.fills.slice(-25).reverse().map(f =>
      `<tr><td>${esc(f.day)}</td><td>${stockLink(f.symbol)}</td><td>${esc(f.side)}</td><td class="num">${num(f.qty)}</td><td class="num">${money(f.price)}</td><td class="num">${money(f.fee)}</td></tr>`),
      'No fills.') + `</div><p class="note">${num(r.fill_count)} fills across ${num(r.symbols.length)} stocks. Sharpe and Sortino subtract a 6.5 % risk-free rate; Probabilistic Sharpe is the chance the true Sharpe is above zero. Past results do not predict future returns.</p>`;
}

$('fw-run').addEventListener('click', async () => {
  const b = $('fw-run'); b.disabled = true; b.textContent = 'RUNNING…';
  const risks = [...document.querySelectorAll('#fw-risks input:checked')].map(x => x.value).join(',');
  const u = $('fw-universe').value;
  const q = new URLSearchParams({alpha: $('fw-alpha').value, pcm: $('fw-pcm').value, risk: risks, rebalance: $('fw-rebalance').value, years: $('fw-years').value});
  if (u === 'list') q.set('symbols', $('fw-symbols').value);
  else if (u.startsWith('pit')) q.set('pit', u.slice(3));        // membership decided at each rebalance, not today
  else q.set('top', u);
  try { paint(await api('framework?' + q)); } catch (e) { $('fw-out').innerHTML = `<p class="muted">${esc(e.message)}</p>`; toast(e.message, false); }
  finally { b.disabled = false; b.textContent = 'RUN FRAMEWORK'; }
});
})();
