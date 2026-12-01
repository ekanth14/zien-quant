/* ZILLERS India Markets: point-in-time screen over NSE quarterly results (after Qanat's two-date contract). */
(() => {
'use strict';
const {$, num, pct, esc, api, table, stockLink} = Z;
const when = t => new Date(t * 1000).toLocaleString('en-IN', {timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false});
$('pit-asof').value = new Date().toISOString().slice(0, 10);
async function run() {
  const b = $('pit-run'); b.disabled = true; b.textContent = 'SCREENING…';
  try {
    const d = await api('pit/screen?' + new URLSearchParams({as_of: $('pit-asof').value, q: $('pit-q').value, top: 100}));
    $('pit-out').innerHTML = `<p class="note">As of <b>${esc(d.as_of_date)}</b> · ${esc(d.clauses.join(' AND '))} · ${d.rows.length} of ${d.checked} stocks with published results pass.</p>` +
      table(['Stock', '#P/E', '#EPS TTM', '#Revenue YoY', '#Profit YoY', '#Net margin', 'Quarter', 'Published (IST)', 'Filing'], d.rows.map(r =>
        `<tr><td>${stockLink(r.symbol)}</td><td class="num">${r.pe == null ? '—' : num(r.pe, 1)}</td><td class="num">${r.eps_ttm == null ? '—' : num(r.eps_ttm, 2)}</td>` +
        `<td class="num">${pct(r.revenue_yoy, 1)}</td><td class="num">${pct(r.profit_yoy, 1)}</td><td class="num">${r.net_margin_ttm == null ? '—' : Z.share(r.net_margin_ttm, 1)}</td>` +
        `<td>${esc(r.period_end)} · ${esc(r.basis.slice(0, 4))}</td><td class="muted">${esc(when(r.published))}</td>` +
        `<td><a href="${esc(r.source)}" target="_blank" rel="noopener noreferrer">XBRL</a></td></tr>`), 'No stock passes these clauses on that date.', true);
  } catch (e) { $('pit-out').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
  finally { b.disabled = false; b.textContent = 'SCREEN'; }
}
$('pit-run').addEventListener('click', run);
})();
