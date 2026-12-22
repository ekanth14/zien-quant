/* Big Player Paper Bot panel (Flow page, below the radar). Paper only: it shows what bigbot_view.py reports and sends the
   owner's commands to /api/flow/bigbot. It holds no trading logic, and closing the page changes nothing: the bot runs on
   the server. A value the server does not know is shown as "—" or "no price", never as zero. */
(() => {
  'use strict';
  const {$, esc, api, toast} = Z;
  const TABS = [['alerts', 'Decisions'], ['positions', 'Positions'], ['trades', 'Closed trades'], ['compare', 'Comparison'], ['study', 'Past alerts'], ['health', 'Data health'], ['journal', 'Journal']];
  const TONE = {running: 'ok', waiting: 'ok', off: 'skipped', closed: 'skipped', closing: 'skipped', late: 'warn', paused: 'warn', ending: 'warn', exits: 'warn', stale: 'fail', halt: 'fail', blocked: 'fail', unresolved: 'fail'};
  const S = {doc: null, study: null, tab: 'alerts', session: '', others: false, busy: false, armed: 0, kind: 'trades', scope: 'session', open: new Set(), html: null, bar: null};
  try { const t = localStorage.getItem('india.bigbot.tab'); if (TABS.some(x => x[0] === t)) S.tab = t; } catch { /* private mode */ }

  // ------------------------------------------------------------------ words and numbers
  const n0 = v => v == null || v === '' || !Number.isFinite(Number(v)) ? null : Number(v);
  const rs = v => { const n = n0(v); return n == null ? '—' : (n < 0 ? '−' : '') + Z.money(Math.abs(n)); };
  const sign = n => n > 0 ? '+' : n < 0 ? '−' : '';
  const sg = v => { const n = n0(v); return n == null ? '—' : sign(n) + Z.money(Math.abs(n)); };
  const px = v => { const n = n0(v); return n == null ? '—' : '₹' + n.toLocaleString('en-IN', {minimumFractionDigits: 2, maximumFractionDigits: 2}); };
  const pc = (v, d = 2) => { const n = n0(v), t = n == null ? '' : Math.abs(n).toFixed(d); return n == null ? '—' : (Number(t) ? sign(n) : '') + t + ' %'; };
  const per = (bp, d = 2) => pc(n0(bp) == null ? null : bp / 100, d);
  const pts = bp => { const n = n0(bp); return n == null ? '—' : sign(n) + Math.abs(n).toFixed(0) + ' bp'; };
  const tone = v => { const n = n0(v); return n == null || n === 0 ? '' : n > 0 ? 'up' : 'dn'; };
  const hm = (t, s) => t ? new Date(t * 1000).toLocaleTimeString('en-IN', {timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', ...(s ? {second: '2-digit'} : {}), hour12: false}) : '—';
  const day = d => d ? new Date(d + 'T12:00:00+05:30').toLocaleDateString('en-IN', {timeZone: 'Asia/Kolkata', weekday: 'short', day: 'numeric', month: 'short'}) : '—';
  const dates = (a, b) => { const f = d => new Date(d + 'T12:00:00+05:30').toLocaleDateString('en-IN', {timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', year: 'numeric'}); return a === b ? f(a) : f(a) + ' to ' + f(b); };
  const mins = s => s == null ? '—' : s < 90 ? Math.round(s) + ' s' : Math.round(s / 60) + ' min';
  const count = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
  const two = (a, b) => `${a}<small>${b}</small>`;
  const side = d => two(`<b class="${d > 0 ? 'up' : 'dn'}">${d > 0 ? 'LONG' : 'SHORT'}</b>`, d > 0 ? 'buy, then sell' : 'sell, then buy back');
  const rule = k => (S.doc.rules.find(r => r.key === k) || {name: k}).name;
  const sym = s => `<button type="button" class="bb-sym" data-sym="${esc(s)}" title="Open its order flow river">${esc(s)}</button>`;
  const HOW = {stop: 'stop', target: 'target', time: '60 minutes over', 'square-off': 'square-off', 'session end': 'session ended', 'closed by the owner': 'closed by you', reconciled: 'price typed by you'};
  const MARK = {alert: '<i class="bb-m alert">◆</i>', trigger: '<i class="bb-m trigger">▼</i>', fill: '<i class="bb-m fill">●</i>'};
  const LEGEND = `<p class="note">${MARK.alert} alert ${MARK.trigger} exit trigger ${MARK.fill} simulated fill</p>`;
  const barFrom = s => /archive/.test(s || '') ? 'candle archive' : /snapshots/.test(s || '') ? 'Upstox snapshots' : 'source unknown';

  const empty = t => `<p class="muted">${esc(t)}</p>`;
  const cell = (v, c = '', title = '') => `<td class="num ${c}"${title ? ` title="${esc(title)}"` : ''}>${v}</td>`;
  const more = (key, title, html) => `<details class="bb-more" data-k="${key}"${S.open.has(key) ? ' open' : ''}><summary>${title}</summary>${html}</details>`;
  const tag = r => r.research ? ' <span class="tag">research</span>' : '';
  const row = (r, cells) => `<tr${r.research ? ' class="bb-research"' : ''}>${cells}</tr>`;

  // ------------------------------------------------------------------ frame
  function frame() {
    $('bigbot-panel').innerHTML = `
      <div class="ph rhead"><span><b>BIG PLAYER PAPER BOT</b> <span class="st warn">PAPER ONLY · EXPERIMENTAL</span> <span class="st" id="bb-state"></span></span>
        <span class="muted" id="bb-feed" style="font-size:11px"></span></div>
      <p class="bb-say" id="bb-say" aria-live="polite">loading…</p>
      <div class="bb-bar" id="bb-bar"></div>
      <div id="bb-body" hidden>
        <div class="kpis" id="bb-kpis"></div>
        <div id="bb-money"></div>
        <div class="rtabs" role="tablist" id="bb-tabs">${TABS.map(([k, t]) => `<button type="button" role="tab" data-bt="${k}">${t}<i></i></button>`).join('')}</div>
        <div id="bb-tab" role="tabpanel"></div>
      </div>
      <p class="note">Simulated trades only. This bot has no route to a broker, and its balance is separate from your paper portfolios. It follows the radar's BIG alerts, whose buyer or seller is unknown. Results so far are thin evidence, not a forecast.</p>
      <details class="how"><summary>How the paper bot works</summary><div id="bb-how"></div></details>
      <dialog id="bb-start" class="bb-dlg"><form method="dialog" id="bb-form"></form></dialog>
      <dialog id="bb-chart" class="bb-dlg bb-wide" aria-label="Chart of a simulated trade"><div id="bb-plot"></div><div class="bb-act"><button type="button" class="btn" data-act="closechart">Close</button></div></dialog>`;
  }

  // ------------------------------------------------------------------ header, buttons, money
  function head() {
    const d = S.doc, s = d.state, f = d.feed;
    $('bb-state').textContent = s.word; $('bb-state').className = 'st ' + (TONE[s.key] || '');
    if ($('bb-say').textContent !== s.text) $('bb-say').textContent = s.text;
    const open = Z.status && Z.status.session && Z.status.session.status === 'Open';
    $('bb-feed').textContent = !f.recorder_on ? 'recorder off' : f.last_at ? `Upstox prices${open ? `, ${mins(f.age)} old` : ` last seen ${Z.when(f.last_at)}`}` : 'no prices recorded yet';
    $('bb-feed').className = f.recorder_on && open && (f.age == null || f.age > 95) ? 'dn' : 'muted';
    const a = d.session && d.session.active ? d.session : null, admin = d.admin, b = [];
    const btn = (act, label, kind = '', title = '') => `<button type="button" class="btn sm ${kind}" data-act="${act}"${title ? ` title="${esc(title)}"` : ''}>${label}</button>`;
    const pick = (id, name, now, options) => `<select id="${id}" aria-label="${name}">${options.map(([k, t]) => `<option value="${k}"${k === now ? ' selected' : ''}>${t}</option>`).join('')}</select>`;
    if (!admin) b.push(btn('signin', 'Sign in to run the bot'));
    else if (!a) b.push(btn('start', 'Start paper session', 'primary', 'Opens the settings first. Nothing starts until you confirm them.'));
    else {
      if (a.status === 'running') b.push(btn('pause', 'Pause entries', '', 'No new trades. Open positions stay monitored.'));
      if (a.status === 'paused') b.push(btn('resume', 'Resume entries', 'primary'));
      if (a.status === 'running' || a.status === 'paused') b.push(btn('end', S.armed > Date.now() ? 'Click again to end' : 'End session', S.armed > Date.now() ? 'danger' : '', 'No new trades; open simulated positions close at their next valid quote.'));
    }
    if (d.private && d.session) b.push(btn('settings', 'Settings', '', 'The settings of this session'));
    if (d.private && d.sessions && d.sessions.length) {
      b.push(pick('bb-session', 'Session', (d.session || {}).id, d.sessions.map(x => [esc(x.id), `${esc(day(x.day))} · ${esc(rule(x.rule))}${x.net == null ? '' : ' · ' + sg(x.net)}`])));
      b.push(`<span class="bb-export">${pick('bb-kind', 'What to export', S.kind, [['trades', 'trades'], ['events', 'decisions'], ['summary', 'summary'], ['journal', 'journal']])}${pick('bb-scope', 'Which sessions', S.scope, [['session', 'this session'], ['all', 'all sessions']])}${btn('export', 'Export CSV')}</span>`);
    }
    const bar = $('bb-bar'), html = b.join(''), busy = document.activeElement && bar.contains(document.activeElement) && document.activeElement.tagName === 'SELECT';
    if (!busy && html !== S.bar) { bar.innerHTML = html; S.bar = html; }
    $('bb-body').hidden = !d.private;
  }

  function money() {
    const d = S.doc, a = d.session && (d.accounts || [])[0], el = $('bb-kpis');
    if (!a) { el.innerHTML = ''; $('bb-money').innerHTML = ''; return; }
    const lost = v => v == null ? 'no price' : null, left = a.total == null ? null : n0(a.loss_limit) + n0(a.total);
    Z.kpis(el, [['Main rule', rule(a.rule), '', (d.rules.find(r => r.key === a.rule) || {}).words], ['Balance now', lost(a.equity) || rs(a.equity), '', `Started with ${rs(a.opening)}`],
      ['Return', lost(a.return_pct) || pc(a.return_pct), tone(a.return_pct), 'Of the opening balance, after all charges'], ['Free funds', rs(a.available), '', 'Money not set aside for a trade'],
      ['Set aside', rs(a.committed), '', 'For open trades and waiting entries, charges included'], ['At risk', rs(a.risk), '', 'Estimated loss if every open trade hits its stop, with charges. A gap can cost more.'],
      ['Largest fall', rs(a.fall), '', 'From the highest balance so far to the lowest after it, open trades included'], ['Loss limit left', a.frozen ? 'reached' : left == null ? '—' : rs(Math.max(0, left)), a.frozen ? 'dn' : '', a.frozen || `New entries stop at a loss of ${rs(a.loss_limit)}`]]);
    const add = (x, y) => x == null || y == null ? null : n0(x) + n0(y);
    const line = (name, n, gross, cost, net) => `<tr><td>${name}</td>${cell(n)}${cell(lost(gross) || sg(gross), tone(gross))}${cell(lost(cost) || rs(cost))}${cell(`<b>${lost(net) || sg(net)}</b>`, tone(net))}</tr>`;
    $('bb-money').innerHTML = `<p class="note">Started with ${rs(a.opening)} of virtual money.${a.waiting ? (a.waiting === 1 ? ' One entry waits for a quote.' : ` ${a.waiting} entries wait for a quote.`) : ''}${a.open || a.closed ? '' : ' No simulated trades yet.'}</p>` +
      (a.open || a.closed ? Z.table(['Main rule', '#Trades', '#Before charges', '#Charges', '#After charges'], [line('Closed', a.closed, a.gross, a.charges, a.realised),
        ...(a.open ? [line(two('Open', `${rs(a.invested)} in shares`), a.open, a.open_gross, a.open_charges, a.unrealised), line('Together', a.closed + a.open, add(a.gross, a.open_gross), add(a.charges, a.open_charges), a.total)] : [])]) : '');
  }

  // ------------------------------------------------------------------ tabs of the session
  const others = (n, what) => n || S.others ? `<label class="bb-check"><input type="checkbox" data-others${S.others ? ' checked' : ''}> also show the ${count(n, what)} of the comparison rules</label>` : '';
  const chartBtn = id => `<button type="button" class="btn sm" data-act="chart" data-id="${id}">Chart</button>`;

  const tabs = {
    alerts() {
      const d = S.doc, s = d.session;
      if (!s) return empty('No paper session yet. Every BIG alert the bot sees will be listed here with what each rule did and why.');
      if (!d.alerts.length) return empty(`No qualifying alerts in this session${s.watch ? ` (${s.watch} WATCH alerts are not traded)` : ''}.`);
      const main = s.rule, rest = d.rules.map(r => r.key).filter(k => k !== main), j = d.comparison.judged[main];
      const mark = x => !x ? '—' : x.decision === 'WAIT' ? '<span class="warn">waiting</span>' : x.decision === 'SKIP' ? '<span class="muted">SKIP</span>' : `<b class="${x.decision === 'LONG' ? 'up' : 'dn'}">${x.decision}</b>`;
      const answer = (a, k) => { const x = (a.rules || {})[k], why = `${rule(k)}: ${x ? x.reason : 'not judged'}`; return `<td><button type="button" class="bb-ans" data-why="${esc(why)}" title="${esc(why)}">${mark(x)}</button></td>`; };
      return `<p class="note">${count(d.alerts.length, 'BIG alert')}${s.watch ? `, ${s.watch} WATCH alerts not traded` : ''}. ${esc(rule(main))} took ${j.taken} and skipped ${j.skipped}${j.why.length ? ` (${j.why.map(([w, n]) => `${esc(w)} ${n}`).join(', ')})` : ''}. Press an answer for its reason.</p>` +
        Z.table(['Seen', 'Stock', rule(main), 'Why', '#vs market', '#Z', '#Volume', '#Price', ...rest.map(rule)], d.alerts.map(a => {
          const late = a.first_seen && a.bar_end ? Math.round(a.first_seen - a.bar_end) : null;
          return `<tr><td>${two(hm(a.first_seen, true), late == null ? '' : `${late} s after its bar`)}</td><td>${two(sym(a.symbol), `<span class="${a.direction === 'UP' ? 'up' : 'dn'}">BIG ${a.direction}</span>`)}</td>${answer(a, main)}<td class="bb-why">${esc(((a.rules || {})[main] || {}).reason || '—')}</td>` +
            `${cell(pts(a.residual_bps))}${cell(a.z ?? '—')}${cell(a.rvol == null ? '—' : a.rvol + '×')}${cell(two(px(a.price), barFrom(a.source)), '', a.source || '')}${rest.map(k => answer(a, k)).join('')}</tr>`; }), '', true);
    },
    positions() {
      const d = S.doc;
      if (!d.session) return empty('No simulated trades.');
      const all = d.positions, rows = S.others ? all : all.filter(p => p.role === 'primary'), hidden = all.filter(p => p.role !== 'primary').length;
      const fix = [...new Set(all.filter(p => p.status === 'unresolved').map(p => p.symbol))].map(s => {
        const p = all.find(x => x.symbol === s && x.status === 'unresolved');
        return `<div class="bb-fix"><b>${esc(s)}</b> has no exit price (entry ${px(p.entry)}). <input type="text" inputmode="decimal" data-price="${esc(s)}" placeholder="exit price ₹" aria-label="Exit price of ${esc(s)}"> <button type="button" class="btn sm" data-act="reconcile" data-symbol="${esc(s)}">Settle at this price</button></div>`; }).join('');
      const what = p => p.status === 'pending' ? `waiting for an entry quote${p.waiting ? ': ' + p.waiting : ''}` : p.status === 'exiting' ? `exit pending (${HOW[p.trigger_kind] || p.trigger_kind})${p.waiting ? ': ' + p.waiting : ''}` : p.status === 'unresolved' ? 'needs a price' : p.exit_request ? 'closing at the next quote' : p.touched ? 'open; target touched, not filled' : 'open';
      const away = (p, level, way) => { const gap = level && p.mark_ok ? 100 * way * (n0(p.mark) - n0(level)) / n0(p.mark) : null; return gap == null ? '—' : gap < 0 ? 'passed' : gap.toFixed(2) + ' % away'; };
      return fix + others(hidden, 'position') + Z.table(['Stock', 'Side', '#Shares', '#Entry', '#Price now', '#Stop', '#Target', 'In the trade', '#Result now', '#At risk', 'State', ''], rows.map(p => {
        const none = '—';
        return `<tr><td>${two(sym(p.symbol), esc(rule(p.rule)))}</td><td>${side(p.side)}</td>` + (p.entry ?
          `${cell(two(p.open_qty, rs(p.invested)))}${cell(two(px(p.entry), hm(p.entry_at, true)), '', `${p.delay_s} s after the alert; spread ${p.spread_bps ?? '—'} bp`)}${cell(p.mark_ok ? two(px(p.mark), hm(p.mark_at, true)) : 'no price', '', 'The price it could be closed at')}` +
          `${cell(two(px(p.stop), away(p, p.stop, p.side)))}${cell(p.target ? two(px(p.target), away(p, p.target, -p.side)) : 'none')}<td>${two(mins(S.doc.now - p.entry_at), 'until ' + hm(p.leaves_at))}</td>` +
          `${cell(p.net_now == null ? 'no price' : two(sg(p.net_now), `${sg(p.gross_now)} before charges`), tone(p.net_now), 'After both legs\' charges')}${cell(rs(p.risk))}` : `${cell(none)}${cell(none)}${cell(none)}${cell(none)}${cell(none)}<td>${none}</td>${cell(none)}${cell(none)}`) +
          `<td class="bb-what">${esc(what(p))}</td><td>${p.entry ? chartBtn(p.id) : ''} ${p.can_close && d.admin ? `<button type="button" class="btn sm" data-act="close" data-id="${p.id}">Close</button>` : ''}</td></tr>`; }),
        S.others || !hidden ? 'No open simulated positions.' : 'The main rule has no open position.');
    },
    trades() {
      const d = S.doc;
      if (!d.session || !d.trades.length) return empty('No simulated trades.');
      const hidden = d.trades.filter(t => t.rule !== d.session.rule).length, rows = S.others ? d.trades : d.trades.filter(t => t.rule === d.session.rule);
      return others(hidden, 'trade') + Z.table(['Stock', 'Side', '#Shares', '#Entry', '#Exit trigger', '#Exit', 'Why it ended', '#Before charges', '#Charges', '#After charges', '#Return', ''], rows.map(t => {
        const c = Object.entries(t.charges).filter(([k, v]) => k !== 'total' && Number(v)).map(([k, v]) => `${k} ₹${Number(v).toFixed(2)}`).join(', ');
        return `<tr><td>${two(sym(t.symbol), esc(rule(t.rule)))}</td><td>${side(t.side)}</td>${cell(two(t.qty, rs(t.invested)))}${cell(two(px(t.entry), hm(t.entry_at, true)), '', `${t.delay_s} s after the alert; size set by ${t.bound_by}`)}` +
          `${cell(t.trigger_at ? two(px(t.trigger_price), hm(t.trigger_at, true)) : '—', '', 'The last traded price when the bot decided to leave')}${cell(two(px(t.exit), hm(t.exit_at, true)))}<td>${two(esc(HOW[t.how] || t.how), `after ${esc(mins(t.seconds))}`)}</td>${cell(sg(t.gross), tone(t.gross))}` +
          `${cell(`<button type="button" class="bb-ans" data-why="${esc('Charges: ' + c)}" title="${esc(c)}">${rs(t.charges.total)}</button>`)}${cell(`<b>${sg(t.net)}</b>`, tone(t.net))}${cell(per(t.net_bps), tone(t.net_bps), 'Of the trade\'s value')}<td>${chartBtn(t.id)}</td></tr>`; }), 'The main rule has closed no trade yet.', true) +
        '<p class="note">Press the charges to see their parts.</p>';
    },
    compare() {
      const d = S.doc;
      if (!d.session) return empty('Once a session runs, all rules are compared here on the same alerts and prices.');
      const c = d.comparison, all = d.all_sessions, m = c.matched;
      return `<h4>This session, ${esc(day(d.session.day))}</h4>${results(c.rules, d.accounts)}` +
        (c.matched_alerts ? `<p class="note">Same alerts only: all four original rules traded ${count(c.matched_alerts, 'alert')}. On those: ${d.rules.filter(r => m[r.key]).map(r => `${esc(r.name)} <b class="${tone(m[r.key].net)}">${sg(m[r.key].net)}</b>`).join(', ')}.</p>` : '') +
        more('fate', 'What became of each alert', fate(c.judged, c.rules)) +
        (all.sessions > 1 ? `<h4>All ${all.sessions} sessions together</h4>${results(all.rules, null)}${more('fate-all', 'What became of each alert', fate(all.judged, all.rules))}${more('parts', 'By direction, time of day and repetition', parts(all.rules))}` +
          `${more('days', 'By day', split(all.by_day, 'Day', day))}${more('stocks', 'By stock', split(all.by_stock, 'Stock', x => x))}` : more('parts', 'By direction, time of day and repetition', parts(c.rules))) +
        '<p class="note">Every rule has its own balance and the same limits. "Of trade value" compares trades of equal size, "per ₹1 risked" trades of equal risk. "With costs doubled" takes the charges and the assumed slippage a second time.</p>';
    },
    study() { return past(); },
    health() {
      const d = S.doc, w = d.worker, rows = [...d.health, {name: 'Bot process', ok: d.session && d.session.active && d.now >= d.session.opens_at - 900 ? w.alive : null, text: w.error || (w.alive ? 'running, last sign of life ' + hm(w.stamp, true) : 'not running (it only runs during a paper session)')}];
      return `<div class="bb-health">${rows.map(r => `<div><span class="st ${r.ok === true ? 'ok' : r.ok === false ? 'fail' : 'skipped'}">${r.ok === true ? 'OK' : r.ok === false ? 'BLOCKED' : 'IDLE'}</span><b>${esc(r.name)}</b><span class="muted">${esc(r.text)}</span></div>`).join('')}</div>` +
        `<p class="note">Anything marked BLOCKED stops new simulated entries; positions already open stay watched. The recorder only copies what the radar's feed fetched already, so it costs no extra requests. It is off until you start a session or switch it on here, and stays on afterwards: later alerts can then be scored with the strength they had when they were seen.</p>` +
        (d.admin ? `<button type="button" class="btn sm" data-act="recorder" data-on="${d.feed.recorder_on ? '' : '1'}">${d.feed.recorder_on ? 'Switch the recorder off' : 'Switch the recorder on'}</button>` : '');
    },
    journal() {
      const d = S.doc, icon = {alert: MARK.alert, trigger: MARK.trigger, entry: MARK.fill, exit: MARK.fill};
      if (!d.session || !d.journal.length) return empty('Nothing yet. Alerts, checks, triggers, fills, exits and errors are written here.');
      return LEGEND + `<div class="tbl-wrap scroll"><table class="tbl"><tbody>${d.journal.map(j => `<tr><td>${hm(j.at, true)}</td><td>${icon[j.kind] || ''}</td><td><span class="tag">${esc(j.kind)}</span></td><td>${j.experiment ? esc(rule(j.experiment)) : ''}</td><td class="bb-why">${esc(j.text)}</td></tr>`).join('')}</tbody></table></div>`;
    },
  };

  // ------------------------------------------------------------------ comparing the rules
  function spark(a) {
    const c = a && a.curve || []; if (c.length < 2) return '<span class="muted">—</span>';
    const o = n0(a.opening), v = c.map(p => p[1] - o), hi = Math.max(0, ...v), lo = Math.min(0, ...v), span = hi - lo || 1, y = q => 2 + 22 * (hi - q) / span, x = i => 108 * i / (c.length - 1);
    return `<svg class="bb-spark" viewBox="0 0 110 26" role="img" aria-label="Balance over the session, from ${sg(v[0])} to ${sg(v[v.length - 1])}"><title>${hm(c[0][0])} to ${hm(c[c.length - 1][0])}: high ${sg(hi)}, low ${sg(lo)}, last ${sg(v[v.length - 1])}</title><line x1="0" x2="108" y1="${y(0)}" y2="${y(0)}"/><polyline points="${v.map((q, i) => x(i).toFixed(1) + ',' + y(q).toFixed(1)).join(' ')}"/></svg>`;
  }
  const named = r => `<td title="${esc(r.words)}"><b>${esc(r.name)}</b>${S.doc.session && r.key === S.doc.session.rule ? ' <span class="tag">main</span>' : ''}${tag(r)}</td>`;
  function results(rules, accounts) {
    const known = S.doc.rules.filter(r => rules[r.key] && !/^Not enough/.test(rules[r.key].evidence)), need = S.doc.evidence_needs;
    return Z.table(['Rule', '#Trades', '#Won', '#Result', '#Average', '#Middle trade', '#Of trade value', '#Per ₹1 risked', '#Profit factor', '#Largest fall', '#Largest loss', '#With costs doubled', ...(accounts ? ['Balance'] : [])],
      S.doc.rules.filter(r => rules[r.key]).map(r => { const x = rules[r.key];
        return row(r, named(r) + cell(x.n) + (x.n ? `${cell(x.win_pct + ' %')}${cell(`<b>${sg(x.net)}</b>`, tone(x.net), `before charges ${sg(x.gross)}, charges ${rs(x.charges)}`)}${cell(sg(x.average), tone(x.average))}${cell(sg(x.median), tone(x.median))}${cell(per(x.net_bps), tone(x.net_bps))}` +
          `${cell(sg(x.net_r), tone(x.net_r))}${cell(x.profit_factor ?? '—')}${cell(rs(x.drawdown))}${cell(rs(x.largest_loss))}${cell(sg(x.net_double_cost), tone(x.net_double_cost))}` : '<td class="num muted" colspan="10">no closed trades yet</td>') +
          (accounts ? `<td>${spark(accounts.find(a => a.rule === r.key))}</td>` : '')); })) +
      `<p class="note">${known.length ? 'What it proves. ' + known.map(r => `${esc(r.name)}: ${esc(rules[r.key].evidence)}`).join(' ') : `No rule has enough trades to judge yet: a reading needs at least ${need.trades} trades on ${need.days} days.`}</p>`;
  }
  function fate(judged, rules) {
    return Z.table(['Rule', '#Taken', '#Skipped', '#Waiting', '#No exit price', '#Target', '#Stop', '#60 min, won', '#60 min, lost', '#Other', '#Middle time', '#Best day left out', '#Best 3 left out', 'Most common reasons to skip'], S.doc.rules.filter(r => judged[r.key]).map(r => {
      const j = judged[r.key], x = rules[r.key], e = x.exits || {}, rest = x.n ? x.n - (e.target || 0) - (e.stop || 0) - x.time_gain - x.time_loss : 0;
      return row(r, named(r) + cell(j.taken) + cell(j.skipped) + cell(j.waiting) + cell(j.unresolved, j.unresolved ? 'dn' : '') + (x.n ? `${cell(e.target || 0)}${cell(e.stop || 0)}${cell(x.time_gain)}${cell(x.time_loss)}${cell(rest)}${cell(x.median_minutes + ' min')}${cell(per(x.without_best_day_bps), tone(x.without_best_day_bps))}${cell(per(x.without_best_3_bps), tone(x.without_best_3_bps))}`
        : '<td class="num muted" colspan="8">no closed trades yet</td>') + `<td class="bb-why">${j.why.slice(0, 3).map(([w, n]) => `${esc(w)} ${n}`).join(', ') || '—'}</td>`); }));
  }
  function parts(rules) {
    const names = ['LONG', 'SHORT', 'before 11:00', '11:00 to 13:00', 'after 13:00', 'first alert of the day', 'repeated alert'], used = S.doc.rules.filter(r => rules[r.key] && rules[r.key].n);
    return used.length ? Z.table(['Result by', ...used.map(r => '#' + r.name)], names.map(n => `<tr><td>${esc(n)}</td>${used.map(r => amount((rules[r.key].parts || {})[n])).join('')}</tr>`)) : empty('No simulated trades.');
  }
  const amount = p => cell(p ? `${sg(p.net)} <span class="muted">(${p.n})</span>` : '—', p ? tone(p.net) : '');
  const split = (list, what, name) => list.length ? Z.table([what, ...S.doc.rules.map(r => '#' + r.name)], list.map(x => `<tr><td>${esc(name(x.name))}</td>${S.doc.rules.map(r => amount(x.rules[r.key])).join('')}</tr>`), '', true) + (list.length >= 30 ? '<p class="note">The first 30. The CSV has all of them.</p>' : '') : empty('No simulated trades.');

  // ------------------------------------------------------------------ past alerts (bigbot_research.py, bigbot_ideas.py)
  function past() {
    const x = S.study;
    if (!x) return empty('loading…');
    const run = S.doc.admin ? `<button type="button" class="btn sm" data-act="study"${x.running ? ' disabled' : ''}>${x.running ? 'Running…' : 'Run again on the latest data'}</button> ` : '';
    if (!x.ready) return empty('The past alerts have not been scored yet.') + run;
    const name = r => `<td><b>${esc(rule(r.rule))}</b>${tag(r)}</td>`, val = v => cell(per(v), tone(v));
    const cap = t => t[0].toUpperCase() + t.slice(1);
    const heads = ps => ps.map(p => `#${cap(p.period)}${p.from ? ', ' + dates(p.from, p.to) : ''}`);
    const net = p => cell(p.n ? two(`${per(p.net_bps)} <span class="muted">(${p.n})</span>`, p.net_r == null ? '' : `${sg(p.net_r)} per ₹1 risked`) : '—', p.n ? tone(p.net_bps) : '',
      p.n ? `Before costs ${per(p.gross_bps)}, t = ${p.t ?? 'unknown'}, won ${p.win_pct} %, costs doubled ${per(p.net_double_cost_bps)}, without its best day ${per(p.without_best_day_bps)}` : '');
    const rules = (t, lack) => Z.table(['Rule', ...heads(t.rows[0].periods)], t.rows.map(r => row(r, name(r) + (r.periods.some(p => p.n) ? r.periods.map(net).join('') : `<td class="num muted" colspan="3">${lack}</td>`))));
    const h = x.history, year = !h ? '' : `<h4>A year of 15-minute bars · ${esc(dates(h.from, h.to))} · ${h.alerts} BIG alerts</h4>${rules(h, 'needs one-minute prices, see below')}<p class="note">Average result per trade after costs, with the number of trades. The research rules were chosen on the first period only. The later two show whether that held.</p>`;
    const m = x.minutes, minute = !m ? '' : more('minutes', `One-minute candles · ${esc(dates(m.from, m.to))} · ${m.alerts} BIG alerts`, rules(m, 'no trades') +
      '<p class="note">A second, smaller test on finer prices: the stocks kept for the practice Desk (the first four with an alert each day) and the radar\'s recorded days in December. A stop touched between two snapshots is not missed here.</p>');
    const skips = r => { const n = r.why.reduce((s, q) => s + q[1], 0), t = `${rule(r.rule)} skipped ${n}: ${r.why.map(([q, k]) => `${q} ${k}`).join(', ')}`; return [n, t]; };
    const p = x.replay, w = x.replay_wide, sim = !p ? '' : more('replay', `${count(p.days.length, 'recorded day')} through the bot's own engine · example balance ${rs(p.settings.opening_balance)}`, Z.table(['Rule', '#Trades', '#Skipped', '#Won', '#Before charges', '#Charges', '#Result', '#Of trade value', '#Largest fall', '#Spread twice as wide'], p.rows.map((r, i) =>
      row(r, `${name(r)}${cell(r.trades)}${cell(`<button type="button" class="bb-ans" data-why="${esc(skips(r)[1])}" title="${esc(skips(r)[1])}">${skips(r)[0]}</button>`)}${cell(r.wins)}${cell(sg(r.gross), tone(r.gross))}${cell(rs(r.charges))}${cell(sg(r.net), tone(r.net), Object.entries(r.by_day).map(([k, v]) => `${k}: ${sg(v)}`).join('; '))}${val(r.net_bps_of_turnover)}${cell(rs(r.drawdown))}${cell(sg(w.rows[i].net), tone(w.rows[i].net))}`))) +
      `<p class="note">${p.rows.length ? esc(skips(p.rows[0])[1]) + '. ' : ''}These days were recorded without exact bids and asks, so both are an estimate around the last price. Days with recording gaps are left out.</p>`);
    const c = !x.clues ? '' : more('clues', 'Will a move carry on or turn back? The clues', Z.table(['Clue', 'Upper half means', '#Chosen on', '#Checked on', '#Final check', 'Same way in every period', 'Prices'], x.clues.map(q =>
      `<tr><td><b>${esc(q.clue)}</b></td><td class="bb-why">${esc(q.more)}</td>${q.periods.map(p => cell(p.difference_bps == null ? '—' : two(per(p.difference_bps), `${p.low_n} and ${p.high_n} alerts`), tone(p.difference_bps), p.difference_bps == null ? '' : `lower half ${per(p.low_bps)}, upper half ${per(p.high_bps)}, t = ${p.t ?? 'unknown'}`)).join('')}<td>${q.held == null ? 'too little data' : q.held ? '<b>yes</b>' : 'no'}</td><td class="muted">${esc(q.data)}</td></tr>`)) +
      '<p class="note">Each clue splits the alerts into a lower and an upper half. The number is how much further the price went with the alert in the upper half during the next hour, before costs. Plus: it carried on more. Minus: it turned back more.</p>');
    const ideas = !x.ideas ? '' : more('ideas', 'Other ideas that were tried', Z.table(['Idea', '#Chosen on', '#Checked on', '#Final check', 'Prices'], x.ideas.map(q => `<tr><td class="bb-why">${two(`<b>${esc(q.idea)}</b>`, esc(q.words))}</td>${q.periods.map(net).join('')}<td class="muted">${esc(q.data)}</td></tr>`)) +
      '<p class="note">Average result per trade after costs. No rule of the bot uses any of these.</p>');
    return `<ul class="bb-read">${(x.reading || []).map(t => `<li>${esc(t)}</li>`).join('')}</ul>${year}${sim}${x.samples.map(s => sample(s, x, name, val)).join('')}${minute}${c}${ideas}<p class="note">Costs used for past alerts: ${per(x.cost_bps).replace('+', '')} of the trade value per round trip, of which ${per(x.fees_bps).replace('+', '')} are charges and the rest an assumed spread and slippage. ` +
      `Scored ${esc(Z.when(x.made_at))}, prices until ${esc(Z.when(x.last_price_at))}.</p>${run}<button type="button" class="btn sm" data-act="exportstudy">Export every scored alert (CSV)</button>`;
  }
  function sample(s, x, name, val) {
    const left = Object.entries(s.rows[0].not_scored), id = 'sample-' + s.key, table = (title, keys, get) => `<p class="note">${title}</p>` + Z.table(['', ...s.rows.map(r => '#' + rule(r.rule))], keys.map(k => `<tr><td>${esc(k)}</td>${s.rows.map(r => { const p = get(r)[k]; return cell(p && p.n ? `${per(p.net_bps)} <span class="muted">(${p.n})</span>` : '—', p && p.n ? tone(p.net_bps) : ''); }).join('')}</tr>`), '', keys.length > 12);
    const names = get => [...new Set(s.rows.flatMap(r => Object.keys(get(r))))].sort();
    return more(id, `${esc(s.label)} · ${esc(dates(s.from, s.to))} · ${count(s.alerts, 'BIG alert')} (${s.up} up, ${s.down} down)`,
      Z.table(['Rule', '#Scored', '#Stop first', '#Target first', '#Time over', '#Before costs', '#Charges only', '#After costs', '#Costs doubled', '#Per ₹1 risked', '#Won', '#Middle time'], s.rows.map(r => row(r, `${name(r)}${cell(r.n, '', Object.entries(r.not_scored).map(([k, v]) => `${v} left out: ${k}`).join('; '))}` +
        (r.n ? `${cell(r.stop)}${cell(r.target)}${cell(r.time ? two(r.time, `${r.time_gain} up, ${r.time_loss} down${r.time > r.time_gain + r.time_loss ? `, ${r.time - r.time_gain - r.time_loss} flat` : ''}`) : 0)}${val(r.gross_bps)}${val(r.gross_bps - x.fees_bps)}${cell(`<b>${per(r.net_bps)}</b>`, tone(r.net_bps))}${val(r.net_double_cost_bps)}${cell(sg(r.net_r), tone(r.net_r))}${cell(r.win_pct + ' %')}${cell(r.median_minutes + ' min')}` : '<td class="num muted" colspan="10">none</td>')))) +
      `<p class="note">${Object.entries(s.whipsaw).filter(([, w]) => w.alerts).map(([k, w]) => `A ${esc(k)} stop was hit in both directions in ${w.stopped_both_ways} of ${w.alerts} hours`).join('. ')}.${left.length ? ` Left out: ${left.map(([k, v]) => `${v} (${esc(k)})`).join(', ')}.` : ''}${s.proven ? '' : ' Strength rebuilt from the numbers saved with each alert.'}</p>` +
      more(id + '-stress', 'Does it survive a harder test?', Z.table(['Rule', '#As scored', '#Entry 30 s later', '#Entry 60 s later', '#Every other price missing', '#Without locked stocks', '#Without its best day', '#Without its best stock', '#Without its best 3'], s.rows.map(r => row(r, name(r) + (r.n ? `${val(r.net_bps)}${val(r.entry_later['30'])}${val(r.entry_later['60'])}` +
        `${cell(r.half_the_prices.n ? two(per(r.half_the_prices.net_bps), `${per(r.half_the_prices.all_prices_bps)} with all, ${count(r.half_the_prices.n, 'alert')}`) : '—', tone(r.half_the_prices.net_bps))}${r.nobody ? cell(two(per(r.nobody.net_bps), `${r.nobody.n} left out`), tone(r.nobody.net_bps)) : cell('—')}${val(r.without_best_day_bps)}${val(r.without_best_stock_bps)}${val(r.without_best_3_bps)}` : '<td class="num muted" colspan="8">none</td>')))) +
        '<p class="note">Locked stocks: nobody was waiting on the other side of the order book when the trade had to be opened or closed, mostly because the price sat at its daily limit. The bot refuses such an entry and waits with such an exit.</p>') +
      more(id + '-split', 'By direction, time, day and stock', table('By direction, time of day and repetition', Object.keys(s.rows[0].parts), r => r.parts) + table('By day', names(r => r.by_day), r => r.by_day) + table('By stock', names(r => r.by_symbol), r => r.by_symbol)));
  }

  // ------------------------------------------------------------------ one trade as a chart
  async function chart(id) {
    try { const r = await api('flow/bigbot/trade?id=' + id); $('bb-chart').showModal(); plot(r); }
    catch (e) { toast(e.message, false); }
  }
  function plot(r) {
    const box = $('bb-plot'), P = r.points, list = r.marks.map(k => `<div>${MARK[k.kind]}<span>${hm(k.at, true)}</span><b>${px(k.price)}</b><span class="muted">${esc(k.text)}</span></div>`).join('');
    const title = `<h3>${esc(r.symbol)} · ${r.side > 0 ? 'LONG' : 'SHORT'} · ${esc(rule(r.rule))}</h3>`, foot = `<div class="bb-marks">${list}</div><p class="note">The line is the last traded price. The alert's price is the close of its bar. Fills include the spread and slippage. Stop ${px(r.stop)}${r.target ? `, target ${px(r.target)}` : ', no target'}.</p>`;
    if (P.length < 2) { box.innerHTML = title + empty('The recorder has no prices for this trade. It keeps them for 180 days.') + foot; return; }
    box.innerHTML = title + '<p class="bb-at" id="bb-at"></p><div id="bb-svg"></div>' + foot;
    const W = Math.max(280, $('bb-svg').clientWidth), H = 270, L = 6, Rt = 66, T = 10, B = 22, levels = [['stop', n0(r.stop), 'bb-stop'], ['target', n0(r.target), 'bb-target']].filter(l => l[1] != null);
    const all = [...P.map(p => p[1]), ...r.marks.map(k => n0(k.price)), ...levels.map(l => l[1])].filter(v => v != null), lo = Math.min(...all), hi = Math.max(...all), pad = (hi - lo) * .07 || hi * .001;
    const ts = [...P.map(p => p[0]), ...r.marks.map(k => k.at)], t0 = Math.min(...ts), t1 = Math.max(...ts), x = t => L + (W - L - Rt) * (t - t0) / (t1 - t0 || 1), y = v => T + (H - T - B) * (hi + pad - v) / (hi - lo + 2 * pad);
    const raw = (hi - lo) / 4 || 1, base = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 5, 10].map(k => k * base).find(k => k >= raw), grid = [];
    for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) if (levels.every(l => Math.abs(y(l[1]) - y(v)) > 13)) grid.push(v);
    const every = Math.max(60, Math.ceil((t1 - t0) / Math.max(2, Math.floor(W / 110)) / 60) * 60), times = [];
    for (let t = Math.ceil(t0 / every) * every; t <= t1; t += every) times.push(t);
    const shape = {alert: (a, b) => `<path class="alert" d="M${a} ${b - 6}L${a + 6} ${b}L${a} ${b + 6}L${a - 6} ${b}Z"/>`, trigger: (a, b) => `<path class="trigger" d="M${a} ${b}L${a + 6} ${b - 11}L${a - 6} ${b - 11}Z"/>`, fill: (a, b) => `<circle class="fill" cx="${a}" cy="${b}" r="5"/>`};
    $('bb-svg').innerHTML = `<svg class="bb-svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" tabindex="0" aria-label="Last traded price of ${esc(r.symbol)} around the simulated trade. The marks are listed below.">` +
      grid.map(v => `<line class="grid" x1="${L}" x2="${W - Rt}" y1="${y(v)}" y2="${y(v)}"/><text x="${W - Rt + 6}" y="${y(v) + 4}">${v.toLocaleString('en-IN', {minimumFractionDigits: 2, maximumFractionDigits: 2})}</text>`).join('') +
      times.map(t => `<text x="${Math.min(W - Rt - 14, Math.max(16, x(t)))}" y="${H - 6}" text-anchor="middle">${hm(t)}</text>`).join('') +
      levels.map(([n, v, c]) => `<line class="${c}" x1="${L}" x2="${W - Rt}" y1="${y(v)}" y2="${y(v)}"/><text x="${W - Rt + 6}" y="${y(v) + 4}">${n}</text>`).join('') +
      `<polyline class="price" points="${P.map(p => x(p[0]).toFixed(1) + ',' + y(p[1]).toFixed(1)).join(' ')}"/>` + r.marks.map(k => shape[k.kind](+x(k.at).toFixed(1), +y(n0(k.price)).toFixed(1))).join('') +
      `<g id="bb-cross" hidden><line class="cross" y1="${T}" y2="${H - B}"/><circle class="dot" r="4"/></g></svg>`;
    const svg = $('bb-svg').firstElementChild, cross = $('bb-cross'), say = p => { $('bb-at').textContent = p ? `${hm(p[0], true)} · last ${px(p[1])} · bid ${px(p[2])} · ask ${px(p[3])}` : 'Move over the chart, or use the arrow keys, to read a price.'; };
    let at = null;
    const go = i => { at = Math.max(0, Math.min(P.length - 1, i)); const p = P[at]; cross.removeAttribute('hidden'); cross.firstChild.setAttribute('x1', x(p[0])); cross.firstChild.setAttribute('x2', x(p[0])); cross.lastChild.setAttribute('cx', x(p[0])); cross.lastChild.setAttribute('cy', y(p[1])); say(p); };
    svg.addEventListener('pointermove', e => { const q = (e.clientX - svg.getBoundingClientRect().left) * W / svg.getBoundingClientRect().width; go(P.reduce((b, p, i) => Math.abs(x(p[0]) - q) < Math.abs(x(P[b][0]) - q) ? i : b, 0)); });
    svg.addEventListener('pointerleave', () => { cross.setAttribute('hidden', ''); at = null; say(); });
    svg.addEventListener('keydown', e => { const by = {ArrowLeft: -1, ArrowRight: 1}[e.key]; if (by) { e.preventDefault(); go(at == null ? 0 : at + by); } });
    say();
  }

  function draw() {
    if (!S.doc) return;
    head(); if (!S.doc.private) return;
    money();
    const d = S.doc, n = {alerts: (d.alerts || []).length, positions: (d.positions || []).filter(p => p.role === 'primary').length, trades: (d.trades || []).filter(t => t.rule === (d.session || {}).rule).length};
    document.querySelectorAll('#bb-tabs [data-bt]').forEach(b => { const on = b.dataset.bt === S.tab; b.classList.toggle('on', on); b.setAttribute('aria-selected', on); b.querySelector('i').textContent = n[b.dataset.bt] ? ' ' + n[b.dataset.bt] : ''; });
    const box = $('bb-tab'), busy = document.activeElement && box.contains(document.activeElement) && document.activeElement.matches('input[type=text]');
    if (busy) return;                                          // do not wipe a price while it is being typed
    const html = tabs[S.tab]();
    if (html === S.html) return;                               // nothing new: keep the scroll position, an open list and the focus
    const same = S.drawn === S.tab, old = same ? [...box.querySelectorAll('.tbl-wrap')].map(t => [t.scrollLeft, t.scrollTop]) : [];
    box.innerHTML = html; S.html = html; S.drawn = S.tab;
    box.querySelectorAll('.tbl-wrap').forEach((t, i) => { if (old[i]) { t.scrollLeft = old[i][0]; t.scrollTop = old[i][1]; } });
  }

  // ------------------------------------------------------------------ the start form, and a running session's settings
  const FIELDS = [['opening_balance', 'Opening balance (₹)', 'Virtual money. It is not taken from any other paper portfolio.'], ['risk_pct', 'Risk per trade (%)', 'Estimated loss at the stop, with charges, spread and slippage.'], ['max_alloc_pct', 'Most in one trade (%)', 'Share of the opening balance.'],
    ['max_positions', 'Trades open at once', 'Per rule.'], ['max_exposure_pct', 'Most in all trades (%)', 'Up to 100 %: no borrowed money.'], ['daily_loss_pct', 'Daily loss limit (%)', 'New entries stop when the day has lost this much.'],
    ['slippage_bps', 'Slippage per side (bp)', '1 bp is 0.01 %. Added to every simulated market fill.'], ['max_spread_bps', 'Widest spread (bp)', ''], ['depth_share_pct', 'Share of the visible order book (%)', 'A trade never takes more of the shares on show.'], ['cutoff', 'Square-off time', '']];

  function shown() {                                           // a session's settings, read only
    const s = S.doc.session, v = s.settings, both = {both: 'BIG UP and BIG DOWN', long: 'BIG UP only', short: 'BIG DOWN only'};
    $('bb-form').innerHTML = `<h3>Settings of this session</h3><p class="note">Session ${esc(s.id)}, ${esc(day(s.day))}. ${s.active ? 'They cannot change while it is open. End it and start another to use different ones.' : 'It is over.'}</p>` +
      Z.kv('Main rule', rule(v.rule)) + Z.kv('Alerts to take', both[v.direction]) + FIELDS.map(([k, t]) => Z.kv(t, k === 'opening_balance' ? Number(v[k]).toLocaleString('en-IN') : v[k])).join('') +
      Z.kv('Skip an alert with less than a full hour left', v.full_hour ? 'yes' : 'no') + Z.kv('Last entry', hm(s.last_entry)) + Z.kv('Charges used (version)', s.fees) + Z.kv('Bot version', s.engine) + `<div class="bb-act"><button type="button" class="btn" data-act="cancel">Close</button></div>`;
    $('bb-start').showModal();
  }
  function form() {
    const d = S.doc, v = {...d.suggested, ...(d.last_settings || {})}, w = d.next_window, lim = d.installed, old = d.past || {};
    const hint = {max_spread_bps: `The site's own limit is ${Number(lim.max_spread_bps)} bp; you can only go lower.`, cutoff: `Latest ${lim.mis_flat}, the site's intraday square-off.`};
    const nets = (part, k) => ((old[part] || {})[k] || []).map(p => `<b class="${tone(p.net_bps)}">${per(p.net_bps)}</b>`).join(', ');
    const year = k => nets('year', k) ? `<small>Past alerts, per trade after costs, in three periods: ${nets('year', k)}${nets('minutes', k) ? `; on finer prices ${nets('minutes', k)}` : ''}.</small>` : '';
    $('bb-form').innerHTML = `<h3>Start a paper session</h3>
      <p class="note">${w.error ? esc(w.error) : `It will run on <b>${esc(day(w.day))}</b> and stop by itself at the end of that day. Starting also switches on the recorder that copies the radar\'s alerts and prices for it. Simulated money only.${d.last_settings ? ' The numbers are from your last session: check them first.' : ''}`}</p>
      <fieldset><legend>Main rule (choose one)</legend>${d.rules.filter(r => r.selectable).map(r => `<label class="bb-rule"><input type="radio" name="rule" value="${r.key}" required> <span><b>${esc(r.name)}</b>${r.key === 'follow_b' ? ' <span class="tag">experimental preset</span>' : ''}${tag(r)}<small>${esc(r.words)}</small>${year(r.key)}</span></label>`).join('')}
        <small class="muted">The other rules, the two reverse ones included, run beside it with the same settings and their own balance.</small></fieldset>
      <fieldset><legend>Alerts to take</legend>${[['both', 'BIG UP and BIG DOWN'], ['long', 'BIG UP only'], ['short', 'BIG DOWN only']].map(([k, t]) => `<label class="bb-inline"><input type="radio" name="direction" value="${k}"${v.direction === k ? ' checked' : ''}> ${t}</label>`).join('')}</fieldset>
      <div class="bb-fields">${FIELDS.map(([k, t, h]) => `<label>${esc(t)}<input name="${k}" type="${k === 'cutoff' ? 'time' : 'text'}" ${k === 'cutoff' ? '' : 'inputmode="decimal" '}value="${esc(v[k] ?? '')}"${k === 'opening_balance' ? ' placeholder="type an amount"' : ''} required><small>${esc(hint[k] || h)}</small></label>`).join('')}</div>
      <label class="bb-inline"><input type="checkbox" name="full_hour"${v.full_hour === false ? '' : ' checked'}> Skip an alert when less than a full hour is left before the square-off</label>
      <p class="bb-sum" id="bb-sum"></p><p class="note dn" id="bb-err" role="alert"></p>
      <div class="bb-act"><button type="button" class="btn" data-act="cancel">Cancel</button><button type="submit" class="btn primary"${w.error ? ' disabled' : ''}>Start paper session</button></div>`;
    sum(); $('bb-start').showModal();
  }
  function values() {
    const f = $('bb-form'), v = {}; f.querySelectorAll('input[name]').forEach(i => { if (i.type === 'radio') { if (i.checked) v[i.name] = i.value; } else v[i.name] = i.type === 'checkbox' ? i.checked : i.value.trim(); });
    return v;
  }
  function sum() {
    if (!$('bb-sum')) return;
    const v = values(), b = Number(String(v.opening_balance).replace(/,/g, '')), p = k => b * Number(v[k]) / 100;
    $('bb-sum').textContent = b > 0 ? `Per trade: at most ${rs(p('max_alloc_pct'))} and about ${rs(p('risk_pct'))} at risk. New entries stop after a loss of ${rs(p('daily_loss_pct'))} in the day.` : 'Type an opening balance to see the limits in rupees.';
  }

  // ------------------------------------------------------------------ commands
  async function send(body, done) {
    if (S.busy) return; S.busy = true;
    try { const r = await api('flow/bigbot', body); toast(r.note || 'Done'); if (done) done(); await load(); }
    catch (e) { if ($('bb-start').open) $('bb-err').textContent = e.message; else toast(e.message, false); }
    finally { S.busy = false; }
  }
  async function save(query) {
    try {
      const r = await api('flow/bigbot/export?' + query), a = document.createElement('a');
      a.href = URL.createObjectURL(new Blob(['\ufeff' + r.csv], {type: 'text/csv'})); a.download = r.filename; document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    } catch (e) { toast(e.message, false); }
  }
  const acts = {
    signin: () => Z.signIn(), start: form, settings: shown, cancel: () => $('bb-start').close(), closechart: () => $('bb-chart').close(), chart: b => chart(b.dataset.id),
    pause: () => send({action: 'pause'}), resume: () => send({action: 'resume'}),
    end() { if (S.armed > Date.now()) { S.armed = 0; send({action: 'end'}); } else { S.armed = Date.now() + 5000; head(); setTimeout(head, 5100); } },
    close: b => send({action: 'close', position: Number(b.dataset.id)}), recorder: b => send({action: 'recorder', on: !!b.dataset.on}),
    reconcile(b) { const i = document.querySelector(`[data-price="${CSS.escape(b.dataset.symbol)}"]`); const price = i.value.trim(); i.blur(); send({action: 'reconcile', symbol: b.dataset.symbol, price}); },
    async study() { await send({action: 'study'}); S.study = {...S.study, running: true}; draw(); setTimeout(loadStudy, 25000); },
    export: () => save(`kind=${S.kind}${S.scope === 'all' ? '' : '&session=' + encodeURIComponent(S.doc.session.id)}`), exportstudy: () => save('kind=study'),
  };

  async function load() {
    try { S.doc = await api('flow/bigbot' + (S.session ? '?session=' + encodeURIComponent(S.session) : '')); how(); draw(); }
    catch (e) {                                                // the radar above and the rivers below do not depend on this
      $('bb-state').textContent = 'NOT AVAILABLE'; $('bb-state').className = 'st fail';
      $('bb-say').textContent = `The paper bot's data could not be read (${e.message}). ${S.doc ? 'What you see below is from ' + hm(S.doc.now, true) + '.' : 'The rest of the page is not affected.'}`;
    }
  }
  async function loadStudy() { try { S.study = await api('flow/bigbot/study'); } catch (e) { S.study = {ready: false}; } if (S.study.running) setTimeout(loadStudy, 10000); if (S.tab === 'study') draw(); }
  function how() {
    if ($('bb-how').childElementCount) return;
    $('bb-how').innerHTML = `<p><b>Entry.</b> When the radar marks a fresh BIG alert, the bot waits for the first valid price after it, at most 45 seconds. It buys at the ask or sells at the bid, adds the slippage you set, and never uses the alert's own earlier price.</p>
      <p><b>Exit.</b> The stop is checked first, then the target, then the clock. A stop fills at the next real price, which can be worse than the stop. A target fills only when someone would really have traded there. Without a valid price nothing is filled, and the position stays visible.</p>
      <p><b>Size.</b> The number of shares is the largest that keeps the estimated loss at the stop inside your risk per trade and stays within every other limit. No borrowed money; a short sets aside its full value.</p>
      <table class="tbl"><tbody>${S.doc.rules.map(r => `<tr><td><b>${esc(r.name)}</b>${tag(r)}</td><td class="bb-why">${esc(r.words)}</td></tr>`).join('')}</tbody></table>`;
  }

  function wire() {
    const box = $('bigbot-panel');
    box.addEventListener('click', e => {
      const t = e.target.closest('[data-bt]'), s = e.target.closest('[data-sym]'), a = e.target.closest('[data-act]');
      if (t) { S.tab = t.dataset.bt; try { localStorage.setItem('india.bigbot.tab', S.tab); } catch { /* private mode */ } if (S.tab === 'study' && !S.study) loadStudy(); draw(); }
      else if (s && $('symbol')) { $('symbol').value = s.dataset.sym; $('interval').value = '15m'; $('symbol').dispatchEvent(new Event('change')); $('flow-panel').scrollIntoView({behavior: 'smooth'}); }
      else if (a && acts[a.dataset.act]) acts[a.dataset.act](a);
      else { const w = e.target.closest('[data-why]'); if (w) toast(w.dataset.why); }
    });
    box.addEventListener('change', e => {
      if (e.target.id === 'bb-session') { S.session = e.target.value; e.target.blur(); load(); }
      if (e.target.id === 'bb-kind') S.kind = e.target.value;
      if (e.target.id === 'bb-scope') S.scope = e.target.value;
      if (e.target.matches('[data-others]')) { S.others = e.target.checked; draw(); }
    });
    box.addEventListener('toggle', e => { const k = e.target.dataset && e.target.dataset.k; if (k) S.open[e.target.open ? 'add' : 'delete'](k); }, true);
    $('bb-form').addEventListener('input', sum);
    $('bb-form').addEventListener('submit', e => { e.preventDefault(); $('bb-err').textContent = ''; send({action: 'start', settings: values()}, () => { S.session = ''; $('bb-start').close(); }); });
  }

  frame(); wire(); load(); if (S.tab === 'study') loadStudy();
  Z.on(what => { if (what === 'auth') load(); });
  let last = 0;
  setInterval(() => {                                          // every 5 s while a session runs in market hours, else every 30 s
    if (document.hidden) return;
    const s = S.doc && S.doc.session, live = s && s.active && Date.now() / 1000 > s.opens_at - 900;
    if (Date.now() - last >= (live ? 4500 : 29500)) { last = Date.now(); load(); }
  }, 1000);
})();
