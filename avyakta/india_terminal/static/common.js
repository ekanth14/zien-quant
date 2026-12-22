/* Avyakta: shared header, formatting, sign-in and API helpers for every page.
   The header is built here so the eight pages stay identical: brand, nav, NSE session + countdown,
   data provider (LIVE broker or DELAYED Yahoo), paper mode, halt state, IST clock, rupee units, HALT, sign in. */
'use strict';
const Z = (() => {
  const $ = id => document.getElementById(id);
  const PAGES = [['/', 'DESK'], ['/live', 'LIVE'], ['/markets', 'MARKETS'], ['/scanner', 'SCANNER'], ['/flow', 'FLOW'], ['/lab', 'LAB'],
                 ['/bots', 'BOTS'], ['/pnl', 'P&L'], ['/system', 'SYSTEM']];
  const path = location.pathname.replace(/\/$/, '') || '/';
  const state = {status: null, compact: true, listeners: []};
  try { state.compact = localStorage.getItem('india.units') !== 'full'; } catch { /* private mode */ }

  // ---------------------------------------------------------------- formatting (Indian grouping, lakh / crore)
  const nf = new Intl.NumberFormat('en-IN', {maximumFractionDigits: 2});
  const num = (n, d) => n == null || !Number.isFinite(Number(n)) ? '—'
    : d == null ? nf.format(n) : Number(n).toLocaleString('en-IN', {minimumFractionDigits: d, maximumFractionDigits: d});
  const share = (n, d = 1) => n == null || !Number.isFinite(Number(n)) ? '—' : (n * 100).toFixed(d) + '%';   // levels, limits: no sign
  const pct = (n, d = 2) => n == null || !Number.isFinite(Number(n)) ? '—' : (n > 0 ? '+' : '') + (n * 100).toFixed(d) + '%';
  const nf2 = new Intl.NumberFormat('en-IN', {minimumFractionDigits: 2, maximumFractionDigits: 2});
  function rupees(n) {                                       // whole, or two decimals (1,226 · 4,267.30), never one
    const r = Math.sign(n) * Math.round(Math.abs(n) * 100) / 100 || 0;
    return Number.isInteger(r) ? nf.format(r) : nf2.format(r);
  }
  function money(n) {
    if (n == null || !Number.isFinite(Number(n))) return '—';
    const a = Math.abs(n);
    if (state.compact && a >= 1e7) return '₹' + rupees(n / 1e7) + ' Cr';
    if (state.compact && a >= 1e5) return '₹' + rupees(n / 1e5) + ' L';
    return '₹' + rupees(n);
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
      `<a class="brand" href="/" title="Avyakta"><img class="logo" src="/assets/z-emblem-large.png" alt="Avyakta" width="34" height="26">` +
      `<span class="word">AVYAKTA</span><span class="sub">INDIA · ${esc(sub)}</span><i id="live-dot" class="dot"></i><span id="live-label">NSE</span></a>` +
      `<nav class="nav">${PAGES.map(([h, n]) => `<a href="${h}"${h === path ? ' class="on" aria-current="page"' : ''}>${esc(n)}</a>`).join('')}</nav>` +
      `<span class="chips" id="chips"></span>` +
      `<span class="strip-right"><span id="clock" class="muted"></span>` +
      `<span class="seg" title="Rupee display"><button data-u="compact">₹ L/Cr</button><button data-u="full">₹ full</button></span>` +
      `<a id="gov" class="gov" href="/system" title="Paper fleet and halt latch">…</a>` +
      `<button id="halt-btn" class="btn kill" title="Engage the durable halt latch: stops the paper fleet">■ HALT</button>` +
      `<button id="signin" class="btn">SIGN IN</button>` +
      `<button id="calc-btn" class="btn calc-btn" title="Calculator" aria-haspopup="dialog" aria-expanded="false">` +
      `<svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><rect x="2.5" y="1.5" width="11" height="13" rx="1.5" fill="none" stroke="currentColor"/>` +
      `<rect x="4.5" y="3.5" width="7" height="3" fill="currentColor" opacity=".55"/><circle cx="5.5" cy="9" r=".9" fill="currentColor"/><circle cx="8" cy="9" r=".9" fill="currentColor"/>` +
      `<circle cx="10.5" cy="9" r=".9" fill="currentColor"/><circle cx="5.5" cy="12" r=".9" fill="currentColor"/><circle cx="8" cy="12" r=".9" fill="currentColor"/>` +
      `<circle cx="10.5" cy="12" r=".9" fill="currentColor"/></svg> CALC</button></span>`;
    strip.querySelectorAll('[data-u]').forEach(b => b.addEventListener('click', () => {
      state.compact = b.dataset.u === 'compact';
      try { localStorage.setItem('india.units', state.compact ? 'compact' : 'full'); } catch { /* ignore */ }
      paintUnits(); state.listeners.forEach(fn => fn('units'));
    }));
    paintUnits();
    fitHeader(strip);
    $('calc-btn').addEventListener('click', () => calculator().toggle());
    $('signin').addEventListener('click', async () => {
      if (!signedIn()) return signIn();
      try { await api('logout', {}); } catch (e) { return toast(e.message, false); }
      // Nothing private may stay on the page, so it starts afresh. (The Desk shows nothing private and keeps its replay.)
      if (path === '/') await refresh(); else location.reload();
    });
    $('halt-btn').addEventListener('click', async () => {
      if (!(state.status && state.status.authenticated)) return signIn();
      if (!confirm('Engage the halt? The paper fleet stops; releasing it needs the administrator password.')) return;
      try { await api('control', {action: 'halt'}); toast('Halt engaged'); await refresh(); } catch (e) { toast(e.message, false); }
    });
    loginDialog();
    tick(); setInterval(tick, 1000);
    refresh(); setInterval(() => { if (!document.hidden) refresh(); }, 15000);
    document.title = `${sub} · Avyakta`;
  }
  /** Tell the page how tall the sticky header is (0 on a phone, where it scrolls away), so the page tabs and the calculator
      sit below it. On a phone the menu is wider than the screen: bring this page's own entry into view and fade the edge
      that has more. */
  function fitHeader(strip) {
    const nav = strip.querySelector('.nav'), here = nav.querySelector('a.on');
    const fit = () => {
      const sticky = getComputedStyle(strip).position === 'sticky', end = nav.scrollWidth - nav.clientWidth;
      document.documentElement.style.setProperty('--strip-h', (sticky ? strip.offsetHeight : 0) + 'px');
      nav.classList.toggle('more-l', nav.scrollLeft > 4);
      nav.classList.toggle('more-r', nav.scrollLeft < end - 4);
    };
    if (here) {
      const a = here.getBoundingClientRect(), b = nav.getBoundingClientRect();
      nav.scrollLeft += a.left - b.left - (b.width - a.width) / 2;
    }
    nav.addEventListener('scroll', fit, {passive: true});
    new ResizeObserver(fit).observe(strip);
    fit();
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
    let ended = false;
    try {
      const [s, p] = await Promise.all([api('status'), api('providers').catch(() => ({}))]);
      ended = signedIn() && !s.authenticated;               // signed out, or the sign-in ran out (16:00)
      state.status = s; state.provider = p;
      const open = s.session.status === 'Open';
      $('live-dot').className = 'dot' + (open ? '' : ' off');
      $('live-label').textContent = 'NSE ' + s.session.status.toUpperCase();
      const st = (p && p.status) || {};
      const prov = st.active ? `${st.realtime ? 'LIVE' : 'DELAYED'} · ${st.active}` : 'DATA · not checked';
      $('chips').innerHTML =
        `<span class="chip" title="${esc(st.fallback_reason || st.label || 'Run system checks to verify the data provider')}">` +
        `<b class="${st.realtime ? 'up' : ''}">${esc(prov)}</b></span>` +
        `<span class="chip">${esc(s.mode)} <b>${s.running ? 'RUNNING' : 'STOPPED'}</b></span>` +
        (s.viewer && !s.authenticated ? `<span class="chip" title="Read-only invite: controls need the administrator">VIEWER <b>${esc(s.viewer)}</b></span>` : '');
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
    if (ended) state.listeners.forEach(fn => fn('auth'));
  }

  // ---------------------------------------------------------------- calculator (top-right CALC button)
  // A plain calculator: + − × ÷, percent (200 + 10% = 220, 10% × 500 = 50), 00 for lakhs, ⌫, C. Typed keys work while it is
  // open and no other field has the focus. The expression is parsed here (never eval), so nothing typed can run as code.
  function calcEval(src) {
    const s = String(src).replace(/×/g, '*').replace(/÷/g, '/').replace(/[−–]/g, '-').replace(/[,\s]/g, '');
    if (!s || !/^[0-9.+\-*/%]+$/.test(s)) throw new Error('Not a calculation');
    let i = 0;
    const number = () => {
      let sign = 1;
      while (s[i] === '+' || s[i] === '-') { if (s[i] === '-') sign = -sign; i++; }
      const m = /^(\d+\.?\d*|\.\d+)/.exec(s.slice(i));
      if (!m) throw new Error('Incomplete');
      i += m[0].length;
      const pct = s[i] === '%';
      if (pct) i++;
      return {v: sign * parseFloat(m[0]), pct};
    };
    const term = () => {
      const first = number();
      let v = first.pct ? first.v / 100 : first.v, n = 1;
      while (s[i] === '*' || s[i] === '/') {
        const op = s[i++], f = number(), fv = f.pct ? f.v / 100 : f.v;
        v = op === '*' ? v * fv : v / fv; n++;
      }
      return {v, percentOf: n === 1 && first.pct ? first.v : null};
    };
    let acc = term().v;
    while (i < s.length) {
      const op = s[i++];
      if (op !== '+' && op !== '-') throw new Error('Incomplete');
      const t = term(), tv = t.percentOf != null ? acc * t.percentOf / 100 : t.v;   // 200 + 10% = 220
      acc = op === '+' ? acc + tv : acc - tv;
    }
    if (!Number.isFinite(acc)) throw new Error('Cannot divide by zero');
    return Number(acc.toPrecision(12));
  }
  const calcFmt = v => v.toLocaleString('en-IN', {maximumFractionDigits: 8});
  let calcUi = null;
  function calculator() {
    if (calcUi) return calcUi;
    const keys = ['C', '⌫', '%', '÷', '7', '8', '9', '×', '4', '5', '6', '−', '1', '2', '3', '+', '00', '0', '.', '='];
    document.body.insertAdjacentHTML('beforeend',
      `<div id="calc" class="calc" role="dialog" aria-label="Calculator" hidden><div class="calc-head"><b>CALCULATOR</b>` +
      `<button type="button" class="calc-x" id="calc-x" aria-label="Close calculator">×</button></div>` +
      `<div class="calc-screen"><div class="calc-expr" id="calc-expr">&nbsp;</div><div class="calc-out" id="calc-out" title="Click to copy">0</div></div>` +
      `<div class="calc-keys">${keys.map(k => `<button type="button" data-k="${k}" class="${k === '=' ? 'eq' : /[÷×−+%]/.test(k) ? 'op' : /^[C⌫]$/.test(k) ? 'fn' : ''}">${k}</button>`).join('')}</div></div>`);
    const box = $('calc'), exprEl = $('calc-expr'), outEl = $('calc-out');
    let expr = '', done = false;
    const ops = '+−×÷';
    const show = () => {
      exprEl.textContent = expr || '\u00a0';
      if (done) return;
      try { outEl.textContent = expr ? calcFmt(calcEval(expr)) : '0'; outEl.classList.remove('err'); }
      catch { outEl.textContent = expr ? outEl.textContent : '0'; }
    };
    const press = k => {
      const last = expr.slice(-1);
      if (k === 'C') { expr = ''; done = false; outEl.textContent = '0'; }
      else if (k === '⌫') { expr = done ? '' : expr.slice(0, -1); done = false; }
      else if (k === '=') {
        if (!expr) return;
        try {
          const v = calcEval(expr);
          exprEl.textContent = expr + ' ='; outEl.textContent = calcFmt(v); outEl.classList.remove('err');
          expr = String(v).replace('-', '−'); done = true;
        } catch (err) { outEl.textContent = err.message; outEl.classList.add('err'); }
        return;
      } else if (ops.includes(k)) {
        done = false;
        if (!expr) { if (k === '−') expr = '−'; }
        else if (ops.includes(last)) expr = expr.length === 1 ? (k === '−' ? '−' : '') : expr.slice(0, -1) + k;
        else if (last !== '.') expr += k;
      } else if (k === '%') { if (/[0-9]/.test(last)) { expr += '%'; done = false; } }
      else if (k === '.') {
        if (done) { expr = ''; done = false; }
        const current = expr.split(/[+−×÷]/).pop();
        if (!current.includes('.') && !current.includes('%')) expr += (current === '' ? '0.' : '.');
      } else {                                                  // digits and 00
        if (done) { expr = ''; done = false; }
        if (last === '%') return;
        expr += (k === '00' && !/[0-9]/.test(last)) ? '0' : k;
      }
      show();
    };
    box.addEventListener('click', e => { const b = e.target.closest('[data-k]'); if (b) press(b.dataset.k); });
    outEl.addEventListener('click', async () => {
      try { await navigator.clipboard.writeText(outEl.textContent.replace(/,/g, '')); toast('Copied ' + outEl.textContent); } catch { /* no clipboard */ }
    });
    const KEYMAP = {'*': '×', 'x': '×', 'X': '×', '/': '÷', '-': '−', '+': '+', 'Enter': '=', '=': '=', 'Backspace': '⌫',
                    'Delete': 'C', 'c': 'C', 'C': 'C', '%': '%', '.': '.', ',': '.'};
    document.addEventListener('keydown', e => {
      if (box.hidden || e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === 'Escape') { ui.close(); return; }
      const t = e.target;
      if (t && t !== document.body && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
      const k = /^[0-9]$/.test(e.key) ? e.key : KEYMAP[e.key];
      if (!k) return;
      e.preventDefault(); press(k);
    });
    const ui = {
      open() { box.hidden = false; $('calc-btn').setAttribute('aria-expanded', 'true'); $('calc-btn').classList.add('on'); },
      close() { box.hidden = true; $('calc-btn').setAttribute('aria-expanded', 'false'); $('calc-btn').classList.remove('on'); },
      toggle() { box.hidden ? ui.open() : ui.close(); },
    };
    $('calc-x').addEventListener('click', () => ui.close());
    calcUi = ui;
    return ui;
  }

  // ---------------------------------------------------------------- sign in (local administrator password)
  function loginDialog() {
    if ($('dlg-login')) return;
    document.body.insertAdjacentHTML('beforeend',
      `<dialog id="dlg-login"><form method="dialog" id="f-login"><h3>Administrator sign-in</h3>` +
      `<label>Password <input type="password" id="li-pass" autocomplete="current-password" required></label>` +
      `<p class="muted" style="font-size:11px">First use? Create the local administrator with <code>python -m india_terminal setup</code>.</p>` +
      `<p class="err" id="li-err"></p><div class="row"><button type="button" class="btn" id="li-cancel">Cancel</button>` +
      `<button class="btn primary">Sign in</button></div></form></dialog>`);
    $('li-cancel').addEventListener('click', () => $('dlg-login').close());
    $('f-login').addEventListener('submit', async e => {
      e.preventDefault();
      try {
        await api('login', {password: $('li-pass').value});
        $('li-pass').value = ''; $('dlg-login').close();
        await refresh(); state.listeners.forEach(fn => fn('auth'));
      } catch (err) { $('li-err').textContent = err.message; }
    });
  }
  function signIn() { $('li-err').textContent = ''; $('dlg-login').showModal(); }
  const signedIn = () => !!(state.status && state.status.authenticated);
  const canView = () => signedIn() || !!(state.status && state.status.viewer);    // invited viewers watch the paper account, read-only
  const on = fn => state.listeners.push(fn);


  // ---------------------------------------------------------------- page tabs (System, P&L)
  // Sections marked data-tab="<id>" are grouped under a tab bar inserted where <nav id="ptabs"> sits; sections without
  // data-tab (the key-number row) always show. The choice is kept in the URL hash and, per page, in localStorage.
  function pageTabs(tabs) {
    const bar = $('ptabs'); if (!bar) return;
    const key = 'india.tab' + path;
    const known = tabs.map(t => t[0]);
    let cur = (location.hash || '').slice(1);
    if (!known.includes(cur)) { try { cur = localStorage.getItem(key) || ''; } catch { cur = ''; } }
    if (!known.includes(cur)) cur = known[0];
    bar.innerHTML = tabs.map(([id, label]) => `<button type="button" data-ptab="${esc(id)}">${esc(label)}</button>`).join('');
    const show = id => {
      cur = id;
      bar.querySelectorAll('[data-ptab]').forEach(b => b.classList.toggle('on', b.dataset.ptab === id));
      document.querySelectorAll('.page > section[data-tab]').forEach(s => { s.hidden = s.dataset.tab !== id; });
      try { localStorage.setItem(key, id); } catch { /* private mode */ }
      if (location.hash.slice(1) !== id) history.replaceState(null, '', '#' + id);
      window.dispatchEvent(new Event('resize'));          // charts drawn while hidden take their real width
      state.listeners.forEach(fn => fn('tab'));
    };
    bar.addEventListener('click', e => { const b = e.target.closest('[data-ptab]'); if (b) show(b.dataset.ptab); });
    show(cur);
  }
  function kpis(el, items) {
    // items: [label, value, tone, title]
    if (!el) return;
    el.innerHTML = items.map(([k, v, tone, title]) =>
      `<div class="kpi"${title ? ` title="${esc(title)}"` : ''}><span>${esc(k)}</span><b class="${tone || ''}">${esc(v)}</b></div>`).join('');
  }

  return {$, path, num, pct, share, money, when, esc, cls, stockLink, kv, table, api, toast, header, signIn, signedIn, canView, on, refresh, calcEval,
          pageTabs, kpis,
          get status() { return state.status; }, get provider() { return state.provider; }};
})();
