/* ZILLERS India · Swing Lab: the universe-wide swing study (rule scorecard, model portfolio, where it worked, radar)
   and one stock's daily chart with every trade of a chosen rule. Reads /api/swing* (local archive only).
   Ported from market-lab's Swing Lab. */
(() => {
'use strict';
const {$, num, esc, api, table, when, toast} = Z;
Z.header('SWING');
const q = new URLSearchParams(location.search);
const st = {doc: null, open: null, radar: 'forming', chart: null, timer: null};
const cls = n => n == null ? '' : n >= 0 ? 'up' : 'dn';
const p2 = (v, d = 2) => v == null || !Number.isFinite(Number(v)) ? '—' : (v > 0 ? '+' : '') + Number(v).toFixed(d) + '%';
const f2 = (v, d = 2) => v == null || !Number.isFinite(Number(v)) ? '—' : Number(v).toFixed(d);
const day = t => t ? new Date(t * 1000).toLocaleDateString('en-IN', {timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short', year: '2-digit'}) : '—';
const symLink = s => `<b>${esc(s)}</b>`;

// ------------------------------------------------------------------------------------------------------ the study
async function load(refresh = false) {
  try {
    const d = await api('swing' + (refresh ? '?refresh=1' : ''));
    st.doc = d;
    paintStatus();
    if (d.available) { paintFacts(); paintRules(); paintModel(); paintProfile(); paintRadar(); fillRules(); }
    else ['rules', 'pf', 'prof', 'radar'].forEach(id => { $(id).innerHTML = '<p class="muted">The first study is running on the archive (a few minutes of CPU, no network). This page fills in by itself.</p>'; });
    if (refresh && d.status && d.status.note) toast(d.status.note, false);
    else if (refresh && d.status && d.status.started_now) toast('Study started');
    clearTimeout(st.timer);
    if (d.status && d.status.running) st.timer = setTimeout(load, 4000);
  } catch (e) { $('rules').innerHTML = `<p class="err">${esc(e.message)}</p>`; }
}

function paintStatus() {
  const s = st.doc.status || {}, b = $('run-state'), bar = $('progress');
  if (s.running) {
    b.className = 'badge run'; b.textContent = s.total ? `RUNNING ${s.done}/${s.total}` : 'RUNNING';
    bar.hidden = false; bar.firstElementChild.style.width = (s.total ? Math.round(100 * s.done / s.total) : 5) + '%';
  } else {
    bar.hidden = true;
    b.className = 'badge' + (s.error ? '' : ' ok');
    b.textContent = s.error ? 'LAST RUN FAILED' : st.doc.available ? 'UP TO DATE' : 'NOT RUN';
    b.title = s.error || '';
  }
}

function paintFacts() {
  const d = st.doc, m = d.market || {};
  const tile = (k, v, tip = '') => `<div title="${esc(tip)}"><span>${esc(k)}</span><b>${v}</b></div>`;
  $('facts').innerHTML = tile('Stocks tested', num(d.stocks), `of ${d.universe} in the universe; ${d.min_bars}+ daily bars needed`) +
    tile('Closed trades', num(d.trades), `${num(d.open_trades)} more still open`) + tile('Round-trip cost', f2(d.cost_pct, 3) + '%', 'CNC charges on ₹1 lakh + 0.05% slippage a side') +
    tile('First entry', esc(d.first_entry || '—')) + tile('Out-of-sample from', esc(d.cut || '—'), 'the last third of entry dates') +
    tile('Last session', esc(d.session || '—')) + tile('Built', esc(when(d.built)), `${d.seconds} s of CPU`);
  $('market').innerHTML = m.nifty_up == null ? '' : `Market filter now: NIFTY 50 ${num(m.nifty)} is <b class="${m.nifty_up ? 'up' : 'dn'}">${m.nifty_up ? 'above' : 'below'}</b> its 200-day average` +
    ` (daily close ${day(m.nifty_as_of)}). The candidate buys only while it is above.`;
}

function paintRules() {
  const rows = [];
  for (const r of st.doc.rules) {
    const b = r.best || {};
    rows.push(`<tr data-rule="${esc(r.rule)}"${st.open === r.rule ? ' class="sel"' : ''}><td>${r.working ? '<span class="badge ok">WORKING</span>' : ''}</td>` +
      `<td title="${esc(st.doc.descriptions[r.rule] || '')}"><b>${esc(r.rule)}</b> <span class="muted" style="font-size:10px">${r.kind === 'mr' ? 'mean rev.' : 'trend'}</span></td>` +
      `<td>${esc(b.exit_name || '—')}</td><td class="num">${num(b.n)}</td><td class="num">${f2(b.win, 1)}</td><td class="num ${cls(b.net)}">${p2(b.net)}</td>` +
      `<td class="num ${cls(b.R)}">${f2(b.R)}</td><td class="num">${f2(b.days, 1)}</td><td class="num ${cls(b.excess)}">${p2(b.excess)}</td>` +
      `<td class="num ${cls(b.is_net)}">${p2(b.is_net)}</td><td class="num ${cls(b.oos_net)}">${p2(b.oos_net)}</td><td class="num ${cls(b.oos_excess)}">${p2(b.oos_excess)}</td>` +
      `<td class="num" title="${esc(Object.entries(b.years || {}).map(([y, v]) => `${y}: ${p2(v)}`).join(' · '))}">${b.years ? `${b.years_up}/${Object.keys(b.years).length}` : '—'}</td></tr>`);
    if (st.open === r.rule) {
      for (const e of r.exits) rows.push(`<tr class="sub" data-rule="${esc(r.rule)}" data-exit="${esc(e.exit)}"><td></td><td class="muted">↳ show on chart</td><td>${esc(e.exit_name)}</td>` +
        `<td class="num">${num(e.n)}</td><td class="num">${f2(e.win, 1)}</td><td class="num ${cls(e.net)}">${p2(e.net)}</td><td class="num ${cls(e.R)}">${f2(e.R)}</td>` +
        `<td class="num">${f2(e.days, 1)}</td><td class="num ${cls(e.excess)}">${p2(e.excess)}</td><td class="num ${cls(e.is_net)}">${p2(e.is_net)}</td>` +
        `<td class="num ${cls(e.oos_net)}">${p2(e.oos_net)}</td><td class="num ${cls(e.oos_excess)}">${p2(e.oos_excess)}</td><td class="num">${e.years_up}/${Object.keys(e.years).length}</td></tr>`);
    }
  }
  $('rules').innerHTML = table(['', 'Rule', 'Best exit', '#Trades', '#Win %', '#Net / trade', '#Avg R', '#Days', '#Excess', '#In-sample', '#Out-of-sample', '#OOS excess', '#Years +'], rows, 'No trades yet.');
}
$('rules').addEventListener('click', e => {
  const r = e.target.closest('tr[data-rule]');
  if (!r) return;
  if (r.dataset.exit) { setChart(null, r.dataset.rule, r.dataset.exit); return; }
  st.open = st.open === r.dataset.rule ? null : r.dataset.rule;
  paintRules();
});

function paintModel() {
  const c = st.doc.candidate, m = c.model || {};
  $('pf-meta').textContent = c.label;
  if (!m.metrics) { $('pf').innerHTML = `<p class="muted">${esc(m.note || 'No model portfolio yet.')}</p>`; return; }
  const row = (name, x) => `<tr><td>${esc(name)}</td><td class="num ${cls(x.total)}">${p2(x.total, 1)}</td><td class="num ${cls(x.cagr)}">${x.cagr == null ? 'n/a' : p2(x.cagr, 1)}</td>` +
    `<td class="num dn">${p2(x.max_dd, 1)}</td><td class="num">${f2(x.sharpe)}</td></tr>`;
  const years = [...new Set([m.metrics, m.nifty, m.ew].flatMap(x => Object.keys(x.years || {})))].sort();
  $('pf').innerHTML =
    `<div class="bt3"><div><span>Since</span><b>${esc(m.start)}</b></div><div><span>Trades taken</span><b>${num(m.trades)}</b></div>` +
    `<div><span>Win rate</span><b>${f2(m.win, 1)}%</b></div><div><span>Still open</span><b>${num(m.open)}</b></div>` +
    `<div title="candidate trades skipped because NIFTY was below its 200-DMA, and their average net"><span>Skipped by filter</span><b>${num(m.skipped && m.skipped.n)} · ${p2(m.skipped && m.skipped.avg)}</b></div></div>` +
    `<div class="legend"><span><i style="background:#fff"></i>model (₹10 lakh, 10 slots)</span><span><i style="background:var(--amber)"></i>NIFTY 50</span><span><i style="background:var(--blue)"></i>equal-weight universe</span><span>rebased to 100</span></div>` +
    `<svg class="ch" id="pf-chart" role="img" aria-label="Model portfolio equity against NIFTY 50 and the equal-weight universe"></svg>` +
    table(['', '#Total', '#CAGR', '#Max drawdown', '#Sharpe'], [row('Model', m.metrics), row('NIFTY 50', m.nifty), row('Equal-weight', m.ew)]) +
    table(['Year', '#Model', '#NIFTY 50', '#Equal-weight'], years.map(y => `<tr><td>${y}</td>` +
      [m.metrics, m.nifty, m.ew].map(x => `<td class="num ${cls((x.years || {})[y])}">${p2((x.years || {})[y], 1)}</td>`).join('') + '</tr>')) +
    `<p class="note">${m.metrics.span_years < 1 ? 'Under a year of history: CAGR is not annualised. ' : ''}Entries at the next open, strongest 63-day relative strength first while a slot is free; marked to the close each session; CNC costs at every exit. The equal-weight universe carries the same survivorship bias as the test.</p>`;
  drawModel();
}
function drawModel() {
  const m = st.doc && st.doc.candidate && st.doc.candidate.model, svg = $('pf-chart');
  if (!m || !m.curve || !svg) return;
  const labels = m.curve.map(r => r[0]);
  ZP.lines(svg, [{values: m.curve_ew.map(r => r[1]), color: ZP.C.blue, width: 1.2}, {values: m.curve_nifty.map(r => r[1]), color: ZP.C.amber, width: 1.2},
                 {values: m.curve.map(r => r[1]), color: '#ffffff', width: 1.8}], {h: 200, base: 100, labels, fmt: v => v.toFixed(0)});
}

function paintProfile() {
  const c = st.doc.candidate, p = c.profile || {groups: {}};
  const groups = Object.entries(p.groups).map(([title, rows]) => `<div><h4>${esc(title.toUpperCase())}</h4>` +
    table(['Kind', '#Trades', '#Avg net', '#Win %'], rows.map(r => `<tr><td>${esc(r.k)}</td><td class="num">${r.n}</td><td class="num ${cls(r.avg)}">${p2(r.avg)}</td><td class="num">${f2(r.win, 1)}</td></tr>`),
          `No group with ${p.min_n}+ trades.`) + '</div>').join('');
  $('prof').innerHTML = `<p class="note">${num(p.trades)} closed candidate trades with the market filter on; groups need ${p.min_n}+ trades.</p><div class="groups">${groups}</div>` +
    `<h4 class="sh" style="margin-top:10px">BEST STOCKS FOR THE SYSTEM · 2+ trades</h4><div class="clickable" id="best">` +
    table(['Stock', 'Sector', '#Trades', '#Avg net', '#Total', '#Win %'], (c.best || []).map(r =>
      `<tr data-sym="${esc(r.sym)}"><td>${symLink(r.sym)}</td><td>${esc(r.sector || '—')}</td><td class="num">${r.n}</td><td class="num ${cls(r.avg)}">${p2(r.avg)}</td>` +
      `<td class="num ${cls(r.total)}">${p2(r.total, 1)}</td><td class="num">${f2(r.win, 0)}</td></tr>`), 'Not enough repeat trades yet.', true) + '</div>';
}
$('prof').addEventListener('click', e => { const r = e.target.closest('tr[data-sym]'); if (r) setChart(r.dataset.sym, st.doc.candidate.rule, st.doc.candidate.exit); });

function paintRadar() {
  const r = st.doc.radar || {}, counts = st.doc.radar_counts || {};
  document.querySelectorAll('#radar-tabs button').forEach(b => {
    b.classList.toggle('on', b.dataset.k === st.radar);
    b.textContent = {forming: 'FORMING', signals: 'SIGNALS', open: 'OPEN', recent: 'RECENT EXITS'}[b.dataset.k] + ` ${counts[b.dataset.k] ?? 0}`;
  });
  $('radar-meta').textContent = `${st.doc.candidate.label} · latest close ${st.doc.session || '—'}`;
  const rows = r[st.radar] || [];
  const base = x => `<td>${symLink(x.sym)}</td><td>${esc(x.sector || '—')}</td><td class="num">${x.rank ?? '—'}</td>`;
  const views = {
    forming: [['Stock', 'Sector', '#Rank', '#Close', '#Trigger', '#Distance', '#Stop', '#Target', '#Risk', '#RS vs NIFTY', '#From high', '#Volume needed'], x =>
      base(x) + `<td class="num">${num(x.close)}</td><td class="num">${num(x.trigger)}</td><td class="num">${p2(x.dist_pct)}</td><td class="num">${num(x.stop)}</td>` +
      `<td class="num">${num(x.target)}</td><td class="num">${f2(x.risk_pct, 1)}%</td><td class="num ${cls(x.rs63)}">${f2(x.rs63, 1)}</td><td class="num">${p2(x.from_high, 1)}</td><td class="num">${num(x.vol_need)}</td>`,
      'Tight near the 52-week high in an uptrend, waiting for a close above the trigger on 1.3× volume.'],
    signals: [['Stock', 'Sector', '#Rank', 'Fired', '#Close', '#Stop', '#Target', '#RS vs NIFTY', 'Market filter'], x =>
      base(x) + `<td>${day(x.t_sig)}</td><td class="num">${num(x.entry)}</td><td class="num">${num(x.stop)}</td><td class="num">${num(x.target)}</td>` +
      `<td class="num ${cls(x.rs63)}">${f2(x.rs63, 1)}</td><td>${x.mkt_up ? '<span class="up">on</span>' : '<span class="dn">off: skip</span>'}</td>`,
      'Fired on the latest close: the test would buy at the next open. Research only; nothing is ordered.'],
    open: [['Stock', 'Sector', '#Rank', 'Entered', '#Entry', '#Stop', '#Target', '#Last', '#Open P&L', '#Sessions'], x =>
      base(x) + `<td>${day(x.t_in)}</td><td class="num">${num(x.entry)}</td><td class="num">${num(x.stop)}</td><td class="num">${num(x.target)}</td>` +
      `<td class="num">${num(x.last)}</td><td class="num ${cls(x.unreal)}">${p2(x.unreal)}</td><td class="num">${x.days ?? '—'}</td>`,
      "The model's trades still open on the latest close (market filter on at entry)."],
    recent: [['Stock', 'Sector', '#Rank', 'Entered', 'Exited', '#Entry', '#Exit', '#Net', '#R', 'Why'], x =>
      base(x) + `<td>${day(x.t_in)}</td><td>${day(x.t_out)}</td><td class="num">${num(x.entry)}</td><td class="num">${num(x.exit)}</td>` +
      `<td class="num ${cls(x.net)}">${p2(x.net)}</td><td class="num ${cls(x.R)}">${f2(x.R)}</td><td>${esc(x.why || '')}</td>`,
      'Trades of the candidate that closed in the last 15 sessions.'],
  };
  const [head, fn, note] = views[st.radar];
  $('radar').innerHTML = `<p class="note">${esc(note)}</p>` + table(head, rows.map(x => `<tr data-sym="${esc(x.sym)}">${fn(x)}</tr>`), 'Nothing here on the latest close.', true);
}
$('radar-tabs').addEventListener('click', e => { const b = e.target.closest('button'); if (b && st.doc) { st.radar = b.dataset.k; paintRadar(); } });
$('radar').addEventListener('click', e => { const r = e.target.closest('tr[data-sym]'); if (r) setChart(r.dataset.sym, st.doc.candidate.rule, st.doc.candidate.exit); });
$('refresh').addEventListener('click', () => load(true));

// ------------------------------------------------------------------------------------------------------ one stock
const EXIT_OK = (rule, ex) => ex !== 'mr5' || ((st.doc.rules || []).find(r => r.rule === rule) || {}).kind === 'mr';   // the 5-SMA exit is for mean reversion
function fillRules(sel) {
  const d = st.doc;
  if (!d || !d.list) return;
  const rule = sel || $('c-rule').value || d.candidate.rule;
  $('c-rule').innerHTML = d.list.map(r => `<option${r === rule ? ' selected' : ''}>${esc(r)}</option>`).join('');
  fillExits();
}
function fillExits(sel) {
  const d = st.doc, rule = $('c-rule').value, cur = sel || $('c-exit').value || (rule === d.candidate.rule ? d.candidate.exit : 'trail3');
  const ok = Object.keys(d.exits).filter(e => EXIT_OK(rule, e));
  $('c-exit').innerHTML = ok.map(e => `<option value="${e}"${e === cur ? ' selected' : ''}>${esc(d.exits[e])}</option>`).join('');
}
$('c-rule').addEventListener('change', () => fillExits());
$('c-form').addEventListener('submit', e => { e.preventDefault(); setChart($('c-sym').value, $('c-rule').value, $('c-exit').value); });

async function setChart(sym, rule, exit) {
  sym = (sym || $('c-sym').value || 'RELIANCE').trim().toUpperCase();
  if (!/^[A-Z0-9&-]{1,24}$/.test(sym)) return toast('Enter an NSE symbol', false);
  $('c-sym').value = sym;
  if (rule && st.doc) { fillRules(rule); if (exit) fillExits(exit); }
  const p = new URLSearchParams({symbol: sym});
  if (rule) p.set('rule', rule);
  if (exit) p.set('exit', exit);
  history.replaceState(null, '', '/swing?' + p);
  $('c-trades').innerHTML = '<p class="muted wait">Loading…</p>';
  try {
    st.chart = await api('swing/trades?' + p);
    paintChart();
    if (rule || exit) $('chart-panel').scrollIntoView({behavior: 'smooth', block: 'start'});
  } catch (e) { st.chart = null; $('c-chart').replaceChildren(); $('c-state').innerHTML = ''; $('c-trades').innerHTML = `<p class="err">${esc(e.message)}</p>`; }
}

function paintChart() {
  const c = st.chart, s = c.summary;
  $('c-title').textContent = `${c.symbol} · ${c.rule.toUpperCase()}`;
  $('c-meta').textContent = `${c.exit_name} · ${c.description || ''} · cost ${f2(c.cost_pct, 3)}% a round trip`;
  if (st.doc) { fillRules(c.rule); fillExits(c.exit); }
  drawChart();
  const sv = c.state;
  $('c-state').innerHTML = sv ? `<div class="state"><b>VCP setup: ${esc(sv.state)}</b> · close ${num(sv.close)}` +
    (sv.trigger ? ` · trigger ${num(sv.trigger)} (${p2(sv.dist_pct)}) · stop ${num(sv.stop)} · target ${num(sv.target)} · risk ${f2(sv.risk_pct, 1)}%` : '') +
    (sv.entry && !sv.trigger ? ` · ${sv.state === 'SIGNAL' ? 'fired on this close; buys at the next open near' : 'entry'} ${num(sv.entry)} · stop ${num(sv.stop)} · target ${num(sv.target)} · risk ${f2(sv.risk_pct, 1)}%` : '') +
    ` · uptrend ${sv.trend ? 'yes' : 'no'} · tight ${sv.tight ? 'yes' : 'no'} · near high ${sv.near_high ? 'yes' : 'no'} · market filter ${sv.mkt_up ? 'on' : 'off'}</div>` : '';
  const rows = c.trades.slice().reverse().map(t => `<tr><td>${esc(t.status)}</td><td>${day(t.t_in || t.t_sig)}</td><td>${t.t_out ? day(t.t_out) : '—'}</td>` +
    `<td class="num">${num(t.entry)}</td><td class="num">${num(t.stop)}</td><td class="num">${num(t.target)}</td><td class="num">${num(t.exit)}</td>` +
    `<td class="num ${cls(t.net)}">${p2(t.net)}</td><td class="num ${cls(t.R)}">${f2(t.R)}</td><td class="num">${t.days ?? '—'}</td><td>${esc(t.why || '')}</td><td>${t.mkt_up ? 'on' : 'off'}</td></tr>`);
  $('c-trades').innerHTML = `<div class="bt3"><div><span>Closed trades</span><b>${s.n}</b></div><div><span>Win rate</span><b>${f2(s.win, 1)}%</b></div>` +
    `<div><span>Avg R</span><b class="${cls(s.avg_R)}">${f2(s.avg_R)}</b></div><div><span>Total R</span><b class="${cls(s.total_R)}">${f2(s.total_R, 1)}</b></div>` +
    `<div><span>Sum of net %</span><b class="${cls(s.net)}">${p2(s.net, 1)}</b></div></div>` +
    table(['Status', 'Entry', 'Exit', '#Entry', '#Stop', '#Target', '#Exit', '#Net', '#R', '#Sessions', 'Why', 'Market'], rows, 'This rule never fired on this stock.', true);
}

function drawChart() {
  const c = st.chart, svg = $('c-chart');
  if (!c || !svg) return;
  const bars = c.bars, vis = c.trades.filter(t => (t.j_chart ?? t.i_chart) >= 0);
  const extra = vis.flatMap(t => [t.stop, t.target]).filter(v => v != null);
  const lo = Math.min(...bars.map(b => b.l)), hi = Math.max(...bars.map(b => b.h));
  const s = ZP.candles(svg, bars, {h: 360, extra: extra.filter(v => v > lo - (hi - lo) * .3 && v < hi + (hi - lo) * .3)});
  if (!s) return;
  const {el, C} = ZP;
  const clampY = v => s.Y(Math.min(s.hi, Math.max(s.lo, v)));
  for (const t of vis) {
    if (t.status === 'SIGNAL') {
      const x = s.X(t.i_chart);
      el('path', {d: `M${x},${s.Y(t.entry) - 14} l5,6 l-5,6 l-5,-6 z`, fill: C.amber}, svg);
      ZP.level(svg, s, t.stop, C.red, 'signal stop');
      if (t.target) ZP.level(svg, s, t.target, C.green, 'signal target');
      continue;
    }
    const a = Math.max(0, t.ie_chart), b = Math.max(a, t.j_chart);
    const x0 = s.X(a) - s.step / 2, x1 = s.X(b) + s.step / 2, w = Math.max(2, x1 - x0);
    if (t.target != null) el('rect', {x: x0, y: clampY(t.target), width: w, height: Math.abs(clampY(t.entry) - clampY(t.target)), fill: C.green, 'fill-opacity': .14}, svg);
    el('rect', {x: x0, y: clampY(t.entry), width: w, height: Math.abs(clampY(t.stop) - clampY(t.entry)), fill: C.red, 'fill-opacity': .14}, svg);
    el('line', {x1: x0, x2: x1, y1: clampY(t.entry), y2: clampY(t.exit), stroke: '#fff', 'stroke-width': 1.2, opacity: .8}, svg);
    if (t.ie_chart >= 0) el('path', {d: `M${s.X(t.ie_chart)},${clampY(t.entry) + 4} l4,7 l-8,0 z`, fill: '#fff'}, svg);
    el('circle', {cx: s.X(b), cy: clampY(t.exit), r: 3.2, fill: t.status === 'OPEN' ? C.amber : (t.net >= 0 ? C.green : C.red)}, svg);
  }
}

ZP.onResize(() => { drawChart(); drawModel(); });
(async () => {
  await load();
  setChart(q.get('symbol') || 'RELIANCE', q.get('rule'), q.get('exit'));
})();
})();
