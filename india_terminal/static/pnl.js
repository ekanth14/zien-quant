/* ZILLERS India P&L: the paper account, equity curve, periods, positions, trades, attribution, funnel, fills. */
(() => {
'use strict';
const {$, num, pct, money, when, esc, cls, stockLink, kv, table, api} = Z;
Z.header('P&L');
let r = null, chart = null, series = null;

function paint() {
  if (!r) return;
  const tax = Object.values(r.tax_years || {}).reduce((a, v) => a + (v.estimate || 0), 0);
  const unreal = r.net - r.realised;
  $('tiles').innerHTML = [['NAV', money(r.nav)], ['NET P&L', money(r.net), cls(r.net)], ['REALISED', money(r.realised), cls(r.realised)],
    ['UNREALISED', money(unreal), cls(unreal)], ['CASH', money(r.cash)], ['CHARGES PAID', money(r.charges)], ['WIN RATE', pct(r.win_rate, 0)],
    ['BREAK-EVEN WIN RATE', pct(r.break_even, 0)], ['TAX ESTIMATE', money(tax)]]
    .map(([k, v, c = '']) => `<div><span>${esc(k)}</span><b class="${c}">${esc(v)}</b></div>`).join('');
  const el = $('equity');
  if (r.equity.length) {
    if (!chart) {
      chart = LightweightCharts.createChart(el, {width: el.clientWidth, height: el.clientHeight, layout: {background: {color: 'transparent'}, textColor: '#8b919e',
        fontFamily: 'Consolas, monospace', fontSize: 10, attributionLogo: false}, grid: {vertLines: {color: 'rgba(220,225,235,0.05)'}, horzLines: {color: 'rgba(220,225,235,0.05)'}},
        rightPriceScale: {borderColor: 'rgba(220,225,235,0.16)'}, timeScale: {borderColor: 'rgba(220,225,235,0.16)'}});
      new ResizeObserver(() => chart.applyOptions({width: el.clientWidth})).observe(el);
      series = chart.addAreaSeries({lineColor: '#2ee6a6', topColor: 'rgba(46,230,166,.25)', bottomColor: 'rgba(46,230,166,0)', lineWidth: 2});
    }
    series.setData(r.equity.map(d => ({time: d.day, value: d.last})));
    chart.timeScale().fitContent();
    let peak = r.equity[0].opening, dd = 0;
    for (const d of r.equity) { dd = Math.max(dd, 1 - d.low / peak); peak = Math.max(peak, d.high); }
    $('eq-note').innerHTML = kv('Peak-to-trough drawdown', pct(-dd, 1), 'dn');
  } else { el.style.height = 'auto'; el.innerHTML = '<p class="muted">No account marks yet: the paper fleet records one each session.</p>'; }
  const today = new Intl.DateTimeFormat('en-CA', {timeZone: 'Asia/Kolkata'}).format(new Date());
  const ago = d => new Date(Date.now() - d * 86400000).toISOString().slice(0, 10);
  const fy = (Number(today.slice(0, 4)) - (Number(today.slice(5, 7)) < 4 ? 1 : 0)) + '-04-01';
  $('periods').innerHTML = table(['Period', '#Closed trades', '#Realised net'], [['Today', today], ['7 days', ago(6)], ['30 days', ago(29)], ['Financial year', fy], ['All', '']]
    .map(([n, start]) => { const t = r.trades.filter(x => x.closed >= start), s = t.reduce((a, x) => a + x.net, 0);
      return `<tr><td>${n}</td><td class="num">${t.length}</td><td class="num ${cls(s)}">${money(s)}</td></tr>`; }));
  $('tax').innerHTML = table(['FY', '#Short-term', '#Long-term', '#Intraday (business)', '#Estimate'], Object.entries(r.tax_years || {}).map(([y, v]) =>
    `<tr><td>${y}-${String(Number(y) + 1).slice(2)}</td><td class="num">${money(v.short)}</td><td class="num">${money(v.long)}</td><td class="num">${money(v.business)}</td><td class="num">${money(v.estimate)}</td></tr>`),
    'No closed trades yet.') + '<p class="note">STCG / LTCG estimate only; intraday (MIS) profit is business income and needs your own tax inputs.</p>';
  $('positions').innerHTML = table(['Stock', 'Product', '#Qty', '#Entry', '#Mark', '#Unrealised', '#To stop', '#To target', 'Tier'], r.positions.map(p => {
    const u = (p.mark - p.entry) * p.qty - (p.buy_fee || 0);
    return `<tr><td>${stockLink(p.symbol)}</td><td>${esc(p.product || '—')}</td><td class="num">${p.qty}</td><td class="num">${money(p.entry)}</td><td class="num">${money(p.mark)}</td>` +
      `<td class="num ${cls(u)}">${money(u)}</td><td class="num">${pct(p.stop / p.mark - 1, 1)}</td><td class="num">${pct(p.target / p.mark - 1, 1)}</td><td>${esc(p.tier)}</td></tr>`;
  }), 'No open paper positions.');
  $('trades').innerHTML = table(['Stock', 'Opened', 'Closed', 'Exit reason', 'Tier', '#Charges', '#Net'], r.trades.slice().reverse().slice(0, 200).map(t =>
    `<tr><td>${stockLink(t.symbol)}</td><td class="muted">${esc((t.opened || '').slice(0, 16))}</td><td class="muted">${esc((t.closed || '').slice(0, 16))}</td>` +
    `<td>${esc(t.reason)}</td><td>${esc(t.tier)}</td><td class="num">${money(t.charges)}</td><td class="num ${cls(t.net)}">${money(t.net)}</td></tr>`), 'No closed trades yet.', true);
  $('by').innerHTML = table(['Group', 'Value', '#Net'], Object.entries(r.by || {}).flatMap(([g, o]) => Object.entries(o).map(([k, v]) =>
    `<tr><td>${esc(g)}</td><td>${esc(k)}</td><td class="num ${cls(v)}">${money(v)}</td></tr>`)), 'No closed trades yet.');
  const meta = [];
  for (const key of ['thx02_p', 'laya_p']) for (const take of [true, false]) {
    const t = r.trades.filter(x => x.meta && x.meta[key] != null && (x.meta[key] >= .5) === take);
    meta.push(`<tr><td>${key === 'thx02_p' ? 'THX-02' : 'Laya'}</td><td>${take ? 'take' : 'skip'}</td><td class="num">${t.length}</td>` +
      `<td class="num">${t.length ? money(t.reduce((a, x) => a + x.net, 0) / t.length) : '—'}</td></tr>`);
  }
  $('meta').innerHTML = table(['Model', 'Said', '#Trades', '#Mean net'], meta) + '<p class="note">Enforce the filter only once at least 100 closed trades show skipped trades doing clearly worse than taken ones.</p>';
  $('funnel').innerHTML = table(['Event', '#Count'], Object.entries({...r.funnel, ...r.vetoes}).map(([k, v]) => `<tr><td>${esc(k)}</td><td class="num">${v}</td></tr>`), 'No fleet events yet.');
  $('fills').innerHTML = table(['Stock', 'Side', '#Qty', '#Price', '#Charges', 'Breakdown'], r.fills.slice(-60).reverse().map(f =>
    `<tr><td>${stockLink(f.symbol)}</td><td>${esc(f.side)}</td><td class="num">${f.qty}</td><td class="num">${money(f.price)}</td><td class="num">${money(f.charges.total)}</td>` +
    `<td class="muted">${esc(Object.entries(f.charges).filter(([k]) => k !== 'total').map(([k, v]) => `${k} ${money(v)}`).join(' · '))}</td></tr>`), 'No fills yet.', true);
}

async function load() {
  await Z.refresh();
  if (!Z.signedIn()) { $('tiles').innerHTML = '<p class="muted">Sign in to view your paper account.</p>'; return; }
  try { r = await api('pnl'); paint(); } catch (e) { $('tiles').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
}
Z.on(k => { if (k === 'units') paint(); else load(); });
load();
setInterval(() => { if (!document.hidden && Z.signedIn()) load(); }, 30000);
})();
