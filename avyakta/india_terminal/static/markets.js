/* Avyakta Markets: every NSE EQ stock with price, change, turnover, delivery %, 52-week range. */
(() => {
'use strict';
const {$, num, pct, money, when, esc, cls, stockLink, table, api} = Z;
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
    `<div><span>ADVANCING / DECLINING</span><b><span class="up">${adv}</span> / <span class="dn">${dec}</span></b></div>` +
    `<div><span>A/D RATIO</span><b>${dec ? num(adv / dec, 2) : '—'}</b></div>` +
    `<div><span>MEDIAN CHANGE</span><b class="${cls(median(ch))}">${pct(median(ch))}</b></div>`;
  const body = list.slice(0, shown).map(r => `<tr><td class="num">${r.universe_rank ?? '—'}</td><td>${stockLink(r.symbol)}</td>` +
    `<td>${esc((r.name || '').slice(0, 34))}</td><td class="num">${money(r.price)}</td><td class="num ${cls(r.change)}">${pct(r.change)}</td>` +
    `<td class="num">${money(r.turnover)}</td><td class="num">${r.delivery_pct == null ? '—' : num(r.delivery_pct, 1) + '%'}</td>` +
    `<td class="num">${money(r.high52)}</td><td class="num">${money(r.low52)}</td><td>${esc(r.sector || '—')}</td>` +
    `<td>${r.fo ? 'F&amp;O' : ''}</td><td>${r.surveillance === true ? '<span class="warn">ASM/GSM</span>' : r.surveillance === false ? 'clear' : '—'}</td>` +
    `<td class="num">${r.leverage ? num(r.leverage, 2) + '×' : '—'}</td><td class="muted">${r.leverage_checked_at ? esc(r.leverage_checked_at.slice(0, 16).replace('T', ' ')) : '—'}</td><td class="muted">${esc(when(r.as_of))}</td></tr>`);
  $('wrap').innerHTML = table(['#Rank', 'Symbol', 'Company', '#Price', '#Change', '#Turnover', '#Delivery', '#52w high', '#52w low', 'Sector', 'F&O', 'Surveillance', '#Leverage', 'Leverage checked', 'As of'],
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
    const at = rows.reduce((a, r) => Math.max(a, r.as_of || 0), 0);
    $('meta').textContent = `NSE cash equities · ${num(rows.length)} with verified Zerodha MIS leverage above 3× · prices ${at ? 'up to ' + when(at) : 'not loaded yet'} · leverage checked ${rows.find(r => r.leverage_checked_at)?.leverage_checked_at?.slice(0, 16).replace('T', ' ') || 'not yet'} IST`;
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
flows();
for (const id of ['search', 'sector', 'filter', 'sort']) $(id).addEventListener('input', () => { shown = 300; paint(); });
Z.on(k => { if (k === 'units') paint(); });
load();
setInterval(() => { if (!document.hidden && !document.activeElement.matches('input,select')) load(); }, 60000);
})();
