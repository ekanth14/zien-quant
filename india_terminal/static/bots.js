/* ZILLERS India Bots: SIP and grid paper wallets, and the momentum portfolio. */
(() => {
  const {$, money, esc, cls, stockLink, kv, table, api, toast} = Z;
  Z.header('BOTS');
  async function load() {
    if (!Z.signedIn()) {
      await Z.refresh();
      if (!Z.signedIn()) { $('wallets').innerHTML = '<p class="muted">Sign in to see your paper bots.</p>'; $('summary').innerHTML = ''; return; }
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
  // ---------------------------------------------------------------- momentum portfolio
  const WHY = {stop: '25 % under its price', trend: 'below its average', rank: 'left the best 24', stopped: 'portfolio stopped'};
  const day = d => d ? new Date(d.slice(0, 10) + 'T00:00:00').toLocaleDateString('en-IN', {day: 'numeric', month: 'short', year: 'numeric'}) : '—';
  let portfolio = null;
  function drawPortfolio() {
    const w = portfolio && portfolio.wallet, enough = !!w && w.days.length > 1;
    $('p-chart-box').hidden = !enough;
    if (!enough) return;
    const index = i => w.days.map(d => d[i] / w.days[0][i] * 100);
    ZP.lines($('p-chart'), [{values: index(2), color: '#8b919e', dash: '4 3'}, {values: index(1), color: '#2ee6a6', width: 2}],
      {h: 180, base: 100, labels: w.days.map(d => day(d[0]))});
  }
  function paintPortfolio(p) {
    portfolio = p;
    const w = p.wallet, r = p.ranking, idle = !w || (w.stopped && !w.lots.length);
    $('f-momentum').hidden = !idle; $('p-stop').hidden = !w || w.stopped;
    const tile = (k, v, c = '') => `<div><span>${k}</span><b class="${c}">${v}</b></div>`;
    $('p-tiles').innerHTML = !w ? '' : tile('WORTH', money(w.equity)) + tile('NET', `${money(w.net)} · ${Z.pct(w.net / w.budget)}`, cls(w.net)) +
      tile('NIFTY 50 SINCE THEN', Z.pct(w.nifty), w.nifty == null ? '' : cls(w.nifty)) + tile('CASH', money(w.cash)) + tile('CHARGES PAID', money(w.charges));
    const sells = w ? Object.entries(w.sells) : [], buys = w ? w.buys : [];
    $('p-note').textContent = !w ? 'Not started. It plans its first purchases on the next trading day, from the evening\'s closing prices, while the paper fleet runs.'
      : idle ? 'Stopped, and everything is sold. You can start it again.'
      : (w.days.length > 1 ? 'Green: the portfolio. Grey, dashed: the NIFTY 50. Both start at 100. ' : '') +
        (sells.length ? `To sell: ${sells.map(([s, why]) => `${s} (${WHY[why] || why})`).join(', ')}. ` : '') +
        (buys.length ? `To buy: ${buys.map(b => b.symbol).join(', ')}. ` : '') +
        (!sells.length && !buys.length ? (w.as_of ? `No orders waiting. Last looked at the closing prices of ${day(w.as_of)}.`
          : 'Started. The first purchases are planned while the paper fleet runs in market hours.') : '');
    $('p-lots').innerHTML = idle ? '' : table(['Stock', 'Sector', 'Bought', '#Shares', '#Paid', '#Price now', '#Worth', '#Net'], w.lots.map(l =>
      `<tr><td>${stockLink(l.symbol)}</td><td>${esc(l.sector)}</td><td>${day(l.opened)}</td><td class="num">${Z.num(l.qty)}</td><td class="num">${Z.num(l.entry, 2)}</td>` +
      `<td class="num">${Z.num(l.mark, 2)}</td><td class="num">${money(l.worth)}</td><td class="num ${cls(l.net)}">${money(l.net)}</td></tr>`), 'Nothing held yet.') +
      (w.closed.length ? '<p class="note">Latest sales</p>' + table(['Stock', 'Sold', 'Because', '#Shares', '#Paid', '#Got', '#Net'], w.closed.slice(-8).reverse().map(t =>
        `<tr><td>${stockLink(t.symbol)}</td><td>${day(t.closed)}</td><td>${esc(WHY[t.why] || t.why)}</td><td class="num">${Z.num(t.qty)}</td>` +
        `<td class="num">${Z.num(t.entry, 2)}</td><td class="num">${Z.num(t.exit, 2)}</td><td class="num ${cls(t.net)}">${money(t.net)}</td></tr>`)) : '');
    $('p-ranking').innerHTML = `<p class="note">${r.as_of ? `Closing prices of ${day(r.as_of)}: of ${Z.num(r.members)} shares, ${r.liquid} are traded enough and ${r.ranked} also rose without a jump.` : 'There are no daily prices yet.'}</p>` +
      table(['#Rank', 'Stock', 'Sector', '#Close', '#Score'], r.rows.map(x =>
        `<tr><td class="num">${x.rank}</td><td>${stockLink(x.symbol)}</td><td>${esc(x.sector)}</td><td class="num">${Z.num(x.close, 2)}</td><td class="num">${Z.num(x.score, 2)}</td></tr>`), 'Nothing qualifies.', true);
    drawPortfolio();
  }
  async function loadPortfolio() {
    const signed = Z.signedIn();
    $('p-ranking-box').hidden = !signed;
    if (!signed) {
      portfolio = null;
      for (const id of ['f-momentum', 'p-stop']) $(id).hidden = true;
      $('p-chart-box').hidden = true; $('p-tiles').innerHTML = $('p-lots').innerHTML = '';
      $('p-note').textContent = 'Sign in to start a momentum portfolio or see yours.';
      return;
    }
    try { paintPortfolio(await api('momentum')); } catch (e) { $('p-note').textContent = e.message; }
  }
  $('f-momentum').addEventListener('submit', async e => {
    e.preventDefault();
    try { await api('momentum', {action: 'start', budget: Number(new FormData(e.target).get('budget'))}); toast('Momentum portfolio started'); loadPortfolio(); }
    catch (err) { toast(err.message, false); }
  });
  $('p-stop').addEventListener('click', async () => {
    if (!confirm('Stop the momentum portfolio and sell all its paper shares at the next chance?')) return;
    try { await api('momentum', {action: 'stop'}); toast('Portfolio stopped. Its shares are sold while the market is open.'); loadPortfolio(); }
    catch (err) { toast(err.message, false); }
  });
  let resized = 0;
  addEventListener('resize', () => { clearTimeout(resized); resized = setTimeout(drawPortfolio, 150); });
  $('f-bot').addEventListener('submit', async e => {
    e.preventDefault();
    if (!Z.signedIn()) return Z.signIn();
    const b = Object.fromEntries(new FormData(e.target));
    b.symbol = b.symbol.trim().toUpperCase(); b.budget = Number(b.budget); b.step = Number(b.step) / 100;
    try { await api('bots', b); toast('Paper bot created'); load(); } catch (err) { toast(err.message, false); }
  });
  api('markets').then(m => { $('symbols').innerHTML = m.rows.filter(r => r.universe_rank).map(r => `<option value="${esc(r.symbol)}">`).join(''); }).catch(() => {});
  const loadAll = () => load().then(loadPortfolio);
  Z.on(what => what === 'units' && portfolio ? (load(), paintPortfolio(portfolio)) : loadAll());
  loadAll();
})();
