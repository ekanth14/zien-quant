/* Avyakta Lab: QuantConnect LEAN cross-check (the same signals executed by an independent engine). */
(() => {
'use strict';
const {$, num, pct, esc, api, toast, table, money} = Z;
const day = s => s ? `${s.slice(6, 8)}/${s.slice(4, 6)}/${s.slice(0, 4)}` : '—';
const panel = $('lean-panel');
panel.innerHTML = `<div class="ph"><span><b>LEAN CROSS-CHECK</b> <em>same signals, independent engine · QuantConnect LEAN (open source) running locally</em></span>
  <span class="tools"><input id="lean-symbol" list="symbols" value="RELIANCE" spellcheck="false" aria-label="NSE stock" style="width:120px">
  <select id="lean-strategy" aria-label="Strategy"><option value="">run the Lab (1d) first…</option></select>
  <button id="lean-run" class="btn primary">RUN IN LEAN</button></span></div>
  <div class="tiles" id="lean-top"><span class="muted">loading…</span></div>
  <p class="note" id="lean-note"></p>
  <div id="lean-pairs"></div>
  <details class="how"><summary>How the cross-check works</summary><p>The Avyakta Lab decides when to buy (one strategy on one stock, daily bars, CNC, ₹1 lakh per trade) and each trade's ATR stop, target and 5-session limit. QuantConnect LEAN, the open-source engine behind QuantConnect, then executes exactly those entries on the same NSE bars with its own order handling: market-on-open entries, stop-market and limit exits and its own portfolio accounting. Both engines use the NSE delivery charge schedule (STT both sides, stamp duty, DP charge, GST); LEAN's built-in Zerodha fee model, which uses intraday rates, is shown for reference. Expected differences: Avyakta adds volume-based slippage on every fill (LEAN fills at the exact open or stop price), and LEAN's NSE calendar skips special Saturday sessions (Budget Day, mock sessions). Large unexplained gaps mean an assumption needs checking. On this Mac LEAN runs natively from ~/lean; install it once in Terminal with <code>~/ZillersIndia/mac/zillers.sh lean</code>.</p></details>`;
let data = null, timer = null, wasRunning = false, rows = [];

document.addEventListener('lab:result', e => {
  const r = e.detail;
  if (r.interval !== '1d') return;               // the cross-check uses daily bars
  rows = r.rows;
  $('lean-symbol').value = r.symbol;
  $('lean-strategy').innerHTML = rows.map(x => `<option value="${esc(x.key)}">${esc(x.name)} · ${num(x.trades)} trades</option>`).join('');
});

function render() {
  const d = data; if (!d) return;
  const last = d.last, c = last && last.comparison;
  const tile = (k, v) => `<div><span>${k}</span><b>${v}</b></div>`;
  $('lean-run').disabled = !!d.running || !d.available;
  $('lean-run').textContent = d.running ? 'RUNNING IN LEAN…' : 'RUN IN LEAN';
  if (!d.available) { $('lean-top').innerHTML = '<span class="muted">LEAN is not installed on this computer. Install it once in Terminal: <code>~/ZillersIndia/mac/zillers.sh lean</code> (about 10 minutes).</span>'; return; }
  if (!c) {
    $('lean-top').innerHTML = '<span class="muted">No cross-check yet. Run the Lab on daily bars, pick a strategy and press RUN IN LEAN.</span>';
  } else {
    $('lean-top').innerHTML = tile('STOCK · STRATEGY', `${esc(last.symbol)} · ${esc(last.name)}`) +
      tile('TRADES (AVYAKTA / LEAN)', `${num(c.trades.zillers)} / ${num(c.trades.lean)}`) +
      tile('RETURN (AVYAKTA / LEAN)', `<span class="${c.return.zillers >= 0 ? 'up' : 'dn'}">${pct(c.return.zillers, 1)}</span> / <span class="${c.return.lean >= 0 ? 'up' : 'dn'}">${pct(c.return.lean, 1)}</span>`) +
      tile('CHARGES (AVYAKTA / LEAN)', `${money(c.fees.zillers)} / ${money(c.fees.lean)}`) +
      tile('SAME EXIT DAY', c.same_exit_day == null ? '—' : Z.share(c.same_exit_day, 1)) +
      tile('MEAN GAP / TRADE', c.mean_gap == null ? '—' : pct(c.mean_gap, 2));
    const s = last.lean_statistics || {};
    $('lean-note').innerHTML = `${esc(day(last.period[0]))} – ${esc(day(last.period[1]))} · LEAN ran in ${num(last.seconds)} s. ` +
      `LEAN trade statistics: average win ${esc(s['Average Win'] || '—')}, average loss ${esc(s['Average Loss'] || '—')}, ` +
      `profit-loss ratio ${esc(s['Profit-Loss Ratio'] || '—')}, expectancy ${esc(s['Expectancy'] || '—')} ` +
      `(LEAN's account-level Sharpe and drawdown are not shown: its account holds far more cash than the one ₹1 lakh trade at a time). ` +
      `LEAN's own Zerodha fee model (intraday rates) would charge ${money(c.fees.lean_zerodha_model)} instead of ${money(c.fees.lean)}.` +
      (last.open_trade ? ' One trade was still open at the end.' : '');
    const differs = (c.pairs || []).filter(p => p.lean_exit !== p.zillers_exit || Math.abs((p.lean_net ?? 0) - p.zillers_net) > .005);
    $('lean-pairs').innerHTML = `<details class="how"${differs.length ? '' : ''}><summary>Trades that differ by exit day or more than 0.5 % (${differs.length} of the last ${(c.pairs || []).length})</summary>` +
      table(['Signal', 'Avyakta exit', 'LEAN exit', 'LEAN reason', 'Avyakta net', 'LEAN net'], differs.map(p =>
        `<tr><td>${esc(day(p.signal))}</td><td>${esc(day(p.zillers_exit))}</td><td>${esc(day(p.lean_exit))}</td><td>${esc(p.lean_reason || '—')}</td>` +
        `<td class="num ${p.zillers_net >= 0 ? 'up' : 'dn'}">${pct(p.zillers_net, 2)}</td><td class="num ${(p.lean_net ?? 0) >= 0 ? 'up' : 'dn'}">${p.lean_net == null ? '—' : pct(p.lean_net, 2)}</td></tr>`),
        'Every recent trade matched.') + '</details>';
  }
  if (d.error && !d.running) $('lean-note').innerHTML = `<span class="warn">Last run failed: ${esc(d.error)}</span>`;
  if (wasRunning && !d.running) toast(d.error ? 'LEAN cross-check failed' : 'LEAN cross-check finished', !d.error);
  wasRunning = !!d.running;
  clearTimeout(timer); timer = setTimeout(load, d.running ? 2000 : 60000);
}
async function load() { try { data = await api('lab/lean'); render(); } catch { clearTimeout(timer); timer = setTimeout(load, 15000); } }
$('lean-run').addEventListener('click', async () => {
  if (!Z.signedIn()) return Z.signIn();
  const symbol = $('lean-symbol').value.trim().toUpperCase(), strategy = $('lean-strategy').value;
  if (!strategy) return toast('Run the Lab on daily (1d) bars first, then pick a strategy', false);
  try { await api('lab/lean', {symbol, strategy}); wasRunning = true; toast('LEAN cross-check started'); load(); } catch (e) { toast(e.message, false); }
});
load();
})();
