/* ZILLERS India P&L: the paper account, equity curve, periods, positions, trades, attribution, funnel, fills. */
(() => {
'use strict';
const {$, num, pct, share, money, when, esc, cls, stockLink, kv, table, api} = Z;
Z.header('P&L');
let r = null, chart = null, series = null;

function paint() {
  if (!r) return;
  if (w) review();
  const tax = Object.values(r.tax_years || {}).reduce((a, v) => a + (v.estimate || 0), 0);
  const unreal = r.net - r.realised;
  $('tiles').innerHTML = [['NAV', money(r.nav)], ['NET P&L', money(r.net), cls(r.net)], ['REALISED', money(r.realised), cls(r.realised)],
    ['UNREALISED', money(unreal), cls(unreal)], ['CASH', money(r.cash)], ['CHARGES PAID', money(r.charges)], ['WIN RATE', share(r.win_rate, 0)],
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

// ------------------------------------------------------------------ what worked
const NAMES = {book: 'Account', strategy: 'Rule', side: 'Side', product: 'Product', held: 'Held', ended: 'Ended by', reward: 'Planned gain per ₹1 of risk', day: 'Day'};
const SAY = {LONG: 'bought first', SHORT: 'sold short first', MIS: 'intraday (MIS)', CNC: 'delivery (CNC)'};
const say = v => SAY[v] || String(v).replace(/_/g, ' ');
let w = null, group = 'strategy';
const chosen = () => Object.fromEntries([...new FormData($('w-filters'))].filter(([k, v]) => v && k !== 'group'));
function filters() {
  const now = chosen(), pick = (name, list) => `<label class="muted">${NAMES[name]} <select name="${name}"><option value="">all</option>` +
    list.map(v => `<option value="${esc(v)}"${now[name] === v ? ' selected' : ''}>${esc(say(v))}</option>`).join('') + '</select></label>';
  $('w-filters').innerHTML = `<label class="muted">Sort into groups by <select name="group">${Object.entries(NAMES).map(([k, v]) => `<option value="${k}"${k === group ? ' selected' : ''}>${esc(v)}</option>`).join('')}</select></label>` +
    ['book', 'strategy', 'side', 'held'].map(k => pick(k, w.options[k])).join('') +
    `<label class="muted">From <input type="date" name="from" value="${esc(now.from || '')}"></label><label class="muted">To <input type="date" name="to" value="${esc(now.to || '')}"></label>`;
}
function review() {
  const t = w.total, tile = (k, v, c = '') => `<div><span>${k}</span><b class="${c}">${v}</b></div>`;
  $('w-tiles').innerHTML = !t.trades ? '' : tile('TRADES', `${t.trades} of ${w.of}`) + tile('WON', Z.share(t.won / t.trades, 0)) + tile('BEFORE CHARGES', money(t.gross), cls(t.gross)) + tile('CHARGES', money(t.charges)) +
    tile('AFTER CHARGES', money(t.net), cls(t.net)) + tile('AVERAGE TRADE', money(t.average), cls(t.average)) + tile('USUAL LENGTH', t.minutes < 600 ? `${t.minutes} min` : `${num(t.minutes / 1440, 1)} days`);
  $('w-groups').innerHTML = table([NAMES[group], '#Trades', '#Days', '#Won', '#Before charges', '#Charges', '#After charges', '#Average', 'Enough to judge?'], w.by[group].map(g =>
    `<tr><td>${esc(say(g.value))}</td><td class="num">${g.trades}</td><td class="num">${g.days}</td><td class="num">${Z.share(g.won / g.trades, 0)}</td><td class="num ${cls(g.gross)}">${money(g.gross)}</td><td class="num">${money(g.charges)}</td>` +
    `<td class="num ${cls(g.net)}">${money(g.net)}</td><td class="num ${cls(g.average)}">${money(g.average)}</td><td class="muted">${g.enough ? 'yes' : 'not yet'}</td></tr>`), w.of ? 'No trade fits these filters.' : 'No closed trades yet.', true);
  $('w-note').textContent = `A group needs ${w.enough[0]} trades on ${w.enough[1]} days before its average means much. ` +
    `Largest fall of the main account: ${Z.share(w.falls.day_to_day.share)} from one day's close to a later one, ${Z.share(w.falls.closed_trades.share)} counting closed trades only.`;
  $('w-costs').innerHTML = table(['Every purchase and sale worse by', '#After charges'], w.costs.worse.map(([x, net]) => `<tr><td>${num(x * 100, 2)} %</td><td class="num ${cls(net)}">${money(net)}</td></tr>`)) +
    `<p class="note">${w.costs.nothing_left == null ? 'These trades made no profit that worse prices could take away.' : `Nothing is left once each purchase and sale is ${num(w.costs.nothing_left * 100, 2)} % worse.`} Share counts and charges stay as they were.</p>`;
}
const REFUSED = {SECTOR_CAP: 'its sector is unknown', ALREADY_LONG: 'held already', CORRELATION: 'moves too much like a share you hold',
  SESSION: 'too late in the day', MARKET_CONTROLS: 'price moved, spread too wide or not safe to trade', DEBATE: 'the AI said no', META_LABEL_SKIP: 'the second model said no',
  OPEN_CAP: 'too many positions are open', DAILY_CAP: 'too many trades that day', INACTIVE: 'fleet stopped', LOSS_COOLDOWN: 'lost on it less than an hour before',
  REWARD_AFTER_CHARGES: 'experiment: too little gain after charges', OPEN_RISK: 'experiment: too much at risk already',
  LATE_IN_THE_DAY: 'experiment: after 13:00', LOW_REWARD: 'experiment: too little gain for the risk'};
async function loadRefused() {
  try {
    const {refused: f} = await api('pnl/signals'), result = g => `<td class="num">${g.signals}</td><td class="num">${g.ended}</td><td class="num">${g.ended ? Z.share(g.won / g.ended, 0) : '—'}</td>` +
      `<td class="num ${g.ended ? cls(g.average) : ''}">${pct(g.average)}</td></tr>`;
    $('w-refused').innerHTML = table(['Refused because', '#Signals', '#Ended', '#Won', '#Average after charges'], [...f.by.map(g => `<tr><td>${esc(REFUSED[g.why] || say(g.why.toLowerCase()))}</td>${result(g)}`),
      ...(f.all.signals ? [`<tr><td><b>All refused signals</b></td>${result(f.all)}`] : [])], 'No refused signal of the main account can be judged yet.') +
      '<p class="note">Each one is followed on 15-minute prices as if it had been bought as planned, with its stop and target. A signal with two reasons counts under both. A minus sign means that the refusal saved money.</p>' +
      `<h3>Is the AI worth asking?</h3>` + table(['Its answer', '#Signals', '#Ended', '#Won', '#Average after charges'], f.ai.all.signals ? [`<tr><td>Yes</td>${result(f.ai.approved)}`,
        `<tr><td>No</td>${result(f.ai.rejected)}`, `<tr><td><b>Every signal it was asked about</b></td>${result(f.ai.all)}`] : [], 'The AI has not judged any signal of the main account yet.') +
      `<p class="note">All of them followed in the same way, also those that a limit refused afterwards. ${f.ai.enough ? 'The AI helps if its yes did clearly better than its no.' :
        'Too few to tell: it takes at least 20 ended signals for each answer.'}</p>`;
  } catch (e) { $('w-refused').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
}
$('w-refused-box').addEventListener('toggle', e => { if (e.target.open) loadRefused(); });
async function loadReview() {
  try { w = await api('pnl/review?' + new URLSearchParams(chosen())); filters(); review(); }
  catch (e) { $('w-note').textContent = e.message; }
}
$('w-filters').addEventListener('change', e => { if (e.target.name === 'group') { group = e.target.value; review(); } else loadReview(); });
$('w-filters').addEventListener('submit', e => e.preventDefault());
document.addEventListener('click', async e => {
  const b = e.target.closest('[data-csv]');
  if (!b) return;
  try {
    const rows = b.dataset.csv === 'trades' ? (await api('pnl/review?' + new URLSearchParams(chosen()))).trades : (await api('pnl/signals')).rows;
    Z.saveCsv(`${b.dataset.csv}-${new Date().toISOString().slice(0, 10)}`, rows);
  } catch (err) { Z.toast(err.message, false); }
});

async function load() {
  await Z.refresh();
  if (!Z.maySee()) { $('tiles').innerHTML = '<p class="muted">Sign in to view your paper account.</p>'; return; }
  try { r = await api('pnl'); paint(); loadReview(); } catch (e) { $('tiles').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
}
Z.on(k => { if (k === 'units') paint(); else load(); });
load();
setInterval(() => { if (!document.hidden && Z.maySee()) load(); }, 30000);
})();
