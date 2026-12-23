/* ZILLERS India Markets: every NSE EQ stock with price, change, turnover, delivery %, 52-week range. */
(() => {
'use strict';
const {$, num, pct, share, money, when, esc, cls, stockLink, table, api} = Z;
Z.header('MARKETS');
let rows = [], shown = 300;

function filtered() {
  const term = $('search').value.trim().toUpperCase(), sector = $('sector').value, f = $('filter').value, sort = $('sort').value;
  const out = rows.filter(r => (r.symbol + ' ' + (r.name || '')).toUpperCase().includes(term) && (sector === 'All' || r.sector === sector) &&
    (f !== 'universe' || r.universe_rank) && (f !== 'fo' || r.fo === true) && (f !== 'nifty' || r.nifty_member === true) &&
    (f !== 'clean' || r.surveillance === false));
  const key = {change: 'change', turnover: 'turnover', delivery: 'delivery_pct'}[sort];
  if (sort === 'symbol') out.sort((a, b) => a.symbol.localeCompare(b.symbol));
  else if (sort === 'rank') out.sort((a, b) => (a.universe_rank || 1e9) - (b.universe_rank || 1e9));
  else out.sort((a, b) => (b[key] ?? -Infinity) - (a[key] ?? -Infinity));
  return out;
}

function paint() {
  const list = filtered();
  const ch = list.map(r => r.change).filter(v => v != null);
  const adv = ch.filter(v => v > 0).length, dec = ch.filter(v => v < 0).length;
  $('breadth').innerHTML = `<div><span>STOCKS</span><b>${num(list.length)}</b></div>` +
    `<div><span>ADVANCING / DECLINING</span><b><i class="up" style="font-style:normal">${adv}</i> / <i class="dn" style="font-style:normal">${dec}</i></b></div>` +
    `<div><span>A/D RATIO</span><b>${dec ? num(adv / dec, 2) : '—'}</b></div>` +
    `<div><span>MEDIAN CHANGE</span><b class="${cls(median(ch))}">${pct(median(ch))}</b></div>`;
  const body = list.slice(0, shown).map(r => `<tr><td class="num">${r.universe_rank ?? '—'}</td><td>${stockLink(r.symbol)}</td>` +
    `<td>${esc((r.name || '').slice(0, 34))}</td><td class="num">${money(r.price)}</td><td class="num ${cls(r.change)}">${pct(r.change)}</td>` +
    `<td class="num">${money(r.turnover)}</td><td class="num">${r.delivery_pct == null ? '—' : num(r.delivery_pct, 1) + '%'}</td>` +
    `<td class="num">${money(r.high52)}</td><td class="num">${money(r.low52)}</td><td>${esc(r.sector || '—')}</td>` +
    `<td>${r.fo ? 'F&amp;O' : ''}</td><td>${r.surveillance === true ? '<span class="warn">ASM/GSM</span>' : r.surveillance === false ? 'clear' : '—'}</td>` +
    `<td class="muted">${esc(when(r.as_of))}</td></tr>`);
  $('wrap').innerHTML = table(['#Rank', 'Symbol', 'Company', '#Price', '#Change', '#Turnover', '#Delivery', '#52w high', '#52w low', 'Sector', 'F&O', 'Surveillance', 'As of'],
    body, 'No matching stocks.', true);
  $('more').innerHTML = list.length > shown ? `Showing ${shown} of ${num(list.length)}. <a href="#" id="show-more">Show 300 more</a>` : '';
  const m = $('show-more');
  if (m) m.addEventListener('click', e => { e.preventDefault(); shown += 300; paint(); });
}
function median(v) { if (!v.length) return null; const s = [...v].sort((a, b) => a - b); return s[Math.floor(s.length / 2)]; }

async function load() {
  try {
    rows = (await api('markets')).rows;
    const sectors = ['All', ...new Set(rows.map(r => r.sector).filter(Boolean).sort())];
    const cur = $('sector').value || 'All';
    $('sector').innerHTML = sectors.map(s => `<option${s === cur ? ' selected' : ''}>${esc(s)}</option>`).join('');
    const u = rows.filter(r => r.universe_rank).length;
    $('meta').textContent = `NSE cash equities · ${num(rows.length)} listed · ${num(u)} in the top-2,000 universe`;
    paint();
  } catch (e) { $('wrap').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
}
async function flows() {
  try {
    const f = await api('flows'), l = f.latest || {};
    const cr = v => v == null ? '—' : (v >= 0 ? '+' : '−') + '₹' + num(Math.abs(v), 0) + ' Cr';
    $('flows').innerHTML = `<div><span>SESSION</span><b>${esc(l.day || '—')}</b></div>` +
      `<div><span>FII / FPI NET</span><b class="${cls(l.FII && l.FII.net)}">${cr(l.FII && l.FII.net)}</b></div>` +
      `<div><span>DII NET</span><b class="${cls(l.DII && l.DII.net)}">${cr(l.DII && l.DII.net)}</b></div>`;
    $('flow-meta').textContent = `${f.source} · ${f.rows.length} session(s) collected · analytics only`;
    $('flow-hist').innerHTML = f.rows.length > 1 ? table(['Session', '#FII net', '#DII net'], f.rows.slice().reverse().map(r =>
      `<tr><td>${esc(r.day)}</td><td class="num ${cls(r.FII && r.FII.net)}">${cr(r.FII && r.FII.net)}</td><td class="num ${cls(r.DII && r.DII.net)}">${cr(r.DII && r.DII.net)}</td></tr>`)) :
      '<p class="note">History builds by one session a day from when collection started.</p>';
  } catch (e) { $('flows').innerHTML = `<p class="muted">FII/DII data unavailable (${esc(e.message)})</p>`; }
}

// The server answers at once with what it has and reads NSE in the background, so ask again soon while it is reading.
async function indices() {
  let soon = false;
  if (!document.hidden) {
    try { const d = await api('indices'); soon = d.reading; paintIndices(d); }
    catch (e) { $('idx-out').innerHTML = `<p class="muted">Index data unavailable (${esc(e.message)})</p>`; }
  }
  setTimeout(indices, soon ? 2500 : 60000);
}
function paintIndices(d) {
  if (!d.rows.length) {
    $('idx-out').innerHTML = d.reading ? '<p class="muted"><span class="wait">Reading NSE\'s indices…</span></p>'
      : '<p class="muted">NSE can\'t be reached right now. ZILLERS tries again by itself.</p>';
    return;
  }
  const day = new Date(d.day + 'T00:00:00').toLocaleDateString('en-IN', {day: 'numeric', month: 'short', year: 'numeric'});
  $('idx-meta').textContent = (d.live ? `NSE, ${when(d.live)}, 1 to 3 minutes late · P/E, P/B and yield of ${day}` : `NSE closing values of ${day}`) +
    (d.problem && !d.reading ? ' · the last update failed' : '') + ' · information only';
  const nifty = d.rows.find(r => r.name === 'Nifty 50'), tile = (name, value, change, note = '') =>
    `<div><span>${name}</span><b>${value}${change === undefined ? '' : ` <i class="${cls(change)}" style="font-style:normal;font-size:12px">${pct(change)}</i>`}</b>` +
    `<p class="note" style="margin:2px 0 0">${note}</p></div>`;
  const above = (v, since) => v == null ? '' : `Higher than on ${share(v, 0)} of days ${since}`;
  $('idx-tiles').innerHTML = tile('NIFTY 50', num(nifty && nifty.last, 2), nifty && nifty.change) +
    (d.vix ? `<div><span>INDIA VIX</span><b>${num(d.vix.last, 2)} <i class="muted" style="font-style:normal;font-size:12px">${pct(d.vix.change)}</i></b>` +
      `<p class="note" style="margin:2px 0 0">${above(d.vix.above, 'in the past year')}</p></div>` : '') +
    tile('NIFTY 50 P/E', num(nifty && nifty.pe, 2), undefined, d.valuation ? above(d.valuation.above, 'since ' +
      new Date(d.valuation.since + 'T00:00:00').toLocaleDateString('en-IN', {month: 'short', year: 'numeric'})) : '') +
    tile('NIFTY 50 DIVIDEND YIELD', share(nifty && nifty.yield, 2));
  const move = v => `<td class="num ${cls(v)}">${pct(v)}</td>`;
  const row = r => `<tr><td>${esc(r.name)}</td><td class="num">${num(r.last, 2)}</td>${move(r.change)}${move(r.w1)}${move(r.m1)}${move(r.y1)}` +
    `<td class="num">${num(r.pe, 1)}</td><td class="num">${num(r.pb, 2)}</td><td class="num">${share(r.yield, 2)}</td></tr>`;
  const sectors = d.rows.filter(r => r.group === 'Sector').sort((a, b) => (b.change ?? -9) - (a.change ?? -9));
  $('idx-out').innerHTML = table(['Index', '#Value', d.live ? '#Today' : '#That day', '#1 week', '#1 month', '#1 year', '#P/E', '#P/B', '#Yield'],
    [...d.rows.filter(r => r.group === 'Market').map(row), '<tr><td class="muted" colspan="9">Sectors, best move first</td></tr>', ...sectors.map(row)], '', true);
}
indices();
flows();
for (const id of ['search', 'sector', 'filter', 'sort']) $(id).addEventListener('input', () => { shown = 300; paint(); });
Z.on(k => { if (k === 'units') paint(); });
load();
setInterval(() => { if (!document.hidden && !document.activeElement.matches('input,select')) load(); }, 60000);
})();
