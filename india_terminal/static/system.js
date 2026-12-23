/* ZILLERS India System: START ALL checks, fleet controls, data provider, universe, health, risk, AI, device. */
(() => {
'use strict';
const {$, num, pct, money, when, esc, kv, table, api, toast} = Z;
Z.header('SYSTEM');
let busy = false;
const share = (n, d = 1) => n == null ? '—' : (n * 100).toFixed(d) + '%';   // limits: no +/- sign

function paintChecks(s) {
  const a = s.startup || {};
  $('verdict').textContent = a.running ? 'Checks running…' : (a.verdict || 'Checks have not run');
  $('checks').innerHTML = table(['Group', 'Check', 'Status', '#ms', 'Detail'], (a.checks || []).map(c =>
    `<tr><td>${esc(c.group)}</td><td>${esc(c.name)}</td><td><span class="st ${esc(c.status)}">${esc(c.status.toUpperCase())}</span></td>` +
    `<td class="num">${num(c.latency_ms)}</td><td class="muted" style="white-space:normal;min-width:240px">${esc(c.detail)}</td></tr>`),
    'Press RUN CHECKS. Every feed, safety system and model is tested before the paper fleet may start.');
  const fl = s.fleet || {};
  $('agents').innerHTML = kv('Last heartbeat', when(fl.stamp)) + table(['Agent', 'State', 'Last event'],
    Object.entries(fl.agents || {}).map(([n, x]) => `<tr><td>${esc(n)}</td><td>${esc(x.state)}</td><td class="muted">${esc(when(x.last))}</td></tr>`),
    'No fleet heartbeat yet.');
  const r = s.risk || {};
  $('risk').innerHTML = kv('Starting paper capital', money(r.initial_nav)) + kv('Risk per trade', share(r.risk_fraction, 2)) +
    kv('Max capital per position', share(r.position_cap, 0)) + kv('Daily loss limit', share(r.loss_limit, 1)) + kv('Peak drawdown limit', share(r.drawdown_limit, 0)) +
    kv('Entries per day', r.daily_cap) + kv('Open positions', r.open_cap) + kv('Per sector', r.sector_cap) + kv('Max share of bar volume', share(r.participation, 1)) +
    kv('Live order routing', s.live, 'dn');
  const ai = (a.checks || []).filter(c => ['Models', 'LLMs'].includes(c.group));
  $('ai').innerHTML = table(['System', 'Status', 'Evidence'], ai.map(c =>
    `<tr><td>${esc(c.name)}</td><td><span class="st ${esc(c.status)}">${esc(c.status.toUpperCase())}</span></td><td class="muted" style="white-space:normal">${esc(c.detail)}</td></tr>`),
    'Run checks to test the local models.') + `<p class="note">${esc(s.model_mode || '')}. Models can veto a trade, never start one.</p>`;
  const cal = s.calendar || {}, d = s.device || {};
  $('device').innerHTML = kv('System', `${d.system || '?'} · Python ${d.python || '?'} · ${d.cpus || '?'} CPUs`) +
    kv('Last provider quote', when(s.last_quote)) + kv('Session (IST)', (cal.regular || []).join(' / ')) +
    kv('MIS square-off', (cal.mis_flat || '—') + ' IST') +
    `<details class="how"><summary>NSE trading holidays ${esc((cal.years || []).join(', '))}</summary><p>${esc((cal.holidays || []).join(' · '))}</p></details>`;
  return a.running;
}

function paintProvider(p) {
  const st = p.status || {};
  $('provider').innerHTML = kv('Active', st.active ? `${st.label} · ${st.realtime ? 'real time' : 'may be delayed'}` : 'not checked yet (run checks)', st.realtime ? 'up' : 'warn') +
    (st.fallback_reason ? `<p class="note warn">Fell back to Yahoo: ${esc(st.fallback_reason)}</p>` : '') +
    `<div class="tools" style="margin:8px 0"><label class="muted">Use <select id="prov">${(p.choices || []).map(c =>
      `<option value="${esc(c.key)}"${c.key === p.choice ? ' selected' : ''}>${esc(c.key === 'AUTO' ? 'AUTO · first configured broker, else Yahoo' : c.label)}</option>`).join('')}</select></label>` +
    `<button class="btn sm" id="prov-save">SAVE</button></div>` +
    `<p class="note">Real-time data comes with your own Dhan (Data API plan), FYERS, Angel One, Upstox or Zerodha account. Put the keys in <code>.env</code>; only the worker process reads them, never this page. Zerodha Kite needs no key: run <code>kite auth login</code> in your own terminal each morning. See docs/ZILLERS_INDIA_DATA_PROVIDERS.md. The paper fleet only starts on a real-time provider.</p>`;
  $('prov-save').addEventListener('click', async () => {
    if (!Z.signedIn()) return Z.signIn();
    try { const r = await api('providers', {choice: $('prov').value}); toast(`Provider set to ${r.choice}. ${r.note}`); load(); }
    catch (e) { toast(e.message, false); }
  });
}

function paintUniverse(u) {
  const b = u.backfill || {};
  $('universe').innerHTML = kv('Stocks', u.size ? `${num(u.size)} of ${num(u.target)}` : 'not built yet') + kv('As of session', u.as_of || '—') +
    kv('Smallest median turnover included', money(u.min_turnover_included)) + kv('Excluded (with reasons)', num(u.excluded_count)) +
    kv('Backfill', b.total ? `${b.running ? 'running · ' : ''}${num(b.done)} done · ${num(b.skipped)} already current · ${num(b.failed)} failed of ${num(b.total)} (${esc(b.provider || '')})` : 'not run') +
    (b.errors && b.errors.length ? `<details class="how"><summary>Backfill errors (${b.errors.length})</summary><p>${esc(b.errors.join(' · '))}</p></details>` : '') +
    kv('Intraday 15m history', (u.intraday || {}).total ? `${u.intraday.running ? 'running · ' : ''}${num(u.intraday.done)} of ${num(u.intraday.total)} stocks · ` +
      `${num(u.intraday.bars)} new bars since ${esc(u.intraday.since || '')} · ${num(u.intraday.failed)} failed (${esc(u.intraday.provider || '')})` : 'not run (needs a broker: refresh runs it nightly)') +
    `<p class="note">Built from NSE's own daily bhavcopy (last 20 sessions): EQ stocks priced ≥ ₹20, ETFs and trade-to-trade series excluded, ranked by median turnover. It refreshes after 18:00 IST each session day; with a broker connected, the top 100 also keep a year of 15-minute bars for intraday strategies.</p>`;
  $('u-run').disabled = !!u.running;
  $('u-run').textContent = u.running ? 'RUNNING…' : 'REFRESH + BACKFILL';
}

async function load() {
  try {
    const [s, p, u] = await Promise.all([api('system'), api('providers'), api('universe?limit=0')]);
    const running = paintChecks(s); paintProvider(p); paintUniverse(u);
    return running || u.running;
  } catch (e) { $('checks').innerHTML = `<p class="muted">${esc(e.message)}</p>`; return false; }
}

/** Masked password dialog (replaces prompt(), which shows the password in plain text and is blocked in some browsers). */
function askPassword(title, note) {
  let dlg = $('dlg-pw');
  if (!dlg) {
    document.body.insertAdjacentHTML('beforeend', `<dialog id="dlg-pw"><form method="dialog" id="f-pw"><h3 id="pw-title"></h3>` +
      `<p class="muted" style="font-size:12px" id="pw-note"></p><label>Password <input type="password" id="pw-in" autocomplete="current-password" required></label>` +
      `<div class="row"><button type="button" class="btn" id="pw-cancel">Cancel</button><button class="btn primary">Confirm</button></div></form></dialog>`);
    dlg = $('dlg-pw');
  }
  $('pw-title').textContent = title; $('pw-note').textContent = note || ''; $('pw-in').value = '';
  return new Promise(resolve => {
    const done = v => { dlg.close(); $('f-pw').onsubmit = null; $('pw-cancel').onclick = null; resolve(v); };
    $('f-pw').onsubmit = e => { e.preventDefault(); done($('pw-in').value); };
    $('pw-cancel').onclick = () => done(null);
    dlg.oncancel = () => resolve(null);
    dlg.showModal(); $('pw-in').focus();
  });
}

document.querySelectorAll('[data-action]').forEach(b => b.addEventListener('click', async () => {
  if (busy) return;
  if (!Z.signedIn()) return Z.signIn();
  const body = {action: b.dataset.action, mode: $('mode').value};
  if (body.action === 'release') {
    const pw = await askPassword('Release the halt', 'Type the administrator password again to release the halt latch.');
    if (!pw) return;
    body.password = pw;
  }
  busy = true;
  try { await api('control', body); toast(`${b.textContent.trim()}: sent`); await Z.refresh(); await load(); }
  catch (e) { toast(e.message, false); }
  finally { busy = false; }
}));
$('u-run').addEventListener('click', async () => {
  if (!Z.signedIn()) return Z.signIn();
  try { const r = await api('universe', {}); toast(r.note); load(); } catch (e) { toast(e.message, false); }
});
Z.on(() => load());
let fast = false;
(async function loop() { fast = await load(); setTimeout(loop, fast ? 3000 : 15000); })();
})();
