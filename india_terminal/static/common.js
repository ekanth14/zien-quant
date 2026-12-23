/* ZILLERS India: shared header, formatting, sign-in and API helpers for every page.
   The header is built here so the eight pages stay identical: brand, nav, NSE session + countdown,
   data provider (LIVE broker or DELAYED Yahoo), paper mode, halt state, IST clock, rupee units, HALT, sign in. */
'use strict';
const Z = (() => {
  const $ = id => document.getElementById(id);
  const PAGES = [['/', 'DESK'], ['/practice', 'PRACTICE'], ['/live', 'LIVE'], ['/markets', 'MARKETS'], ['/sectors', 'SECTORS'], ['/scanner', 'SCANNER'], ['/flow', 'FLOW'], ['/quant', 'QUANT'], ['/lab', 'LAB'],
                 ['/swing', 'SWING'], ['/bots', 'BOTS'], ['/pnl', 'P&L'], ['/system', 'SYSTEM']];
  const path = location.pathname.replace(/\/$/, '') || '/';
  const state = {status: null, compact: true, listeners: []};
  try { state.compact = localStorage.getItem('india.units') !== 'full'; } catch { /* private mode */ }

  // ---------------------------------------------------------------- formatting (Indian grouping, lakh / crore)
  const nf = new Intl.NumberFormat('en-IN', {maximumFractionDigits: 2});
  const num = (n, d) => n == null || !Number.isFinite(Number(n)) ? '—'
    : d == null ? nf.format(n) : Number(n).toLocaleString('en-IN', {minimumFractionDigits: d, maximumFractionDigits: d});
  const share = (n, d = 1) => n == null || !Number.isFinite(Number(n)) ? '—' : (n * 100).toFixed(d) + '%';   // levels, limits: no sign
  const pct = (n, d = 2) => n == null || !Number.isFinite(Number(n)) ? '—' : (n > 0 ? '+' : '') + (n * 100).toFixed(d) + '%';
  function money(n) {
    if (n == null || !Number.isFinite(Number(n))) return '—';
    const a = Math.abs(n);
    if (state.compact && a >= 1e7) return '₹' + num(n / 1e7) + ' Cr';
    if (state.compact && a >= 1e5) return '₹' + num(n / 1e5) + ' L';
    return '₹' + num(n);
  }
  const when = t => t ? new Date(t * 1000).toLocaleString('en-IN', {timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short',
    hour: '2-digit', minute: '2-digit', hour12: false}) + ' IST' : '—';
  const esc = s => String(s ?? '—').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const cls = n => n == null ? '' : n >= 0 ? 'up' : 'dn';
  const stockLink = s => `<a href="/?symbol=${encodeURIComponent(s)}">${esc(s)}</a>`;
  const kv = (k, v, c = '') => `<div class="kv"><span>${esc(k)}</span><b class="${c}">${esc(v)}</b></div>`;
  function table(head, rows, empty = 'Nothing yet.', scroll = false) {
    if (!rows.length) return `<p class="muted">${esc(empty)}</p>`;
    return `<div class="tbl-wrap${scroll ? ' scroll' : ''}"><table class="tbl"><thead><tr>` + head.map(h => {
      const n = h.startsWith('#'); return `<th class="${n ? 'num' : ''}">${esc(n ? h.slice(1) : h)}</th>`;
    }).join('') + '</tr></thead><tbody>' + rows.join('') + '</tbody></table></div>';
  }

  // A text that starts like a formula gets an apostrophe, so that a spreadsheet shows it and does not run it.
  const cell = v => v == null ? '' : typeof v === 'number' ? v : `"${String(v).replace(/^[=+\-@\t\r]/, "'$&").replace(/"/g, '""')}"`;
  function saveCsv(name, rows) {
    if (!rows.length) return toast('Nothing to save yet', false);
    const keys = Object.keys(rows[0]), text = [keys.join(','), ...rows.map(x => keys.map(k => cell(x[k])).join(','))].join('\r\n');
    const link = Object.assign(document.createElement('a'), {href: URL.createObjectURL(new Blob(['\ufeff' + text], {type: 'text/csv'})), download: `zillers-${name}.csv`});
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }

  // ---------------------------------------------------------------- API
  async function api(route, body) {
    const res = await fetch('/api/' + route, body === undefined ? {} :
      {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
    return data;
  }

  let toastTimer = null;
  function toast(msg, ok = true) {
    let t = $('toast');
    if (!t) { t = document.createElement('div'); t.id = 'toast'; t.className = 'toast'; t.setAttribute('role', 'status'); document.body.append(t); }
    t.textContent = msg; t.className = 'toast show ' + (ok ? 'ok' : 'bad');
    clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.className = 'toast'; }, 8000);
  }

  // ---------------------------------------------------------------- header
  function header(sub) {
    const strip = $('strip');
    strip.innerHTML =
      `<a class="brand" href="/" title="ZILLERS India"><img class="logo" src="/assets/z-emblem-large.png" alt="ZILLERS" width="34" height="26">` +
      `<span class="word">ZILLERS</span><span class="sub">INDIA · ${esc(sub)}</span><i id="live-dot" class="dot"></i><span id="live-label">NSE</span></a>` +
      `<nav class="nav">${PAGES.map(([h, n]) => `<a href="${h}"${h === path ? ' class="on" aria-current="page"' : ''}>${esc(n)}</a>`).join('')}</nav>` +
      `<span class="chips" id="chips"></span>` +
      `<span class="strip-right"><span id="clock" class="muted"></span>` +
      `<span class="seg" title="Rupee display"><button data-u="compact">₹ L/Cr</button><button data-u="full">₹ full</button></span>` +
      `<a id="gov" class="gov" href="/system" title="Paper fleet and halt latch">…</a>` +
      `<button id="halt-btn" class="btn kill" title="Engage the durable halt latch: stops the paper fleet">■ HALT</button>` +
      `<button id="signin" class="btn">SIGN IN</button></span>`;
    strip.querySelectorAll('[data-u]').forEach(b => b.addEventListener('click', () => {
      state.compact = b.dataset.u === 'compact';
      try { localStorage.setItem('india.units', state.compact ? 'compact' : 'full'); } catch { /* ignore */ }
      paintUnits(); state.listeners.forEach(fn => fn('units'));
    }));
    paintUnits();
    $('signin').addEventListener('click', async () => {
      if (state.status && state.status.authenticated) {
        try { await api('logout', {}); } catch { /* ignore */ }
        await refresh(); state.listeners.forEach(fn => fn('auth'));
      } else signIn();
    });
    $('halt-btn').addEventListener('click', async () => {
      if (!(state.status && state.status.authenticated)) return signIn();
      if (!confirm('Engage the halt? The paper fleet stops; releasing it needs the administrator password.')) return;
      try { await api('control', {action: 'halt'}); toast('Halt engaged'); await refresh(); } catch (e) { toast(e.message, false); }
    });
    loginDialog();
    tick(); setInterval(tick, 1000);
    refresh(); setInterval(() => { if (!document.hidden) refresh(); }, 15000);
    document.title = `${sub} · ZILLERS India`;
  }
  function paintUnits() {
    document.querySelectorAll('[data-u]').forEach(b => b.classList.toggle('on', (b.dataset.u === 'compact') === state.compact));
  }
  function tick() {
    const c = $('clock'); if (!c) return;
    let txt = new Date().toLocaleTimeString('en-GB', {timeZone: 'Asia/Kolkata'}) + ' IST';
    const ev = state.status && state.status.next_event;
    if (ev) {
      const mins = Math.ceil((ev.at - Date.now() / 1000) / 60), h = Math.floor(mins / 60);
      if (mins > 0) txt += ` · ${ev.label.toLowerCase()} in ${h ? h + 'h ' : ''}${mins % 60}m`;
    }
    c.textContent = txt;
  }
  async function refresh() {
    try {
      const [s, p] = await Promise.all([api('status'), api('providers').catch(() => ({}))]);
      state.status = s; state.provider = p;
      const open = s.session.status === 'Open';
      $('live-dot').className = 'dot' + (open ? '' : ' off');
      $('live-label').textContent = 'NSE ' + s.session.status.toUpperCase();
      const st = (p && p.status) || {};
      const prov = st.active ? `${st.realtime ? 'LIVE' : 'DELAYED'} · ${st.active}` : 'DATA · not checked';
      $('chips').innerHTML =
        `<span class="chip" title="${esc(st.fallback_reason || st.label || 'Run system checks to verify the data provider')}">` +
        `<b class="${st.realtime ? 'up' : ''}">${esc(prov)}</b></span>` +
        (s.viewer ? `<span class="chip" title="You can look at everything. Changing anything needs the administrator.">VIEWING AS <b>${esc(s.viewer)}</b></span>` : '') +
        (s.running && !(Date.now() / 1000 - s.beat < 300) ? `<span class="chip" title="The paper bots are switched on, but have given no sign of life for five minutes. ` +
          `Press START ALL on the System page.">${esc(s.mode)} <b class="dn">NOT RUNNING</b></span>` : `<span class="chip">${esc(s.mode)} <b>${s.running ? 'RUNNING' : 'STOPPED'}</b></span>`);
      const g = $('gov');
      g.textContent = s.halted ? 'HALTED' : 'HALT RELEASED';
      g.className = 'gov ' + (s.halted ? 'halt' : 'ok');
      $('halt-btn').classList.toggle('engaged', !!s.halted);
      $('signin').textContent = s.authenticated ? 'SIGN OUT' : 'SIGN IN';
      tick();
    } catch (e) {
      $('live-label').textContent = 'OFFLINE';
      $('live-dot').className = 'dot off';
    }
  }

  // ---------------------------------------------------------------- sign in (local administrator password)
  function loginDialog() {
    if ($('dlg-login')) return;
    document.body.insertAdjacentHTML('beforeend',
      `<dialog id="dlg-login"><form method="dialog" id="f-login"><h3>Administrator sign-in</h3>` +
      `<label>Password <input type="password" id="li-pass" autocomplete="current-password" required></label>` +
      `<label><input type="checkbox" id="li-today"> Keep me signed in until 30 minutes after today's close</label>` +
      `<p class="muted" style="font-size:11px">First use? Create the local administrator with <code>python -m india_terminal setup</code>.</p>` +
      `<p class="err" id="li-err"></p><div class="row"><button type="button" class="btn" id="li-cancel">Cancel</button>` +
      `<button class="btn primary">Sign in</button></div></form></dialog>`);
    $('li-cancel').addEventListener('click', () => $('dlg-login').close());
    $('f-login').addEventListener('submit', async e => {
      e.preventDefault();
      try {
        await api('login', {password: $('li-pass').value, today: $('li-today').checked});
        $('li-pass').value = ''; $('dlg-login').close();
        await refresh(); state.listeners.forEach(fn => fn('auth'));
      } catch (err) { $('li-err').textContent = err.message; }
    });
  }
  function signIn() { $('li-err').textContent = ''; $('dlg-login').showModal(); }
  const signedIn = () => !!(state.status && state.status.authenticated);
  const maySee = () => signedIn() || !!(state.status && state.status.viewer);        // viewers read, only the administrator changes
  const on = fn => state.listeners.push(fn);

  return {$, path, num, pct, share, money, when, esc, cls, stockLink, kv, table, api, toast, saveCsv, header, signIn, signedIn, maySee, on, refresh,
          get status() { return state.status; }, get provider() { return state.provider; }};
})();
