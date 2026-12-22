/* Avyakta System: START ALL checks, fleet controls, data provider(s), universe, health, risk, AI, device. */
(() => {
'use strict';
const {$, num, pct, money, when, esc, kv, table, api, toast} = Z;
Z.header('SYSTEM');
Z.pageTabs([['run', 'Run & checks'], ['data', 'Data'], ['more', 'AI & device'], ['access', 'Viewer access']]);
let busy = false;
const share = (n, d = 1) => n == null ? '—' : (n * 100).toFixed(d) + '%';   // limits: no +/- sign

/** The checks record what they read (True, a count, the broker's session): said in words here. */
const READ_AS = {'Master halt': 'Halt released', 'Risk governor': 'PAPER or OBSERVE mode, never live', 'Rule desk': 'Daily rules computed (BPCL)'};
const COUNTED = {Instruments: 'NSE instruments', 'Historical candles': 'candles of 15 minutes read (RELIANCE, last 10 days)', Scanner: 'stocks scanned'};
function evidence(c) {
  const d = String(c.detail ?? '');
  if (d === 'True') return READ_AS[c.name] || 'Answers';
  if (/^\d+(\.\d+)?$/.test(d)) return c.name === 'Depth' ? `Best bid ₹${num(d)} (RELIANCE)` : `${num(d)} ${COUNTED[c.name] || ''}`.trim();
  if (c.name === 'Exchange calendar' && /^[A-Za-z][A-Za-z -]*$/.test(d)) return `NSE ${d.toLowerCase()} when checked`;
  if (c.name === 'Session' && d.startsWith('{')) {
    const get = re => (re.exec(d) || [])[1], until = get(/'expires': (\d+)/), more = get(/'secondaries': \[([^\]]+)\]/);
    return `${get(/'provider': '(\w+)'/) || 'Broker'} signed in` + (until ? ` until ${when(+until)}` : '') + (more ? ` · also connected: ${more.replace(/'/g, '')}` : '');
  }
  return d;
}
const checkedAt = a => a.time && (a.checks || []).length ? ` · checked ${when(a.time)}` : '';

function paintChecks(s) {
  const a = s.startup || {};
  $('verdict').textContent = a.running ? 'Checks running…' : (a.verdict || 'Checks have not run') + checkedAt(a);
  $('checks').innerHTML = table(['Group', 'Check', 'Status', '#ms', 'Detail'], (a.checks || []).map(c =>
    `<tr><td>${esc(c.group)}</td><td>${esc(c.name)}</td><td><span class="st ${esc(c.status)}">${esc(c.status.toUpperCase())}</span></td>` +
    `<td class="num">${num(c.latency_ms)}</td><td class="muted" style="white-space:normal;min-width:240px">${esc(evidence(c))}</td></tr>`),
    'Press RUN CHECKS. Every feed, safety system and model is tested before the paper fleet may start.');
  const fl = s.fleet || {};
  const mon = fl.monitor || {}, cand = fl.candidates || {}, st = cand.last_stage_s || {};
  const secs = x => x == null ? '—' : `${num(x, 1)} s`;
  $('agents').innerHTML = kv('Last heartbeat', when(fl.stamp)) +
    kv('Position monitor', mon.independent ? 'own task (independent of the AI debate)' : (fl.stamp ? 'inside the poll loop' : '—')) +
    kv('Oldest held-position mark', secs(mon.oldest_mark_age_s)) + kv('Missed marks (no fresh quote)', mon.missed_marks ?? '—') +
    kv('Exits pending / unresolved', (mon.pending || []).join(', ') || 'none') +
    kv('New entries', cand.paused ? 'PAUSED (positions still monitored)' : 'on') + kv('Candidates queued', cand.queued ?? '—') +
    kv('Last candidate: queue · model · risk data · bar close → submit', [st.queue_wait_s, st.model_s, st.risk_data_s, st.bar_close_to_submit_s].map(secs).join(' · ')) +
    table(['Agent', 'State', 'Last event'],
    Object.entries(fl.agents || {}).map(([n, x]) => `<tr><td>${esc(n)}</td><td>${esc(x.state)}</td><td class="muted">${esc(when(x.last))}</td></tr>`),
    'No fleet heartbeat yet.');
  const r = s.risk || {};
  $('risk').innerHTML = kv('Starting paper capital', money(r.initial_nav)) + kv('Risk per trade', share(r.risk_fraction, 2)) +
    kv('Max shares per company (value)', share(r.position_cap, 0)) + kv('Daily loss limit', share(r.loss_limit, 1)) + kv('Peak drawdown limit', share(r.drawdown_limit, 0)) +
    kv('Entries per day', r.daily_cap) + kv('Open positions', r.open_cap) + kv('Per sector', r.sector_cap) + kv('Max share of bar volume', share(r.participation, 1)) +
    kv('Open risk cap (every open stop hit at once)', s.open_risk_cap ? share(s.open_risk_cap, 1) + ' of NAV' : 'off') +
    kv('Live order routing', s.live, 'dn');
  const ai = (a.checks || []).filter(c => ['Models', 'LLMs'].includes(c.group));
  $('ai').innerHTML = table(['System', 'Status', 'Evidence'], ai.map(c =>
    `<tr><td>${esc(c.name)}</td><td><span class="st ${esc(c.status)}">${esc(c.status.toUpperCase())}</span></td><td class="muted" style="white-space:normal">${esc(evidence(c))}</td></tr>`),
    'Run checks to test the local models.') + `<p class="note">${esc(s.model_mode || '')}. Models can veto a trade, never start one.</p>`;
  const cal = s.calendar || {}, d = s.device || {};
  $('device').innerHTML = kv('System', `${d.system || '?'} · Python ${d.python || '?'} · ${d.cpus || '?'} CPUs`) +
    kv('Last provider quote', when(s.last_quote)) + kv('Session (IST)', (cal.regular || []).join(' / ')) +
    kv('MIS square-off', (cal.mis_flat || '—') + ' IST') +
    `<details class="how"><summary>NSE trading holidays ${esc((cal.years || []).join(', '))}</summary><p>${esc((cal.holidays || []).join(' · '))}</p></details>`;
  return a.running;
}

/** Candle history: can the bot rank the market? (the fleet buys nothing new while too few stocks are up to date) */
function paintHistory(s) {
  if (!('history' in s)) {
    $('history').innerHTML = '<p class="note warn" style="margin:6px 0">CANDLE HISTORY · shown after the server restart (Terminal: ~/ZillersIndia/mac/zillers.sh restart)</p>';
    $('c-run').disabled = true;
    return;
  }
  const h = s.history || {}, b = s.backfill || {}, running = !!s.backfill_running;
  let text, tone = '';
  if (h.reason || !h.as_of) { text = `unknown: ${esc(h.reason || 'no exchange calendar')}`; tone = 'warn'; }
  else {
    const day = new Date(`${h.as_of}T12:00:00+05:30`).toLocaleDateString('en-IN', {day: 'numeric', month: 'short', timeZone: 'Asia/Kolkata'});
    text = `<b>${num(h.current)}</b> of the ${num(h.top)} most-traded stocks have daily candles up to ${esc(day)} (needs ${num(h.needed)}) · ` +
      (h.ok ? '<span class="up">new buys allowed</span>' : '<span class="dn">NEW BUYS PAUSED until enough are up to date</span>');
    if ((h.missing || []).length) text += ` · ${num(h.missing.length)} have no FYERS daily history`;
  }
  if (running) text += b.running && b.total ? ` · candle backfill running: ${num(b.done)} of ${num(b.total)} stocks` : ' · candle backfill starting…';
  else if (!h.ok && b.quota_deferred) text += ` · the last backfill stopped at the FYERS data limit: ${esc(b.quota_reason || 'try again later')}`;
  $('history').innerHTML = `<p class="note ${tone}" style="margin:6px 0">CANDLE HISTORY · ${text}</p>`;
  $('c-run').disabled = running;
  $('c-run').textContent = running ? 'BACKFILLING…' : 'BACKFILL CANDLES';
}

function paintProvider(p) {
  const st = p.status || {};
  $('provider').innerHTML = kv('Active', st.active ? `${st.label} · ${st.realtime ? 'real time' : 'may be delayed'}` : 'not checked yet (run checks)', st.realtime ? 'up' : 'warn') +
    (st.fallback_reason ? `<p class="note warn">Fell back to Yahoo: ${esc(st.fallback_reason)}</p>` : '') +
    `<div class="tools" style="margin:8px 0"><label class="muted">Use <select id="prov">${(p.choices || []).map(c =>
      `<option value="${esc(c.key)}"${c.key === p.choice ? ' selected' : ''}>${esc(c.key === 'AUTO' ? 'AUTO · first configured broker, else Yahoo' : c.label)}</option>`).join('')}</select></label>` +
    `<button class="btn sm" id="prov-save">SAVE</button></div>` +
    `<p class="note">Real-time data is free with your own FYERS, Angel One or Upstox account. Put the keys in <code>.env</code>; only the worker process reads them, never this page. See docs/ZILLERS_INDIA_DATA_PROVIDERS.md. The paper fleet only starts on a real-time provider.</p>`;
  $('prov-save').addEventListener('click', async () => {
    if (!Z.signedIn()) return Z.signIn();
    try { const r = await api('providers', {choice: $('prov').value}); toast(`Provider set to ${r.choice}. ${r.note}`); load(); }
    catch (e) { toast(e.message, false); }
  });
}

/** System -> Data providers (multi-provider plan): account states, allowances, smoke tests, routes, shadow agreement. */
const MD_TONE = {'Active': 'up', 'Shadow': '', 'Ready': '', 'Pending verification': 'warn', 'Throttled': 'warn',
  'Unavailable': 'dn', 'Display fallback': 'warn', 'Off': 'muted'};
const ROUTE_TEXT = {history: 'completed candles', scanner: 'broad snapshots', marks: 'open-position prices / stop triggers',
  books: 'order books for paper fills', stream: 'live feed (data worker)'};
function lanes(q) {
  return Object.entries((q || {}).lanes || {}).map(([lane, x]) => {
    const w = k => x[k] && x[k].limit ? `${num(x[k].used)}/${num(x[k].limit)} ${k}` : null;
    return `<b>${esc(lane)}</b> ${[w('minute'), w('hour'), w('day')].filter(Boolean).join(' · ')}` +
      (x.paused_s > 0 ? ` <span class="dn">paused ${num(x.paused_s, 0)} s</span>` : '') +
      (x.strikes ? ` · ${x.strikes} throttle${x.strikes > 1 ? 's' : ''} today` : '') +
      (x.provider_reported ? ` · provider says ${esc(JSON.stringify(x.provider_reported))}` : '');
  }).join('<br>') || '—';
}
function paintData(m) {
  if (!m) { $('md-accounts').innerHTML = '<p class="note warn">DATA PROVIDERS · shown after the server restart</p>'; return; }
  $('md-mode').value = m.mode;
  $('md-meta').textContent = (m.summary || (m.mode === 'multi' ? 'multi-provider' : 'single provider: everything from FYERS'))
    .replace(' -> ', ' → ').replace(/ -> /g, ' → ');
  const rows = (m.accounts || []).map(a => {
    const sm = a.smoke || {};
    const smoke = a.secondary
      ? `${sm.at ? `<span class="${sm.ok ? 'up' : 'dn'}">${sm.ok ? 'PASSED' : 'FAILED'}</span> ${esc(when(sm.at))}` : 'not run'}` +
        ` <button class="btn sm" data-md-smoke="${a.name}"${m.smoke_running ? ' disabled' : ''}>TEST</button>` +
        (sm.checks ? `<details class="how"><summary>checks</summary><p>${sm.checks.map(c => `${esc(c.status.toUpperCase())} ${esc(c.name)}: ${esc(c.detail)}`).join('<br>')}</p></details>` : '')
      : '—';
    const routes = a.secondary
      ? (a.supported || m.routes || []).map(r => `<label class="muted" title="${esc(ROUTE_TEXT[r] || r)}">${esc(r)} <select data-md-route="${a.name}|${r}">` +
          (m.states || []).map(st => `<option value="${st}"${(a.routes || {})[r] === st ? ' selected' : ''}>${st}</option>`).join('') + '</select></label>').join(' ') +
        `<br><span class="muted">sessions compared with FYERS: ${num(a.shadow_sessions)} · any route may go straight to active once TEST passed</span>`
      : a.name === 'YAHOO'
        ? `<label><input type="checkbox" id="md-yahoo"${a.state !== 'Off' ? ' checked' : ''}> automated use</label> ` +
          `<label><input type="checkbox" id="md-yahoo-ok"${a.permission_verified ? ' checked' : ''}> permission verified</label>`
        : 'backup for every route';
    const fy = a.fyers ? `<b>data</b> ${num(a.fyers.used)}/${num(a.fyers.cap)} today · ${num(a.fyers.per_minute)}/min` +
      (a.fyers.strikes ? ` · ${a.fyers.strikes} throttles` : '') + (a.fyers.wait > 1 ? ` · next slot in ${num(a.fyers.wait, 0)} s` : '') +
      (Object.keys(a.fyers.endpoints || {}).length ? `<br>by endpoint: ${Object.entries(a.fyers.endpoints).map(([k, v]) => `${esc(k)} ${num(v)}`).join(' · ')}` : '') : '';
    const health = (a.quota || {}).health || {};
    return `<tr><td><b>${esc(a.label)}</b></td><td><span class="${MD_TONE[a.state] || ''}">${esc(a.state)}</span>` +
      `<div class="muted" style="white-space:normal;min-width:180px">${esc((a.why || '').replace(/ -> /g, ' → '))}</div></td>` +
      `<td>${a.configured == null ? '<span class="muted">unknown (run checks)</span>' : a.configured ? 'in .env' : '<span class="warn">missing</span>'}</td>` +
      `<td style="white-space:normal">${smoke}</td><td style="white-space:normal">${routes}</td>` +
      `<td class="muted" style="white-space:normal;min-width:200px">${fy || lanes(a.quota)}` +
      `${health.last_ok_at ? `<br>last OK ${esc(when(health.last_ok_at))}` : ''}${a.problem ? (a.problem.recovered
        ? `<br><span class="muted">earlier problem, recovered: ${esc(a.problem.text)} · ${esc(when(a.problem.at))}</span>`
        : `<br><span class="${a.problem.kind === 'throttled' ? 'warn' : 'dn'}">problem now: ${esc(a.problem.text)} · ${esc(when(a.problem.at))}</span>`)
        : health.last_error_kind ? `<br>last problem: ${esc(health.last_error_kind)} ${esc(when(health.last_error_at))}` : ''}</td></tr>`;
  });
  $('md-accounts').innerHTML = table(['Account', 'Status', 'Keys', 'Read-only smoke test', 'Routes (off / shadow / active)', 'App allowance (app counter)'], rows) +
    `<p class="note">Keys stay in <code>.env</code> (UPSTOX_ANALYTICS_TOKEN; ANGEL_API_KEY, ANGEL_CLIENT_CODE, ANGEL_PIN, ANGEL_TOTP_SECRET; Dhan only with its paid Data API); only worker processes read them. ` +
    `A route goes to shadow or active once its provider's smoke test passes (no shadow wait). Upstox has no live-feed route here: Angel One streams prices. ` +
    `Shadow observations are compared, never traded on. Yahoo is never order-book evidence and is not used by the multi-provider router.</p>`;
  const df = m.datafeed || {}, sh = m.agreement || {};
  const streams = Object.entries(df.streams || {}).map(([p, x]) => `${esc(p)}: ${x.connected ? '<span class="up">connected</span>' : '<span class="warn">not connected</span>'} · ` +
    `${num(x.subscribed_now)} subscribed · ${num(x.messages)} messages · last ${esc(when(x.last_message))} · recovering ${num(x.recovering)} · clock ${esc(x.clock_basis || 'deciding')}` +
    (x.fatal ? ` · <span class="dn">${esc(x.fatal)}</span>` : x.last_error ? ` · last problem: ${esc(x.last_error)}` : '')).join('<br>');
  const pairs = (sh.pairs || []).map(g => `<tr><td>${esc(g.a)} vs ${esc(g.b)}</td><td>${esc(g.field)}</td><td class="num">${num(g.matched)}</td>` +
    `<td class="num">${g.agree_share == null ? '—' : pct(g.agree_share, 1)}</td><td class="num">${g.median_ticks == null ? '—' : num(g.median_ticks, 1)}</td>` +
    `<td class="num">${g.p95_ticks == null ? '—' : num(g.p95_ticks, 1)}</td><td class="num">${num(g.not_comparable)}</td>` +
    `<td class="muted">${esc(Object.entries(g.reasons || {}).sort((a, b) => b[1] - a[1]).slice(0, 1).map(([k, v]) => `${k} (${v})`).join(''))}</td></tr>`);
  const st = m.store || {};
  $('md-shadow').innerHTML = (df.stamp ? `<div class="kv"><span>Data worker</span><b>${df.session_open ? 'session open' : 'waiting for the session'} · heartbeat ${esc(when(df.stamp))}` +
      `${streams ? `<br>${streams}` : ''}</b></div>` : kv('Data worker', 'not running (starts when a live-feed route is switched on in multi-provider mode)')) +
    kv('Observation store', st.observations != null ? `${num(st.observations)} observations · ${num(st.pinned)} cited by fills · ${num(st.comparisons)} comparisons` : st.error || '—') +
    kv('Entries suspended (providers disagree)', (sh.suspended || []).map(x => x.instrument_id.split(':').pop()).join(', ') || 'none') +
    table(['Shadow pair (last 24 h)', 'Field', '#Matched', '#Agree', '#Median ticks', '#p95 ticks', '#Not comparable', 'Main reason'], pairs,
      'No shadow comparisons yet: switch a provider route to shadow in multi-provider mode.');
}

function paintUniverse(u) {
  const b = u.backfill || {};
  const oldFyersPass = b.total && b.provider === 'FYERS' && b.failed && !b.request_policy;
  const progress = b.total ? `${oldFyersPass ? 'previous run, before request pacing · ' : ''}${b.running ? 'running · ' : ''}${num(b.done)} done · ${num(b.skipped)} already current · ${num(b.failed)} failed` +
    (b.quota_deferred ? ` · ${num(b.deferred)} deferred to the next FYERS allowance window` : '') + ` of ${num(b.total)} (${b.provider || '—'})` +
    (b.nse ? ` · ${num(b.nse)} brought up to date from NSE's bhavcopy (no FYERS requests)` : '') : 'not run';
  $('universe').innerHTML = kv('Stocks', u.size ? `${num(u.size)} of ${num(u.target)}` : 'not built yet') + kv('As of session', u.as_of || '—') +
    kv('Smallest median turnover included', money(u.min_turnover_included)) + kv('Excluded (with reasons)', num(u.excluded_count)) + kv('Zerodha leverage', u.leverage ? `${u.leverage.status} · checked ${(u.leverage.checked_at || '—').slice(0, 16).replace('T', ' ')} IST · source zerodha.com margin calculator` : '—') +
    kv('Backfill', progress) +
    (b.errors && b.errors.length ? `<details class="how"><summary>Backfill errors (${b.errors.length})</summary><p>${esc(b.errors.join(' · '))}</p></details>` : '') +
    kv('Intraday 15m history', (u.intraday || {}).total ? `${u.intraday.running ? 'running · ' : ''}${num(u.intraday.done)} of ${num(u.intraday.total)} stocks · ` +
      `${num(u.intraday.bars)} new bars since ${u.intraday.since || '—'} · ${num(u.intraday.failed)} failed (${u.intraday.provider || '—'})` : 'not run (needs a broker: refresh runs it nightly)') +
    `<p class="note">Built from NSE's own daily bhavcopy (last 20 sessions): EQ stocks priced ≥ ₹20, ETFs and trade-to-trade series excluded, ranked by median turnover. It refreshes after 18:00 IST each session day; with a broker connected, the top 100 also keep a year of 15-minute bars for intraday strategies.</p>`;
  $('u-run').disabled = !!u.running;
  $('u-run').textContent = u.running ? 'RUNNING…' : 'REFRESH + BACKFILL';
}

/** The key-number row above the tabs: is it trading, are the checks good, how much data is left, are the sources up. */
function paintKpis(s, u, m) {
  const st = Z.status || {}, acc = Object.fromEntries(((m || {}).accounts || []).map(a => [a.name, a]));
  const fy = (acc.FYERS || {}).fyers || {}, h = s.history || {}, verdict = (s.startup || {}).verdict || 'not run';
  const left = fy.cap != null ? fy.cap - (fy.used || 0) : null;
  const said = /^NOT on board/.test(verdict) ? 'NOT READY' : /^Paper trading ready, with/.test(verdict) ? 'READY · WARNINGS'
    : /^Paper trading ready/.test(verdict) ? 'READY' : verdict.replace(/\.$/, '');
  const tone = x => ({Active: 'up', Ready: '', Shadow: '', Throttled: 'warn', Unavailable: 'dn'}[x] ?? 'warn');
  Z.kpis($('kpis'), [
    ['Paper fleet', st.halted ? 'HALTED' : st.running ? 'RUNNING' : 'STOPPED', st.halted ? 'dn' : st.running ? 'up' : 'warn'],
    ['Checks', said, /^NOT |fail|interrupt/i.test(verdict) ? 'dn' : said === 'READY' ? 'up' : 'warn', verdict + checkedAt(s.startup || {})],
    ['Daily candles', h.top ? `${num(h.current)} / ${num(h.top)}` : '—', h.ok ? 'up' : 'dn', 'most-traded stocks up to the last close (needs ' + num(h.needed) + ')'],
    ['FYERS data left', left == null ? '—' : `${num(left)} of ${num(fy.cap)}`, left == null ? '' : left < 500 ? 'dn' : left < 1500 ? 'warn' : 'up'],
    ['Upstox', (acc.UPSTOX || {}).state || 'not set up', tone((acc.UPSTOX || {}).state), (acc.UPSTOX || {}).why],
    ['Angel One', (acc.ANGEL || {}).state || 'not set up', tone((acc.ANGEL || {}).state), (acc.ANGEL || {}).why],
    ['Universe', u && u.size ? `${num(u.size)} stocks` : '—', u && u.running ? 'warn' : '', u && u.as_of ? `built from the session of ${u.as_of}` : ''],
  ]);
}

async function load() {
  try {
    const [s, p, u, m] = await Promise.all([api('system'), api('providers'), api('universe?limit=0'), api('market-data').catch(() => null)]);
    const running = paintChecks(s); paintHistory(s); paintProvider(p); paintUniverse(u); paintData(m);
    paintKpis(s, u, m);
    return running || u.running || (m && m.smoke_running);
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
$('c-run').addEventListener('click', async () => {
  if (!Z.signedIn()) return Z.signIn();
  try { const r = await api('universe', {candles: true}); toast(r.note); load(); } catch (e) { toast(e.message, false); }
});
$('u-run').addEventListener('click', async () => {
  if (!Z.signedIn()) return Z.signIn();
  try { const r = await api('universe', {}); toast(r.note); load(); } catch (e) { toast(e.message, false); }
});
async function mdChange(body) {
  if (!Z.signedIn()) return Z.signIn();
  try { const r = await api('market-data', body); toast(r.note || 'Saved'); load(); } catch (e) { toast(e.message, false); load(); }
}
$('md-mode-save').addEventListener('click', () => mdChange({mode: $('md-mode').value}));
$('md-panel').addEventListener('change', e => {
  const t = e.target;
  if (t.dataset.mdRoute) { const [provider, route] = t.dataset.mdRoute.split('|'); mdChange({provider, route, state: t.value}); }
  else if (t.id === 'md-yahoo' || t.id === 'md-yahoo-ok') mdChange({yahoo_automated: $('md-yahoo').checked, yahoo_permission_verified: $('md-yahoo-ok').checked});
});
$('md-panel').addEventListener('click', async e => {
  const b = e.target.closest('[data-md-smoke]');
  if (!b) return;
  if (!Z.signedIn()) return Z.signIn();
  try { const r = await api('market-data/smoke', {provider: b.dataset.mdSmoke}); toast(r.note); load(); } catch (err) { toast(err.message, false); }
});
Z.on(() => load());
let fast = false;
(async function loop() { fast = await load(); setTimeout(loop, fast ? 3000 : 15000); })();
})();
