/* Avyakta Bots: SIP and grid paper wallets. */
(() => {
  const {$, money, esc, cls, stockLink, kv, table, api, toast} = Z;
  Z.header('BOTS');
  async function load() {
    if (!Z.canView()) {
      await Z.refresh();
      if (!Z.canView()) {
        $('wallets').innerHTML = '<p class="muted">Sign in to see your paper bots.</p>';
        $('summary').innerHTML = '<p class="muted">Sign in to see the totals.</p>';
        return;
      }
    }
    try {
      const s = await api('bots');
      $('wallets').innerHTML = table(['Type', 'Stock', '#Invested', '#Shares', '#Equity', '#Net', '#Vs hold', '#Fills'], s.rows.map(b =>
        `<tr><td>${esc(b.kind)}</td><td>${stockLink(b.symbol)}</td><td class="num">${money(b.invested)}</td><td class="num">${b.qty}</td>` +
        `<td class="num">${money(b.equity)}</td><td class="num ${cls(b.net)}">${money(b.net)}</td><td class="num ${cls(b.vs_hold)}">${money(b.vs_hold)}</td><td class="num">${b.fills}</td></tr>`),
        'No paper bots yet.');
      const net = s.rows.reduce((a, b) => a + (b.net || 0), 0), vs = s.rows.reduce((a, b) => a + (b.vs_hold || 0), 0);
      $('summary').innerHTML = kv('Bots', s.rows.length) + kv('Total net', money(net), cls(net)) + kv('Total vs holding', money(vs), cls(vs)) +
        '<p class="note">"Vs hold" compares each bot with putting its whole wallet into the stock on day one.</p>';
    } catch (e) { $('wallets').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
  }
  $('f-bot').addEventListener('submit', async e => {
    e.preventDefault();
    if (!Z.signedIn()) return Z.signIn();
    const b = Object.fromEntries(new FormData(e.target));
    b.symbol = b.symbol.trim().toUpperCase(); b.budget = Number(b.budget); b.step = Number(b.step) / 100;
    try { await api('bots', b); toast('Paper bot created'); load(); } catch (err) { toast(err.message, false); }
  });
  api('markets').then(m => { $('symbols').innerHTML = m.rows.filter(r => r.universe_rank).map(r => `<option value="${esc(r.symbol)}">`).join(''); }).catch(() => {});
  Z.on(() => load());
  load();
})();
