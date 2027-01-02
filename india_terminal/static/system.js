/* ZILLERS India System: START ALL checks, fleet controls, data provider, universe, health, risk, AI, device. */
(() => {
'use strict';
const {$, num, pct, money, when, esc, kv, table, api, toast} = Z;
Z.header('SYSTEM');
let busy = false;
const share = (n, d = 1) => n == null ? '—' : (n * 100).toFixed(d) + '%';   // limits: no +/- sign
const cap = n => n >= 1000 ? 'No limit' : n;                                   // config/india.json: 1,000 means none

/** Leaves the page alone when nothing changed, so that a check in progress costs nothing and its animation doesn't start again. */
const paint = (id, html) => { const e = $(id); if (e.painted !== html) { e.painted = html; e.innerHTML = html; } };

function paintChecks(s, controls) {
  const a = s.startup || {}, now = a.running && a.now;
  const stopped = !a.running && !controls.running && (a.checks || []).some(c => c.group === 'Launch' && c.status === 'ok');
  const release = document.querySelector('[data-action=release]');
  release.disabled = !controls.halted;
  release.title = controls.halted ? '' : 'No halt is on, so there is nothing to release';
  paint('verdict', a.running ? `<span class="wait">${now ? `Testing ${esc(now.name)}… ${(a.checks || []).length} done` : 'Starting the checks…'}</span>` : esc(a.verdict || 'Checks have not run') +
    (!stopped ? '' : controls.halted ? '. <span class="warn">A halt has stopped the paper bots since then.</span> RELEASE HALT ends it, then START ALL starts them again.' :
      '. <span class="warn">The paper bots have been stopped since then.</span> START ALL starts them again.'));
  paint('checks', table(['Group', 'Check', 'Status', '#ms', 'Detail'], (a.checks || []).map(c =>
    `<tr><td>${esc(c.group)}</td><td>${esc(c.name)}</td><td><span class="st ${esc(c.status)}">${esc(c.status.toUpperCase())}</span></td>` +
    `<td class="num">${num(c.latency_ms)}</td><td class="muted" style="white-space:normal;min-width:240px">${esc(c.detail)}</td></tr>`),
    'Press RUN CHECKS. Every feed, safety system and model is tested before the paper fleet may start.'));
  const fl = s.fleet || {};
  $('agents').innerHTML = kv('Last heartbeat', when(fl.stamp)) + table(['Agent', 'State', 'Last event'],
    Object.entries(fl.agents || {}).map(([n, x]) => `<tr><td>${esc(n)}</td><td>${esc(x.state)}</td><td class="muted">${esc(when(x.last))}</td></tr>`),
    'No fleet heartbeat yet.');
  const r = s.risk || {};
  $('risk').innerHTML = kv('Starting paper capital', money(r.initial_nav)) + kv('Risk per trade', share(r.risk_fraction, 2)) +
    kv('Max capital per position', share(r.position_cap, 0)) + kv('Daily loss limit', share(r.loss_limit, 1)) + kv('Peak drawdown limit', share(r.drawdown_limit, 0)) +
    kv('Entries per day', cap(r.daily_cap)) + kv('Open positions', cap(r.open_cap)) + kv('Per sector', cap(r.sector_cap)) + kv('Max share of bar volume', share(r.participation, 1)) +
    kv('Live order routing', s.live, 'dn');
  const ai = (a.checks || []).filter(c => ['Models', 'LLMs'].includes(c.group));
  $('ai').innerHTML = table(['System', 'Status', 'Evidence'], ai.map(c =>
    `<tr><td>${esc(c.name)}</td><td><span class="st ${esc(c.status)}">${esc(c.status.toUpperCase())}</span></td><td class="muted" style="white-space:normal">${esc(c.detail)}</td></tr>`),
    'Run checks to test the local models.') + `<p class="note">${esc(s.model_mode || '')}. Models can veto a trade, never start one.</p>`;
  const cal = s.calendar || {}, d = s.device || {};
  $('device').innerHTML = kv('System', `${d.system || '?'} · Python ${d.python || '?'} · ${d.cpus || '?'} CPUs`) +
    kv('Last provider quote', when(s.last_quote)) + kv('Session (IST)', (cal.regular || []).join(' / ')) +
    kv('MIS square-off', (cal.mis_flat || '—') + ' IST') +
    kv('Kept awake', d.awake ? 'yes, until 16:00' : d.keeps_awake ? 'on market days from 08:45 to 16:00, while the paper bots run' : 'no (keep_awake is off in config/india.json)') +
    `<details class="how"><summary>NSE trading holidays ${esc((cal.years || []).join(', '))}</summary><p>${esc((cal.holidays || []).join(' · '))}</p></details>`;
  return a.running;
}

function paintProvider(p) {
  const st = p.status || {};
  $('provider').innerHTML = kv('Active', st.active ? `${st.label} · ${st.realtime ? 'real time' : 'may be delayed'}` : 'not checked yet (run checks)', st.realtime ? 'up' : 'warn') +
    kv('Backup', st.backup ? `${st.backup} · takes over when ${st.active} can't answer` : 'none') +
    (st.fallback_reason ? `<p class="note warn">${esc(st.active || 'Another provider')} is used instead: ${esc(st.fallback_reason)}</p>` : '') +
    (st.backup_problem ? `<p class="note warn">The backup is not ready: ${esc(st.backup_problem)}</p>` : '') + `<p class="note warn" id="prov-now" hidden></p>` +
    `<div class="tools" style="margin:8px 0"><label class="muted">Use <select id="prov">${(p.choices || []).map(c =>
      `<option value="${esc(c.key)}"${c.key === p.choice ? ' selected' : ''}>${esc(c.key === 'AUTO' ? 'AUTO · first configured broker, else Yahoo' : c.label)}</option>`).join('')}</select></label>` +
    `<label class="muted">Backup <select id="prov-2">${(p.backups || []).map(c => `<option value="${esc(c.key)}"${c.key === p.backup ? ' selected' : ''}>${esc(c.label)}</option>`).join('')}</select></label>` +
    `<button class="btn sm" id="prov-save">SAVE</button></div>` +
    `<p class="note">With a backup, the second broker answers when the first one fails or its prices stop moving, and the bots skip a stock while the two prices differ by more than 0.5 %.</p>` +
    `<p class="note">Real-time data comes with your own Dhan (Data API plan), FYERS, Angel One, Upstox or Zerodha account. Put the keys in <code>.env</code>; only the worker process reads them, never this page. Zerodha Kite needs no key: run <code>kite auth login</code> in your own terminal each morning. Kite MCP is a second way to the same prices and serves best as a backup; its sign-in is in docs/KITE_CONNECTION.md. See docs/ZILLERS_INDIA_DATA_PROVIDERS.md. The paper fleet only starts on a real-time provider.</p>`;
  $('prov-save').addEventListener('click', async () => {
    if (!Z.signedIn()) return Z.signIn();
    try { const r = await api('providers', {choice: $('prov').value, backup: $('prov-2').value}); toast(`Provider set to ${r.choice}. ${r.note}`); load(); }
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

async function loadLinks() {
  $('v-form').hidden = !Z.signedIn();
  if (!Z.signedIn()) { $('v-new').hidden = true; $('v-url').value = ''; $('v-links').innerHTML = '<p class="muted">Sign in to make and remove viewing links.</p>'; return; }
  try {
    $('v-links').innerHTML = table(['For', '#Browsers', 'Last look', 'Ends', ''], (await api('access')).links.map(l =>
      `<tr><td>${esc(l.name)}</td><td class="num">${l.used} of ${l.browsers}</td><td class="muted">${l.seen ? when(l.seen) : 'not opened yet'}</td><td class="muted">${when(l.ends)}</td>` +
      `<td><button class="btn sm danger" data-unlink="${l.id}">REMOVE</button></td></tr>`), 'No viewing links.');
  } catch (e) { $('v-links').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
}
$('v-form').addEventListener('submit', async e => {
  e.preventDefault();
  const f = e.target;
  try {
    const r = await api('access', {action: 'invite', name: f.who.value, days: Number(f.days.value), browsers: Number(f.browsers.value)});
    $('v-new').hidden = false; $('v-url').value = location.origin + r.link; $('v-url').select(); f.who.value = ''; loadLinks();
  } catch (err) { toast(err.message, false); }
});
$('v-copy').addEventListener('click', async () => {
  try { await navigator.clipboard.writeText($('v-url').value); toast('Link copied'); } catch { $('v-url').select(); }
});
$('v-links').addEventListener('click', async e => {
  const b = e.target.closest('[data-unlink]');
  if (!b || !confirm('Remove this link? Browsers that use it are signed out at once.')) return;
  try { await api('access', {action: 'remove', id: Number(b.dataset.unlink)}); loadLinks(); } catch (err) { toast(err.message, false); }
});

const TRY = {
  net_reward: ['Enough gain after charges', r => `Refuses a trade that would gain less at its target than it would lose at its stop, both after charges.`],
  open_risk: ['One limit for all open trades', r => `Refuses or shrinks a trade when all open positions together could lose more than ${share(r.open_risk)} of the account at their stops.`],
  own_levels: ["Levels from the stock's own range", r => `Puts the stop ${r.range} times the average range away, or under the last low if that is further, and the target twice as far.`],
  trail: ['Stop that follows the price', r => `Once a trade is up by its first risk, the stop stays ${r.trail} average ranges below the latest high. It never moves down.`],
  early_only: ['Buy only early in the day', r => `Buys nothing from ${r.last_entry} on, and no intraday trade whose gain at the target is less than ${r.reward_risk} times its loss at the stop.`],
  ride: ['Let strong risers ride', r => `Once, when a share nears its target on a strong rise, the target moves up by twice the first risk, and the stop stays ${r.trail} average ranges below the highest price since. Delivery shares not on their first day.`],
  raise_target: ['Let strong risers run on', r => 'Moves target and stop up when a delivery share nears its target on a strong rise. Twice at most, and never on the first day.']};
async function loadExperiments() {
  try {
    const x = await api('experiments'), s = x.study, signed = Z.signedIn(), part = {MIS: 'Intraday', CNC: 'Delivery'};
    const past = name => ((s && s.rows) || []).filter(r => r.name === name).map(r => `${part[r.product]}: ${pct(r.with)} instead of ${pct(r.usual)}`).join('<br>') || 'not tested';
    $('experiments').innerHTML = table(['Experiment', 'What it does', 'Average past trade, after charges', 'Now', ''], Object.entries(TRY).map(([k, [name, what]]) =>
      `<tr><td><b>${name}</b></td><td style="white-space:normal;min-width:220px">${what(x.rules)}</td><td>${past(k)}</td><td class="${x.on[k] ? 'up' : 'muted'}">${x.on[k] ? 'ON' : 'off'}</td>` +
      `<td>${signed ? `<button class="btn sm" data-try="${k}" data-on="${!x.on[k]}">${x.on[k] ? 'SWITCH OFF' : 'SWITCH ON'}</button>` : ''}</td></tr>`)) +
      (s ? `<p class="note">Tested on ${s.stocks} shares from ${esc(s.from)} to ${esc(s.to)}, with the account's two price rules, without the AI. The rules lost money with every experiment, too. ` +
        'A switch counts from the next trade; the stop and target experiments also move open positions. Manual orders keep the levels you gave them until then.</p>' : '');
  } catch (e) { $('experiments').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
}
$('experiments').addEventListener('click', async e => {
  const b = e.target.closest('[data-try]');
  if (!b) return;
  try { await api('experiments', {name: b.dataset.try, on: b.dataset.on === 'true'}); toast('Saved'); } catch (err) { toast(err.message, false); }
  loadExperiments();
});

async function load() {
  try {
    const [s, p, u, controls] = await Promise.all([api('system'), api('providers'), api('universe?limit=0'), api('status')]);
    const running = paintChecks(s, controls); paintProvider(p); paintUniverse(u);
    const now = (s.fleet || {}).backup;
    if (now && now.why && Date.now() / 1000 - s.fleet.stamp < 300) {
      $('prov-now').hidden = false;
      $('prov-now').textContent = `${now.second} has answered for ${now.first} since ${when(now.since)}: ${now.why}`;
    }
    loadLinks(); loadExperiments();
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
  try { await api('control', body); toast(body.action === 'release' ? 'Halt released. START ALL starts the paper bots again.' : `${b.textContent.trim()}: sent`); await Z.refresh(); await load(); }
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
