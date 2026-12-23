/* ZILLERS India Lab: strategy discovery panel (internet research -> local LLM -> safe rule -> Lab gate). */
(() => {
'use strict';
const {$, num, pct, esc, api, toast} = Z;
const short = t => t ? new Date(t * 1000).toLocaleString('en-IN', {timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false}) : '—';
const panel = $('discovery-panel');
panel.innerHTML = `<div class="ph"><span><b>STRATEGY DISCOVERY</b> <em>internet research → local LLM → safe rule → Lab gate · every 3 days</em></span>
  <span class="tools"><label class="muted" style="white-space:nowrap"><input type="checkbox" id="disc-auto" style="width:16px"> AUTO EVERY 3 DAYS</label>
  <button id="disc-run" class="btn primary">RUN DISCOVERY NOW</button></span></div>
  <div class="tiles" id="disc-top"><span class="muted wait">loading…</span></div>
  <p class="note" id="disc-last"></p>
  <pre class="note" id="disc-prog" style="max-height:110px;overflow:auto;white-space:pre-wrap;margin:6px 0"></pre>
  <div class="tools" style="justify-content:space-between;margin-top:6px"><span class="muted" id="disc-count"></span>
    <label class="muted">Show <select id="disc-filter"><option value="all">all rules</option><option value="PASSED">passing</option><option value="FAILED">failed</option><option value="REMOVED">removed</option></select></label></div>
  <div id="disc-tbl"></div>
  <details class="how"><summary>How discovery works</summary><p>Each run reads new arXiv papers and GitHub projects about trading rules, using titles and summaries only; no code is downloaded or run. The local LLM turns each idea into a rule built only from whitelisted indicators (close/open/high/low/volume, SMA, EMA, RSI, ROC, ATR %, z-score, Stoch %K, volume average, prior highs/lows, Bollinger bands, MACD). Anything else is rejected, including rules that compare an indicator with itself. A local generator adds a dozen new combinations. Every rule is then tested by the same Lab gate as above on RELIANCE, HDFCBANK and INFY daily bars, with Indian charges and the Deflated-Sharpe trial count set to every rule ever tested. A rule passes only if it is promoted on at least 2 of those stocks. With Yahoo history nothing can pass, because its corporate actions are unverified; broker history is needed. Survivors are re-tested every run and appear in the Lab table as "Discovered: …".</p></details>`;
let data = null, timer = null, wasRunning = false;

function render() {
  const d = data; if (!d) return;
  const s = d.schedule || {}, p = d.progress || {}, last = (d.runs || [])[0];
  $('disc-auto').checked = !!s.enabled;
  const tile = (k, v) => `<div><span>${k}</span><b>${v}</b></div>`;
  $('disc-top').innerHTML = tile('LAST RUN', short(s.last_run)) +
    tile('NEXT RUN', s.enabled ? (s.next_run && s.next_run > Date.now() / 1000 ? short(s.next_run) : 'due (within 10 min)') : 'auto off') +
    tile('RULES TESTED', num(d.total_trials)) + tile('PASSING', `<span class="${d.passed ? 'up' : ''}">${d.passed}</span>`) +
    tile('TEST STOCKS', `${esc((d.markets || []).join(' · '))} · ${esc(d.interval)}`);
  $('disc-last').textContent = last ? `Last run (${last.trigger}, ${last.seconds}s): ${last.ideas} new ideas online, ${last.llm_rules} turned into rules by the LLM, ` +
    `${last.generated} generated, ${last.tested} tested, ${last.passed} passed.` : '';
  $('disc-run').disabled = !!p.running;
  $('disc-run').textContent = p.running ? `RUNNING — ${String(p.stage || '').toUpperCase()}` : 'RUN DISCOVERY NOW';
  $('disc-prog').textContent = (p.log || []).slice(-10).join('\n');
  $('disc-prog').style.display = (p.log || []).length ? '' : 'none';
  const all = d.candidates || [], f = $('disc-filter').value, cands = f === 'all' ? all : all.filter(c => c.status === f);
  const n = st => all.filter(c => c.status === st).length;
  $('disc-count').textContent = all.length ? `${all.length} rules · ${n('PASSED')} passing · ${n('FAILED')} failed` : '';
  $('disc-tbl').innerHTML = cands.length ? Z.table(['Status', 'Rule', 'Family', 'Source', 'Stocks', '#Best OOS trades', 'Result', 'Tested', ''], cands.map(c => {
    const src = c.source || {};
    const link = src.url ? `<a href="${esc(src.url)}" target="_blank" rel="noopener noreferrer" title="${esc(src.title)}">${esc(src.kind)}</a>` : esc(src.kind || '—');
    const markets = Object.entries(c.markets || {}).map(([sym, m]) => `<span class="${m.passed ? 'up' : 'muted'}" title="${esc(m.error || (m.reasons || []).join(' · ') || 'passed')}">${esc(sym)} ${m.passed ? '✓' : '✗'}</span>`).join(' ');
    const best = Math.max(0, ...Object.values(c.markets || {}).map(m => m.oos_trades || 0));
    return `<tr><td><span class="st ${c.status === 'PASSED' ? 'ok' : c.status === 'REMOVED' ? 'fail' : 'skipped'}">${esc(c.status)}</span></td>` +
      `<td style="white-space:normal;min-width:300px;max-width:560px;font-size:11px"><b>${esc(c.spec.name)}</b><br><span class="muted">${esc(c.rule)}</span></td>` +
      `<td>${esc(c.spec.family)}</td><td>${link}</td><td>${markets}</td><td class="num">${best}</td>` +
      `<td class="muted" style="white-space:normal;min-width:170px;max-width:260px;font-size:11px">${esc(c.summary || '')}</td>` +
      `<td class="muted" title="Tested ${c.times_tested || 1}×">${short(c.last_tested)}</td>` +
      `<td>${c.status !== 'REMOVED' ? `<button class="btn sm" data-rm="${esc(c.id)}">REMOVE</button>` : ''}</td></tr>`;
  }), 'No rules match.', true) : `<p class="muted">${all.length ? 'No rules match this filter.' : 'No rules yet. Press RUN DISCOVERY NOW (a few minutes: the local LLM reads each idea).'}</p>`;
  if (wasRunning && !p.running) toast(last ? `Discovery finished: ${last.tested} rules tested, ${last.passed} passed` : 'Discovery finished', !!last);
  wasRunning = !!p.running;
  clearTimeout(timer); timer = setTimeout(load, p.running ? 3000 : 60000);
}
async function load() { try { data = await api('lab/discovery'); render(); } catch { clearTimeout(timer); timer = setTimeout(load, 15000); } }
const needAdmin = () => Z.signedIn() || (Z.signIn(), false);
$('disc-filter').addEventListener('change', render);
$('disc-run').addEventListener('click', async () => {
  if (!needAdmin()) return;
  try { await api('lab/discovery/run', {}); toast('Discovery started'); wasRunning = true; load(); } catch (e) { toast(e.message, false); }
});
$('disc-auto').addEventListener('change', async e => {
  const want = e.target.checked;
  if (!needAdmin()) { e.target.checked = !want; return; }
  try { await api('lab/discovery/schedule', {enabled: want}); toast(want ? 'Auto discovery every 3 days: ON' : 'Auto discovery: OFF'); load(); }
  catch (err) { e.target.checked = !want; toast(err.message, false); }
});
$('disc-tbl').addEventListener('click', async e => {
  const b = e.target.closest('[data-rm]'); if (!b || !needAdmin()) return;
  if (!confirm('Remove this rule? It leaves the Lab and is not re-tested.')) return;
  try { await api('lab/discovery/remove', {id: b.dataset.rm}); toast('Rule removed'); load(); } catch (err) { toast(err.message, false); }
});
load();
})();
