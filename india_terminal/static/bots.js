/* ZILLERS India Bots: SIP and grid paper wallets, the intraday book, the Big Player Bot, the fast desk and the paper portfolios. */
(() => {
  const {$, money, esc, cls, stockLink, kv, table, api, toast} = Z;
  Z.header('BOTS');
  async function load() {
    if (!Z.maySee()) {
      await Z.refresh();
      if (!Z.maySee()) { $('wallets').innerHTML = '<p class="muted">Sign in to see your paper bots.</p>'; $('summary').innerHTML = ''; return; }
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
  // ---------------------------------------------------------------- intraday book
  const ENDED = {stop: 'stop', target: 'target', square_off: 'end of the day', time: 'end of its time', stopped: 'book stopped', manual: 'closed by you'};
  const SIDE = {LONG: 'Bought first', SHORT: 'Sold short'};
  // Replayed on this archive's 15-minute prices: entry at the next open, 0.02 % lost on every fill, Rs 2 lakh a trade. docs/INTRADAY.md
  const TESTED = [['EMA 9/21', 'LONG', 3824, 46, '−0.08'], ['EMA 9/21', 'SHORT', 10954, 45, '−0.08'], ['Volatility breakout', 'LONG', 1102, 45, '−0.09'],
    ['Volatility breakout', 'SHORT', 5582, 43, '−0.10'], ['Falling first bar', 'SHORT', 1803, 42, '−0.08'], ['Failed rally', 'SHORT', 216, 49, '−0.07']];
  let book = null, mirror = false;
  // The reversed view: the same fills with purchase and sale exchanged. It only changes what this page shows.
  const side = s => SIDE[mirror ? (s === 'LONG' ? 'SHORT' : 'LONG') : s], result = t => mirror ? -t.gross : t.net;
  function paintBook(p) {
    book = p;
    const w = p.wallet, r = p.rules, idle = !w || (w.stopped && !w.held.length), pct = x => `${Z.num(x * 100, 1)} %`;
    $('f-intraday').hidden = !idle; $('i-switches').hidden = !w || w.stopped;
    if (w) {
      document.querySelector('[data-switch=shorts]').textContent = w.shorts ? 'STOP SHORT SALES' : 'ALLOW SHORT SALES';
      document.querySelector('[data-switch=guard]').textContent = w.guard ? 'STOP GUARD: ON' : 'STOP GUARD: OFF';
      document.querySelector('[data-switch=flip]').textContent = w.flip ? 'TRADE THE RULES AGAIN' : 'TRADE THE OPPOSITE';
    }
    const tile = (k, v, c = '') => `<div><span>${k}</span><b class="${c}">${v}</b></div>`, today = w ? w.worth - w.opening : 0;
    $('i-tiles').innerHTML = !w ? '' : tile('WORTH', money(w.worth)) + tile('NET', `${money(w.net)} · ${Z.pct(w.net / w.budget)}`, cls(w.net)) +
      tile('LAST DAY', money(today), cls(today)) + tile('SHARES HELD FOR', money(w.exposure)) + tile('FREE FOR MARGIN', money(w.free)) + tile('CHARGES PAID', money(w.charges));
    $('i-mirror').textContent = mirror ? 'SHOW IT AS TRADED' : 'SHOW IT REVERSED'; $('i-mirror').setAttribute('aria-pressed', mirror);
    if (w && mirror) $('i-tiles').innerHTML = tile('REVERSED, BEFORE CHARGES', money(-w.gross), cls(-w.gross)) + tile('REVERSED, AFTER CHARGES', money(-w.gross - w.charges), cls(-w.gross - w.charges)) +
      tile('AS TRADED, BEFORE CHARGES', money(w.gross), cls(w.gross)) + tile('AS TRADED, AFTER CHARGES', money(w.net), cls(w.net));
    $('i-note').innerHTML = w && mirror ? 'The same trades with purchase and sale exchanged, at the same prices and charges. The book itself trades as before. Results below are before charges.'
      : !w ? 'Not started. On the past year of prices every one of its rules lost money after charges, so treat it as an experiment. It trades while the paper fleet runs.'
      : idle ? 'Stopped, and every position is closed. You can start it again.'
      : w.stopped ? 'Stopping: its positions are closed at the next prices.'
      : w.paused === 'day' ? `Paused until tomorrow: it lost ${pct(r.loss_limit)} today. Open positions keep their stops.`
      : w.paused === 'drawdown' ? `Paused: it is ${pct(r.drawdown_limit)} below its best. <button class="btn sm" data-switch="resume">TRADE AGAIN FROM HERE</button>`
      : `${w.flip ? '<b>It does the opposite of its rules.</b> On past prices that lost more than the rules themselves. ' : ''}${w.entries} of ${r.daily_cap} new trades used on its last trading day. ${w.shorts ? (p.margins ? `${Z.num(p.margins)} shares may be sold short, by Zerodha's list.` : "Zerodha's margin list is not loaded, so it cannot sell short or use margin yet.") : 'Short sales are off.'}`;
    $('i-held').innerHTML = idle ? '' : table(['Stock', 'Side', 'Rule', '#Shares', '#Price paid', '#Price now', '#Stop', '#Target', '#Margin', mirror ? '#Before charges' : '#Net', ''], w.held.map(l =>
      `<tr><td>${stockLink(l.symbol)}</td><td>${side(l.side)}</td><td>${esc(l.strategy)}</td><td class="num">${Z.num(l.qty)}</td><td class="num">${Z.num(l.entry, 2)}</td><td class="num">${Z.num(l.mark, 2)}</td>` +
      `<td class="num">${Z.num(l.stop, 2)}</td><td class="num">${Z.num(l.target, 2)}</td><td class="num">${money(l.margin)}</td><td class="num ${cls(result(l))}">${money(result(l))}</td>` +
      `<td>${l.why ? 'closing' : `<button class="btn sm danger" data-close-lot="${esc(l.symbol)}">CLOSE</button>`}</td></tr>`), 'No open positions.');
    $('i-by').innerHTML = w && w.by.length ? '<p class="note">Closed trades by rule</p>' + table(['Rule', 'Side', '#Trades', mirror ? '#Before charges' : '#Net'], w.by.map(g =>
      `<tr><td>${esc(g.strategy)}</td><td>${side(g.side)}</td><td class="num">${g.trades}</td><td class="num ${cls(result(g))}">${money(result(g))}</td></tr>`)) : '';
    $('i-closed').innerHTML = w && w.closed.length ? '<p class="note">Latest trades</p>' + table(['Stock', 'Side', 'Rule', 'Ended by', '#Shares', '#In', '#Out', '#Charges', mirror ? '#Before charges' : '#Net'], w.closed.slice(-12).reverse().map(t =>
      `<tr><td>${stockLink(t.symbol)}</td><td>${side(t.side)}</td><td>${esc(t.strategy)}</td><td>${esc(ENDED[t.why] || t.why)}</td><td class="num">${Z.num(t.qty)}</td><td class="num">${Z.num(t.entry, 2)}</td>` +
      `<td class="num">${Z.num(t.exit, 2)}</td><td class="num">${money(t.charges)}</td><td class="num ${cls(result(t))}">${money(result(t))}</td></tr>`)) : '';
    const m = r.morning, on = (x, text) => x ? text : `<s>${text}</s> (off: it lost money in its author's tests)`;
    $('i-rules').innerHTML = `<p>It risks ${pct(r.risk_fraction)} of its worth on a trade, holds ${r.open_cap} positions and ${r.sector_cap} of a sector at most, and shares worth ${r.max_exposure} times its own worth. ` +
      `The margin comes from Zerodha's public list. It makes a position larger, never the loss planned at the stop. A price that jumps past the stop can still cost more.</p>` +
      `<p>New trades stop for the day after a loss of ${pct(r.loss_limit)}, and until you allow them again after a fall of ${pct(r.drawdown_limit)} from its best. The stop guard also pauses it after three stops within four hours. Purchases end at ${r.last_long}.</p>` +
      `<p><b>Both ways:</b> EMA 9/21 and volatility breakout, as in the main account; a short sale uses their mirror image. <b>Short only, in the morning, closed by ${m.cover_by}:</b> ` +
      `${on(m.orb, 'a falling first bar on high volume, then a close below it')}; ${on(m.failed_rally, "a rise of more than 1 % over the day's average price that turns")}; ${on(m.gap_fade, 'a jump at the open that turns')}; ${on(m.failed_high, '20-day highs that fail')}.</p>` +
      '<p><b>How they did on past prices:</b> on 110 shares from 23 December 2025 to 23 December 2026, 23,481 trades. Before charges they broke even, give or take 0.03 % a trade. Charges took 0.1 % each, so every rule lost:</p>' +
      table(['Rule', 'Side', '#Trades', '#Won', '#Average after charges'], TESTED.map(([rule, side, n, won, net]) =>
        `<tr><td>${rule}</td><td>${SIDE[side]}</td><td class="num">${Z.num(n)}</td><td class="num">${won} %</td><td class="num dn">${net} %</td></tr>`)) +
      '<p>That test had no AI and no real order book, so the book itself can do better or worse. The AI must agree to every trade. The book, its rules and their settings come from pull request 6 by chethanchintu.</p>';
  }
  async function loadBook() {
    if (!Z.maySee()) {
      book = null; $('f-intraday').hidden = $('i-switches').hidden = true;
      for (const id of ['i-tiles', 'i-held', 'i-by', 'i-closed']) $(id).innerHTML = '';
      $('i-note').textContent = 'Sign in to start an intraday book or see yours.';
      return;
    }
    try { paintBook(await api('intraday')); } catch (e) { $('i-note').textContent = e.message; }
  }
  async function change(body, done) {
    try { await api('intraday', body); toast(done); } catch (err) { toast(err.message, false); }
    loadBook();
  }
  $('i-mirror').addEventListener('click', () => { mirror = !mirror; paintBook(book); });
  $('f-intraday').addEventListener('submit', e => {
    e.preventDefault();
    const d = new FormData(e.target);
    change({action: 'start', budget: Number(d.get('budget')), shorts: d.has('shorts')}, 'Intraday book started');
  });
  document.addEventListener('click', e => {
    const lot = e.target.closest('[data-close-lot]'), s = e.target.closest('[data-switch]');
    if (lot && confirm(`Close ${lot.dataset.closeLot} at the next price?`)) change({action: 'close', symbol: lot.dataset.closeLot}, 'It closes at the next price while the fleet runs');
    if (!s || !book || !book.wallet) return;
    const name = s.dataset.switch;
    if (name === 'stop' && !confirm('Stop the intraday book and close all its positions at the next prices?')) return;
    if (name === 'guard' && book.wallet.guard && !confirm('Let the book go on after three stops within four hours?')) return;
    if (name === 'flip' && !book.wallet.flip && !confirm('Do the opposite of every rule from the next trade on? On the past year of prices that lost 0.10 to 0.14 % a trade after charges; the rules themselves lost 0.06 to 0.10 %. Open positions stay as they are.')) return;
    if (name === 'resume' && !confirm('Allow new trades again? The fall is then counted from today\'s worth.')) return;
    change({action: name, on: name in book.wallet ? !book.wallet[name] : true}, 'Saved');
  });
  // ---------------------------------------------------------------- the Big Player Bot and the fast desk: rules side by side, each with its own money
  const REFUSED = {INACTIVE: 'fleet or bot stopped', TOO_LATE: 'too late in the day', TOO_SLOW: 'price came too late', MARKET_CONTROLS: 'not safe to trade',
    NOT_INTRADAY: 'not allowed intraday', ORDER_BOOK: 'no buyers or sellers', SPREAD: 'spread too wide', OTHER_DIRECTION: 'only after a rise', NO_DATA: 'figures missing',
    CONDITION: 'condition not met', BOOK_AGAINST: 'order book disagrees', ALREADY_HELD: 'holds it already', OPEN_CAP: 'holds its most', DAY_LOSS: 'lost 2 % today',
    NO_ROOM: 'too small a trade', BAND: "outside the day's price limits"};
  const did = a => { const [side, n] = a.split(' '); return n ? `${side === 'LONG' ? 'bought' : 'sold short'} ${Z.num(+n)}` : `<span class="muted">${REFUSED[a] || esc(a)}</span>`; };
  const at = iso => Z.when(Date.parse(iso) / 1000);
  const listed = names => names.length < 2 ? names.join('') : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
  /* `path`: its address on the server; `id`: the first letter of its elements' ids; `does`: what each rule does, in words. */
  function ruleBot({path, id, name, does, note, study, alerts, extra = () => {}}) {
    const form = $('f-' + path), stop = $(id + '-stop'), el = part => $(`${id}-${part}`);
    let shown = null;
    function paint(p) {
      shown = p;
      const w = p.wallet, s = p.study, idle = !w || (w.stopped && !w.held.length), named = Object.fromEntries(p.rules.map(r => [r.key, r.name]));
      const past = Object.fromEntries(((s && s.rules) || []).map(r => [r.key, r])), signed = (x, d = 2) => x == null ? '—' : Z.pct(x, d);
      form.hidden = !idle; stop.hidden = !w || w.stopped;
      el('note').textContent = !w ? note.fresh : idle ? 'Stopped, and every position is closed. You can start it again.'
        : w.stopped ? 'Stopping: its positions are closed at the next prices.' : `Started ${at(w.started)} with ${money(w.budget)} for each rule. ${note.waits}`;
      el('rules').innerHTML = table(['Rule', 'What it does', ...(w ? ['#Worth', '#Trades', '#Won', '#Net', '#Open'] : []), '#Past trades', '#Won then', '#Average then'], p.rules.map(r => {
        const now = w && w.by[r.key], then = past[r.key] || {};
        return `<tr><td>${esc(r.name)}</td><td>${does[r.key] || ''}</td>` + (!w ? '' : !now ? '<td colspan="5" class="muted">from the next start</td>'
          : `<td class="num">${money(now.worth)}</td><td class="num">${now.trades}</td><td class="num">${now.trades ? Z.share(now.won / now.trades, 0) : '—'}</td>` +
            `<td class="num ${cls(now.net)}">${money(now.net)}</td><td class="num">${now.open}</td>`) +
          `<td class="num">${then.trades ? Z.num(then.trades) : '—'}</td><td class="num">${then.trades ? Z.share(then.won, 0) : '—'}</td>` +
          `<td class="num ${then.trades ? cls(then.net) : ''}">${then.trades ? signed(then.net) : '—'}</td></tr>`;
      }));
      const doubtful = ((s && s.rules) || []).filter(r => r.net > 0 && r.net < 2 * r.error).map(r => named[r.key]);
      el('study').textContent = s ? study(s, doubtful) : '';
      el('held').innerHTML = idle || !w.held.length ? '' : '<p class="note">Open positions</p>' + table(['Rule', 'Stock', 'Side', '#Shares', '#Price paid', '#Price now', '#Stop', '#Target', 'Until', '#Net'], w.held.map(l =>
        `<tr><td>${esc(named[l.rule] || l.rule)}</td><td>${stockLink(l.symbol)}</td><td>${SIDE[l.side]}</td><td class="num">${Z.num(l.qty)}</td><td class="num">${Z.num(l.entry, 2)}</td><td class="num">${Z.num(l.mark, 2)}</td>` +
        `<td class="num">${Z.num(l.stop, 2)}</td><td class="num">${l.target == null ? '—' : Z.num(l.target, 2)}</td><td>${l.why ? 'closing' : esc(l.until.slice(11, 16))}</td><td class="num ${cls(l.net)}">${money(l.net)}</td></tr>`));
      el('alerts').innerHTML = !w || !w.alerts.length ? '' : alerts(w.alerts, p.rules, named);
      el('closed').innerHTML = !w || !w.closed.length ? '' : '<p class="note">Latest trades</p>' + table(['Rule', 'Stock', 'Side', 'Ended by', '#Shares', '#In', '#Out', '#Charges', '#Net'], w.closed.slice(-12).reverse().map(t =>
        `<tr><td>${esc(named[t.rule] || t.rule)}</td><td>${stockLink(t.symbol)}</td><td>${SIDE[t.side]}</td><td>${esc(ENDED[t.why] || t.why)}</td><td class="num">${Z.num(t.qty)}</td><td class="num">${Z.num(t.entry, 2)}</td>` +
        `<td class="num">${Z.num(t.exit, 2)}</td><td class="num">${money(t.charges)}</td><td class="num ${cls(t.net)}">${money(t.net)}</td></tr>`));
      extra(p, idle);
    }
    async function load() {
      if (!Z.maySee()) {
        shown = null; form.hidden = stop.hidden = true;
        for (const part of ['rules', 'held', 'alerts', 'closed']) el(part).innerHTML = '';
        el('study').textContent = ''; el('note').textContent = `Sign in to start the ${name} or see yours.`; extra(null, true);
        return;
      }
      try { paint(await api(path)); } catch (e) { el('note').textContent = e.message; }
    }
    async function change(body, done) {
      try { await api(path, body); toast(done); } catch (err) { toast(err.message, false); }
      load();
    }
    form.addEventListener('submit', e => { e.preventDefault(); change({action: 'start', budget: Number(new FormData(e.target).get('budget'))}, `${name} started`); });
    stop.addEventListener('click', () => {
      if (confirm(`Stop the ${name} and close all its positions at the next prices?`)) change({action: 'stop'}, 'Stopped. Its positions close while the market is open.');
    });
    return {load, repaint: () => shown && paint(shown)};
  }
  const big = ruleBot({
    path: 'bigplayer', id: 'b', name: 'Big Player Bot',
    does: {follow_a: 'With the alert, stop 0.3 % away', follow_b: 'With the alert, stop 0.6 % away', reverse_a: 'Against the alert, stop 0.3 % away',
      reverse_b: 'Against the alert, stop 0.6 % away', fresh_run: "With the alert, if the price is still near the day's average",
      fade_stretch: 'Sells short after a very large rise in one bar', smooth_run: 'With the alert, if the price moved almost straight'},
    note: {fresh: 'Not started. Its four plain rules lost money on past alerts, so treat it as an experiment. It trades while the paper fleet runs.', waits: 'It waits for strong alerts until 14:00 each day.'},
    study: (s, doubtful) => `Past trades: ${Z.num(s.alerts)} strong alerts on ${s.stocks} shares from ${day(s.from)} to ${day(s.to)}, on 15-minute prices, after charges but without the spread. ` +
      (doubtful.length ? `${listed(doubtful)} came out ahead, but by too little to rule out chance. ` : '') + 'Smooth run needs one-minute prices, which the archive lacks, so it is untested.',
    alerts: (rows, rules) => '<p class="note">Latest alerts, and what each rule did</p>' + table(['Time', 'Stock', 'Alert', ...rules.map(r => r.name)], rows.slice(0, 8).map(a =>
      `<tr><td>${at(a.at)}</td><td>${stockLink(a.symbol)}</td><td>${a.side === 'buying' ? 'Buying' : 'Selling'}</td>${rules.map(r => `<td>${a.answers[r.key] ? did(a.answers[r.key]) : ''}</td>`).join('')}</tr>`)),
  });
  const FEED = {connecting: 'Connecting to Kite\'s live prices.', needs_kite: 'The fast desk needs Kite as the data provider. Choose it on the System page.'};
  const fast = ruleBot({
    path: 'fast', id: 'd', name: 'fast desk',
    does: {drive: "With the price when it leaves the busy first quarter hour's range", gap: 'Buys a stock that opens well above yesterday\'s close and keeps rising',
      range: "With the price when it passes yesterday's high or low on a busy day", leader: 'With a stock that moves much further than the NIFTY 50 in the same direction',
      book: 'With the side that wants far more shares, if the price already moves that way', burst_book: 'With a sudden burst of trading, if the order book agrees',
      break_book: 'With the price when it leaves a quiet hour, if the order book agrees',
      five: 'Buys above the high of the first five minutes, if they were very busy',
      flow: 'With the side whose best offers keep growing, if the price follows',
      hurry: "With a busy minute in which most trades take the other side's price",
      absorbed: 'Against heavy one-sided trading that does not move the price'},
    note: {fresh: 'Not started. No rule reliably paid for its charges on past prices, so treat it as an experiment. It trades while the paper fleet runs on Kite prices.', waits: 'It opens trades until 14:30 each day.'},
    study: (s, doubtful) => `Past trades: ${s.stocks} shares on one-minute prices from ${day(s.cut)} to ${day(s.to)}, after charges. The exits were chosen on the months before. ` +
      (doubtful.length ? `${listed(doubtful)} came out ahead, but by too little to rule out chance. ` : '') + 'The six rules about the order book are untested, because no archive has past order books.',
    alerts: (rows, rules, named) => '<p class="note">Latest signals, and what the rules did</p>' + table(['Time', 'Stock', '#Price', 'Rules'], rows.slice(0, 12).map(a =>
      `<tr><td>${at(a.at)}</td><td>${stockLink(a.symbol)}</td><td class="num">${Z.num(a.price, 2)}</td><td>${Object.entries(a.answers).map(([k, v]) => `${esc(named[k] || k)}: ${did(v)}`).join('<br>')}</td></tr>`)),
    extra: (p, idle) => {
      const f = (p && p.feed) || {}, old = !f.stamp || Date.now() / 1000 - f.stamp > 60;
      $('d-feed').textContent = idle || !p ? '' : old ? 'No live prices right now. They come while the paper fleet runs and the market is open.'
        : f.problem ? `Live prices broke off: ${f.problem}` : FEED[f.state] || `Live: ${Z.num(f.rate, 1)} price updates a second, ${f.ready} of ${f.stocks} stocks ready.`;
    },
  });
  // ---------------------------------------------------------------- the paper portfolios: 12 shares each, every one with its own money
  const WHY = {stop: '25 % under its price', trend: 'below its average', rank: 'left the best 24', stopped: 'portfolio stopped',
    low: 'closed below its 10-day low', trail: 'fell far below its best close', time: 'held for 60 sessions'};
  const day = d => d ? new Date(d.slice(0, 10) + 'T00:00:00').toLocaleDateString('en-IN', {day: 'numeric', month: 'short', year: 'numeric'}) : '—';
  /* `book`: its name on the server; `id`: the first letter of its elements' ids; `also`: what a share needs besides enough trade. */
  function sharesPanel({book, id, name, also, extra = () => {}}) {
    const form = $('f-' + book), stop = $(id + '-stop'), el = part => $(`${id}-${part}`);
    let shown = null;
    function draw() {
      const w = shown && shown.wallet, enough = !!w && w.days.length > 1;
      el('chart-box').hidden = !enough;
      if (!enough) return;
      const index = i => w.days.map(d => d[i] / w.days[0][i] * 100);
      ZP.lines(el('chart'), [{values: index(2), color: '#8b919e', dash: '4 3'}, {values: index(1), color: '#2ee6a6', width: 2}],
        {h: 180, base: 100, labels: w.days.map(d => day(d[0]))});
    }
    function paint(p) {
      shown = p;
      const w = p.wallet, r = p.ranking, idle = !w || (w.stopped && !w.lots.length);
      extra(p);
      form.hidden = !idle; stop.hidden = !w || w.stopped;
      const tile = (k, v, c = '') => `<div><span>${k}</span><b class="${c}">${v}</b></div>`;
      el('tiles').innerHTML = !w ? '' : tile('WORTH', money(w.equity)) + tile('NET', `${money(w.net)} · ${Z.pct(w.net / w.budget)}`, cls(w.net)) +
        tile('NIFTY 50 SINCE THEN', Z.pct(w.nifty), w.nifty == null ? '' : cls(w.nifty)) + tile('CASH', money(w.cash)) + tile('CHARGES PAID', money(w.charges)) + (w.careful ? tile('VERSION', 'careful') : '') + (w.by_risk ? tile('PURCHASES', 'sized by risk') : '');
      const sells = w ? Object.entries(w.sells) : [], buys = w ? w.buys : [];
      el('note').textContent = !w ? 'Not started. It plans its first purchases on the next trading day, from the evening\'s closing prices, while the paper fleet runs.'
        : idle ? 'Stopped, and everything is sold. You can start it again.'
        : (w.days.length > 1 ? 'Green: the portfolio. Grey, dashed: the NIFTY 50. Both start at 100. ' : '') +
          (sells.length ? `To sell: ${sells.map(([s, why]) => `${s} (${WHY[why] || why})`).join(', ')}. ` : '') +
          (buys.length ? `To buy: ${buys.map(b => b.symbol + (b.size ? ` ×${Z.num(b.size, 2)}` : '')).join(', ')}. ` : '') +
          (buys.some(b => b.size) ? 'The number is how many times the usual amount it buys. ' : '') +
          (w.paused ? 'It buys nothing for now, because of its loss limits. ' : '') +
          (!sells.length && !buys.length ? (w.as_of ? `No orders waiting. Last looked at the closing prices of ${day(w.as_of)}.`
            : 'Started. The first purchases are planned while the paper fleet runs in market hours.') : '');
      el('lots').innerHTML = idle ? '' : table(['Stock', 'Sector', 'Bought', '#Shares', '#Paid', '#Price now', '#Worth', '#Net'], w.lots.map(l =>
        `<tr><td>${stockLink(l.symbol)}</td><td>${esc(l.sector)}</td><td>${day(l.opened)}</td><td class="num">${Z.num(l.qty)}</td><td class="num">${Z.num(l.entry, 2)}</td>` +
        `<td class="num">${Z.num(l.mark, 2)}</td><td class="num">${money(l.worth)}</td><td class="num ${cls(l.net)}">${money(l.net)}</td></tr>`), 'Nothing held yet.') +
        (w.closed.length ? '<p class="note">Latest sales</p>' + table(['Stock', 'Sold', 'Because', '#Shares', '#Paid', '#Got', '#Net'], w.closed.slice(-8).reverse().map(t =>
          `<tr><td>${stockLink(t.symbol)}</td><td>${day(t.closed)}</td><td>${esc(WHY[t.why] || t.why)}</td><td class="num">${Z.num(t.qty)}</td>` +
          `<td class="num">${Z.num(t.entry, 2)}</td><td class="num">${Z.num(t.exit, 2)}</td><td class="num ${cls(t.net)}">${money(t.net)}</td></tr>`)) : '');
      el('ranking').innerHTML = `<p class="note">${r.as_of ? `Closing prices of ${day(r.as_of)}: of ${Z.num(r.members)} shares, ${r.liquid} are traded enough and ${r.ranked} also ${also}.` : 'There are no daily prices yet.'}</p>` +
        table(['#Rank', 'Stock', 'Sector', '#Close', '#Score'], r.rows.map(x =>
          `<tr><td class="num">${x.rank}</td><td>${stockLink(x.symbol)}</td><td>${esc(x.sector)}</td><td class="num">${Z.num(x.close, 2)}</td><td class="num">${Z.num(x.score, 2)}</td></tr>`), 'Nothing qualifies.', true);
      draw();
    }
    async function load() {
      const signed = Z.maySee();
      el('ranking-box').hidden = !signed;
      if (!signed) {
        shown = null;
        form.hidden = stop.hidden = el('chart-box').hidden = true;
        el('tiles').innerHTML = el('lots').innerHTML = '';
        el('note').textContent = 'Sign in to start this portfolio or see yours.';
        return;
      }
      try {
        const p = await api(`momentum?book=${book}`);
        if (p.book !== book) throw new Error('Restart ZILLERS to use this portfolio: it is still running an older version.');
        paint(p);
      } catch (e) { form.hidden = true; el('note').textContent = e.message; }
    }
    async function change(body, done) {
      try { await api('momentum', {book, ...body}); toast(done); load(); } catch (err) { toast(err.message, false); }
    }
    form.addEventListener('submit', e => {
      e.preventDefault();
      const d = new FormData(form);
      change({action: 'start', budget: Number(d.get('budget')), careful: d.has('careful'), by_risk: d.has('by_risk')}, `Started: ${name}`);
    });
    stop.addEventListener('click', () => {
      if (confirm(`Stop ${name} and sell all its paper shares at the next chance?`)) change({action: 'stop'}, 'Portfolio stopped. Its shares are sold while the market is open.');
    });
    return {load, draw, repaint: () => shown && paint(shown)};
  }
  const portfolios = [
    sharesPanel({book: 'momentum', id: 'p', name: 'the momentum portfolio', also: 'rose without a jump', extra: ({careful: c}) => {
      $('p-careful').innerHTML = `<b>The careful version</b> ranks by a blend: half the score below, a quarter each the rise over 6 and 12 months. It buys ${Z.num(c.size * 100)} % of the usual amount of each share, ${c.buys_a_day} a day at most, ` +
        `and only while buyers and sellers are within ${Z.num(c.max_spread * 100, 1)} % of each other. After a loss of ${Z.num(c.day_loss * 100)} % in a day or ${Z.num(c.drawdown * 100)} % from its best it stops buying. ` +
        `In its author's test it made about as much as the usual version at the same size (10.9 % against 10.5 % a year), so what it adds is caution, not profit.`;
    }}),
    sharesPanel({book: 'leader', id: 'l', name: 'the market leaders', also: 'are above their 200-day average'}),
    sharesPanel({book: 'quiet', id: 'q', name: 'the quiet breakouts', also: 'broke out of a quiet spell'}),
  ];
  let resized = 0;
  addEventListener('resize', () => { clearTimeout(resized); resized = setTimeout(() => portfolios.forEach(p => p.draw()), 150); });
  $('f-bot').addEventListener('submit', async e => {
    e.preventDefault();
    if (!Z.signedIn()) return Z.signIn();
    const b = Object.fromEntries(new FormData(e.target));
    b.symbol = b.symbol.trim().toUpperCase(); b.budget = Number(b.budget); b.step = Number(b.step) / 100;
    try { await api('bots', b); toast('Paper bot created'); load(); } catch (err) { toast(err.message, false); }
  });
  api('markets').then(m => { $('symbols').innerHTML = m.rows.filter(r => r.universe_rank).map(r => `<option value="${esc(r.symbol)}">`).join(''); }).catch(() => {});
  const loadAll = () => load().then(() => Promise.all([loadBook(), big.load(), fast.load(), ...portfolios.map(p => p.load())]));
  Z.on(what => what === 'units' && Z.maySee() ? (load(), book && paintBook(book), big.repaint(), fast.repaint(), portfolios.forEach(p => p.repaint())) : loadAll());
  loadAll();
})();
