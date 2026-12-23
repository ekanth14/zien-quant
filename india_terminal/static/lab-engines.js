/* ZILLERS India Lab: open-source engines (VectorBT, NautilusTrader, TensorTrade + PPO, HftBacktest) on NSE bars. */
(() => {
'use strict';
const {$, num, pct, share, esc, api, toast, table, money} = Z;
const day = t => t ? new Date(t * 1000).toLocaleDateString('en-IN', {day: '2-digit', month: 'short', year: '2-digit', timeZone: 'Asia/Kolkata'}) : '—';
const tile = (k, v) => `<div><span>${k}</span><b>${v}</b></div>`;
const tone = x => x == null ? '' : x >= 0 ? 'up' : 'dn';
const PARAMS = {
  vectorbt: [],
  nautilus: [['fast', 'Fast EMA', 20, 2, 200], ['slow', 'Slow EMA', 50, 5, 400]],
  tensortrade: [['timesteps', 'PPO training steps', 20000, 2000, 200000], ['window', 'Observation window', 10, 3, 60]],
  hftbacktest: [['gamma', 'Risk aversion γ', 0.1, 0.001, 10], ['kappa', 'Order intensity κ (per ₹)', 100, 0.1, 10000],
                ['max_position', 'Max inventory (shares)', 10, 1, 10000], ['latency_ms', 'Order latency (ms)', 5, 0, 1000]],
};
const panel = $('engines-panel');
panel.innerHTML = `<div class="ph"><span><b>OPEN-SOURCE ENGINES</b> <em>VectorBT · NautilusTrader · TensorTrade + PPO · HftBacktest, on your archived NSE bars</em></span>
  <span class="tools"><select id="eng-engine" aria-label="Engine"></select>
  <input id="eng-symbol" list="symbols" value="RELIANCE" spellcheck="false" aria-label="NSE stock" style="width:120px">
  <button id="eng-run" class="btn primary">RUN ENGINE</button></span></div>
  <div class="tools" id="eng-params" style="flex-wrap:wrap;gap:8px;margin:6px 0"></div>
  <div class="tiles" id="eng-top"><span class="muted wait">loading…</span></div>
  <p class="note" id="eng-note"></p>
  <div id="eng-body"></div>
  <details class="how"><summary>How these engines are used</summary><p>Each library runs in its own Python environment (their numpy, pandas and TensorFlow versions conflict with each other and with ZILLERS), as a separate process that gets only the archived NSE bars and the NSE delivery charge rate, never broker or bot keys. <b>VectorBT</b> tests every fast/slow EMA pair at once, picks the best on the first 70% of bars and scores it on the last 30%. <b>NautilusTrader</b> replays the bars through its event-driven engine with its own order fills and accounting. <b>TensorTrade + Stable-Baselines3</b> trains a PPO agent on the first 70% and trades the last 30% unseen. <b>HftBacktest</b> runs the Avellaneda-Stoikov market maker (the KalshiMarketMaker model) with queue and latency simulation, which needs Level-2 tick files in work/hft-data/&lt;SYMBOL&gt;/. All decisions are made on a closed bar and filled on the next. Paper research only: past results do not predict future returns.</p></details>`;
let data = null, timer = null, wasRunning = false;

function renderParams() {
  const eng = $('eng-engine').value;
  $('eng-params').innerHTML = (PARAMS[eng] || []).map(([k, label, v, mn, mx]) =>
    `<label class="muted">${esc(label)} <input type="number" data-param="${k}" value="${v}" min="${mn}" max="${mx}" step="any" style="width:90px"></label>`).join('') ||
    '<span class="muted">No settings: the grid tests 55 EMA window pairs.</span>';
}

function body(r) {
  if (!r) return '<p class="muted">No run yet for this engine. Pick a stock and press RUN ENGINE.</p>';
  if (r.engine_key === 'vectorbt') {
    const b = r.best_in_sample;
    const rows = [...r.grid].sort((a, c) => (c.is_sharpe ?? -9) - (a.is_sharpe ?? -9)).slice(0, 12);
    return `<div class="tiles">${tile('BEST IN-SAMPLE PAIR', `EMA ${b.fast} / ${b.slow}`)}${tile('ITS OUT-OF-SAMPLE RETURN', `<span class="${tone(b.oos_return)}">${pct(b.oos_return, 1)}</span>`)}` +
      `${tile('BUY & HOLD (OUT-OF-SAMPLE)', `<span class="${tone(r.buy_hold_oos)}">${pct(r.buy_hold_oos, 1)}</span>`)}${tile('PAIRS BEATING BUY & HOLD', `${num(r.beats_buy_hold_count)} / ${num(r.combinations)}`)}` +
      `${tile('IN- VS OUT-OF-SAMPLE RANK MATCH', r.is_oos_rank_correlation == null ? '—' : num(r.is_oos_rank_correlation, 2))}</div>` +
      table(['Fast', 'Slow', 'Full return', 'Sharpe', 'Max DD', 'Trades', 'In-sample Sharpe', 'Out-of-sample Sharpe', 'Out-of-sample return'], rows.map(g =>
        `<tr><td class="num">${g.fast}</td><td class="num">${g.slow}</td><td class="num ${tone(g.total_return)}">${pct(g.total_return, 1)}</td><td class="num">${num(g.sharpe, 2)}</td>` +
        `<td class="num dn">${pct(g.max_dd, 1)}</td><td class="num">${num(g.trades)}</td><td class="num">${num(g.is_sharpe, 2)}</td><td class="num">${num(g.oos_sharpe, 2)}</td><td class="num ${tone(g.oos_return)}">${pct(g.oos_return, 1)}</td></tr>`)) +
      `<p class="note">Top 12 pairs by in-sample Sharpe. A rank match near 0 means the in-sample ranking did not carry over: picking the grid winner is mostly luck.</p>`;
  }
  if (r.engine_key === 'nautilus') {
    const tr = r.trades || [], gain = tr.filter(x => x.pnl_inr > 0).reduce((a, x) => a + x.pnl_inr, 0),
      loss = -tr.filter(x => x.pnl_inr < 0).reduce((a, x) => a + x.pnl_inr, 0);
    const pf = r.profit_factor ?? (loss ? gain / loss : null);
    return `<div class="tiles">${tile('RETURN', `<span class="${tone(r.total_return)}">${pct(r.total_return, 1)}</span>`)}${tile('BUY & HOLD', `<span class="${tone(r.buy_hold)}">${pct(r.buy_hold, 1)}</span>`)}` +
      `${tile('ROUND TRIPS', num(r.trade_count))}${tile('WIN RATE', share(r.win_rate, 0))}${tile('NSE CHARGES', money(r.commissions_inr))}${tile('PROFIT FACTOR', num(pf, 2))}</div>` +
      table(['Opened', 'Closed', 'Shares', 'Entry', 'Exit', 'P&L'], (r.trades || []).slice().reverse().map(t =>
        `<tr><td>${esc(t.opened)}</td><td>${esc(t.closed)}</td><td class="num">${num(t.qty)}</td><td class="num">${num(t.entry, 2)}</td><td class="num">${num(t.exit, 2)}</td><td class="num ${tone(t.pnl_inr)}">${money(t.pnl_inr)}</td></tr>`),
        'No trades in this period.', true);
  }
  if (r.engine_key === 'tensortrade') {
    return `<div class="tiles">${tile('AGENT, UNSEEN 30%', `<span class="${tone(r.test_return)}">${pct(r.test_return, 1)}</span>`)}${tile('BUY & HOLD, SAME PERIOD', `<span class="${tone(r.test_buy_hold)}">${pct(r.test_buy_hold, 1)}</span>`)}` +
      `${tile('AGENT, TRAINING 70%', pct(r.train_return, 1))}${tile('TRADES (TEST)', num(r.test_trades))}${tile('TIME IN MARKET (TEST)', share(r.test_exposure, 0))}${tile('TRAINING STEPS', num(r.timesteps))}</div>` +
      `<p class="note">${esc(r.verdict || '')}</p>`;
  }
  if (r.engine_key === 'hftbacktest') {
    if (r.status === 'NEEDS_TICK_DATA') return `<p class="note warn">${esc(r.message)}</p><p class="muted">Expected format: ${esc(r.data_format)}.</p>`;
    return `<div class="tiles">${tile('P&L AFTER CHARGES', `<span class="${tone(r.pnl_inr)}">${money(r.pnl_inr)}</span>`)}${tile('CHARGES', money(r.fees_inr))}` +
      `${tile('FILLS', num(r.fills))}${tile('TRADED VALUE', money(r.traded_value_inr))}${tile('MAX DRAWDOWN', money(r.max_drawdown_inr))}${tile('ENDING INVENTORY', num(r.final_position))}</div>` +
      `<p class="note">Files: ${esc((r.files || []).join(', '))}.</p>`;
  }
  return '';
}

function render() {
  const d = data; if (!d) return;
  const sel = $('eng-engine'), current = sel.value;
  if (!sel.options.length) {
    sel.innerHTML = Object.entries(d.engines).map(([k, e]) => `<option value="${k}">${esc(e.label)}${e.installed ? '' : ' (not installed)'}</option>`).join('');
    renderParams();
  }
  const eng = sel.value || current, info = d.engines[eng] || {}, r = (d.last || {})[eng];
  $('eng-run').disabled = !!d.running || !info.installed;
  $('eng-run').textContent = d.running ? `RUNNING ${String((d.job || {}).engine || '').toUpperCase()}…` : 'RUN ENGINE';
  $('eng-top').innerHTML = tile('ENGINE', `<a href="https://${esc(info.repo)}" target="_blank" rel="noopener">${esc(info.label)}</a>`) +
    tile('STATUS', info.installed ? 'installed' : 'not installed') +
    (r ? tile('LAST RUN', `${esc(r.symbol)} · ${day(r.at)}`) + tile('PERIOD', r.from ? `${day(r.from)} – ${day(r.to)}` : '—') + tile('RUN TIME', `${num(r.seconds, 1)} s`) : '');
  $('eng-body').innerHTML = body(r);
  $('eng-note').innerHTML = d.error && !d.running ? `<span class="warn">Last run failed: ${esc(d.error)}</span>` :
    (r && r.version ? `${esc(r.engine)} ${esc(r.version)} · ${esc(r.strategy || r.model || '')} · charges ${share(r.fee_per_side, 3)} per side (NSE delivery).` : '');
  if (wasRunning && !d.running) toast(d.error ? 'Engine run failed' : 'Engine run finished', !d.error);
  wasRunning = !!d.running;
  clearTimeout(timer); timer = setTimeout(load, d.running ? 2000 : 60000);
}
async function load() { try { data = await api('lab/engines'); render(); } catch { clearTimeout(timer); timer = setTimeout(load, 15000); } }
$('eng-engine').addEventListener('change', () => { renderParams(); render(); });
document.addEventListener('lab:result', e => { if (e.detail && e.detail.symbol) $('eng-symbol').value = e.detail.symbol; });
$('eng-run').addEventListener('click', async () => {
  if (!Z.signedIn()) return Z.signIn();
  const engine = $('eng-engine').value, symbol = $('eng-symbol').value.trim().toUpperCase();
  const params = {};
  for (const el of $('eng-params').querySelectorAll('[data-param]')) {
    const v = Number(el.value);
    if (!Number.isFinite(v)) return toast('Settings must be numbers', false);
    params[el.dataset.param] = v;
  }
  try { await api('lab/engines', {engine, symbol, params}); wasRunning = true; toast('Engine run started'); load(); } catch (e) { toast(e.message, false); }
});
load();
})();
