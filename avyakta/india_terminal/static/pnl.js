/* Avyakta P&L: the paper account, equity curve, periods, positions, trades, attribution, funnel, fills. */
(() => {
'use strict';
const {$, num, pct, share, money, when, esc, cls, stockLink, kv, table, api, toast} = Z;
Z.header('P&L');
Z.pageTabs([['overview', 'Overview'], ['trades', 'Trades'], ['performance', 'Performance'], ['research', 'Research']]);
let r = null, chart = null, series = null, rules = null, co = null, sh = null;
const filters = {}, DIMS = [['strategy', 'Strategy'], ['book', 'Book'], ['direction', 'Direction'], ['product', 'Product'], ['holding', 'Holding'], ['net_r_bucket', 'Planned net R'],
  ['actor', 'Bot / manual'], ['evidence', 'Fill evidence'], ['rule_version', 'Rule version'], ['run_mode', 'Run mode']];
let groupBy = 'strategy';
const dirOf = x => x.direction || 'LONG';                       // saved records from before directions existed are longs
const dirTag = x => `<b class="${dirOf(x) === 'SHORT' ? 'dn' : 'up'}">${dirOf(x)}</b>`;
const sides = x => `${esc(x.entry_side || (dirOf(x) === 'SHORT' ? 'SELL' : 'BUY'))} → ${esc(x.exit_side || (dirOf(x) === 'SHORT' ? 'BUY' : 'SELL'))}`;
const gross = t => t.gross != null ? t.gross : t.net + (t.charges || 0);      // saved trades without a gross figure: net + charges
const stamp = t => esc((t || '').replace('T', ' ').slice(0, 16));

/* ---------------------------------------------------------------- the two books (from 9 Dec 2026)
   INTRADAY: MIS, long and short, its own capital, Zerodha's MIS leverage. LONG-TERM: CNC, long only, cash only. Each
   panel: status, value / P&L / today, its value curve, the three limits as bars, the working figures, its positions. */
const BOOK_WHY = {BOOK_LOSS_LIMIT: "the day's loss limit is reached: no new entries until tomorrow",
  BOOK_DRAWDOWN: 'the drawdown limit is reached: no new entries until you review the book (its peak_from)',
  BOOK_OPEN_CAP: 'every position slot is in use', BOOK_DAILY_CAP: "today's new-entry limit is used",
  STOP_GUARD: '3 stop-outs in the last 4 hours: entries resume as they age out',
  BOOK_EXPOSURE_CAP: 'the share limit is in use', BOOK_CASH: 'no free cash left'};
const istDay = iso => { const d = iso ? new Date(iso) : null;
  return d && !isNaN(d) ? d.toLocaleDateString('en-IN', {timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short'}) : '—'; };
const bookName = x => ({intraday: 'Intraday', delivery: 'Long-term'})[x] || x || '—';
const bookCell = x => x === 'intraday' || x === 'delivery' ? `<span class="bk-name ${x}">${esc(bookName(x))}</span>` : `<span class="muted">${esc(x)}</span>`;
const bkCharts = {};
const tn = n => n > 0 ? 'up' : n < 0 ? 'dn' : '';                     // zero stays neutral
// The Intraday panel's SAME / REVERSE switch (owner, 15 Dec 2026). REVERSE · same fills, before charges (the owner's
// review of 17 Dec 2026, Option 1): the exact mirror of SAME from the same report (reverse_view.py): every fill at its
// recorded price, quantity and moment the other way round, the P&L before charges with the sign changed over SAME's own
// opening value and starting capital. Charges, the book value, its curve, the limits and the risk stay as recorded (the
// paper account as traded). The choice is kept in this browser.
const REV_KEY = 'avyakta.pnl.reverse', REV_LABEL = 'REVERSE · same fills, before charges';
let reverse = false;
try { reverse = localStorage.getItem(REV_KEY) === '1'; } catch { /* private mode */ }
const reversed = () => { const R = r && r.books && r.books.intraday && r.books.intraday.reverse; return reverse && !!R && !R.error; };
// Rounded once (to the paisa, or to the shown digit of a %), for the figure, its sign and its colour: a figure and its
// mirror show one magnitude, and a flat one shows 0.00 with no sign and no colour (never "-0.00").
const once = (n, scale) => n == null || !Number.isFinite(Number(n)) ? null : (Math.sign(n) * Math.round(Math.abs(n) * scale) / scale) || 0;
const inr = n => once(n, 100), pct1 = (n, d = 2) => pct(once(n, 10 ** (d + 2)), d);
const ratio = (x, d) => x != null && Number.isFinite(x) && d != null && Number.isFinite(d) && d > 0 ? x / d : null;   // no opening, no %

function bookChart(name, el, b, B) {
  // The book's value through each session (its minute marks, IST on the axis) against its starting capital: green
  // above, red below. Daily closing values when there are no marks yet.
  let pts = [], mode = 'marks';
  for (const m of b.marks || []) {
    const t = Math.floor(m.at) + 19800, last = pts[pts.length - 1];
    if (last && t <= last.time) { if (t === last.time) last.value = m.nav; continue; }
    pts.push({time: t, value: m.nav});
  }
  if (pts.length < 2 && (b.equity || []).length >= 2) { pts = b.equity.map(d => ({time: d.day, value: d.last})); mode = 'days'; }
  let c = bkCharts[name];
  const drop = () => { if (c) { c.ro.disconnect(); c.chart.remove(); delete bkCharts[name]; c = null; } };
  if (pts.length < 2) {
    drop();
    el.innerHTML = `<p class="muted">${esc(B.active ? 'The value curve fills in from the next marks (one a minute while the fleet runs).'
      : `The value curve starts on ${istDay(B.since)}, from ${money(b.capital)}.`)}</p>`;
    return;
  }
  if (c && (c.mode !== mode || c.base !== b.capital)) drop();
  if (!c) {
    el.innerHTML = '';
    const chart = LightweightCharts.createChart(el, {width: el.clientWidth, height: el.clientHeight,
      layout: {background: {color: 'transparent'}, textColor: '#8b919e', fontFamily: 'Consolas, monospace', fontSize: 10, attributionLogo: false},
      grid: {vertLines: {visible: false}, horzLines: {color: 'rgba(220,225,235,0.05)'}}, rightPriceScale: {borderColor: 'rgba(220,225,235,0.16)'},
      timeScale: {borderColor: 'rgba(220,225,235,0.16)', timeVisible: mode === 'marks', secondsVisible: false},
      handleScroll: false, handleScale: false, localization: {priceFormatter: v => money(v)}});
    const series = chart.addBaselineSeries({baseValue: {type: 'price', price: b.capital}, lineWidth: 2, priceLineVisible: false,
      topLineColor: '#2ee6a6', topFillColor1: 'rgba(46,230,166,.22)', topFillColor2: 'rgba(46,230,166,.02)',
      bottomLineColor: '#ff5d7d', bottomFillColor1: 'rgba(255,93,125,.02)', bottomFillColor2: 'rgba(255,93,125,.22)'});
    series.createPriceLine({price: b.capital, color: 'rgba(220,225,235,.35)', lineWidth: 1, lineStyle: 2, axisLabelVisible: false, title: 'start'});
    const ro = new ResizeObserver(() => chart.applyOptions({width: el.clientWidth}));
    ro.observe(el);
    c = bkCharts[name] = {chart, series, ro, mode, base: b.capital};
  }
  c.series.setData(pts);
  c.chart.timeScale().fitContent();
}

function paintBooks() {
  const B = r.books;
  for (const name of ['intraday', 'delivery']) {
    const sec = $('bk-' + name), base = B && B[name];
    sec.hidden = !base;
    if (!base) continue;
    // Intraday, switched to REVERSE: `b` stays the book as traded (the paper account: charges, value, curve, limits,
    // risk); only the P&L before charges (`P`) and the open positions' direction come from the mirror `R`.
    const R = name === 'intraday' ? base.reverse : null, rev = name === 'intraday' && reversed(), b = base, P = rev ? R : base;
    const asTraded = rev ? ' · as traded' : '';
    sec.classList.toggle('rev', rev);
    if (!sec.dataset.built) {
      sec.innerHTML = '<div class="ph"><span><b data-k="title"></b> <em data-k="sub"></em></span><span class="bk-right"><span data-k="dir"></span><span data-k="status"></span></span></div>' +
        '<p class="bk-why bk-rev-note" data-k="rev" hidden></p><p class="bk-why" data-k="why"></p><div class="bk-hero" data-k="hero"></div><div class="bk-chart" data-k="chart"></div>' +
        '<div class="bk-bars" data-k="bars"></div><div class="tiles bk-tiles" data-k="tiles"></div><div data-k="positions"></div>' +
        '<details class="how"><summary>How this book trades</summary><p data-k="how"></p></details>';
      sec.addEventListener('click', e => {
        const btn = e.target.closest('[data-dir]');
        if (!btn || btn.disabled) return;
        reverse = btn.dataset.dir === 'reverse';
        try { localStorage.setItem(REV_KEY, reverse ? '1' : '0'); } catch { /* private mode */ }
        paint();
      });
      sec.dataset.built = '1';
    }
    const q = k => sec.querySelector(`[data-k="${k}"]`);
    const L = b.limits, lev = !!L.leverage, live = !!B.active;
    q('title').innerHTML = `<span class="bk-tag">${esc(b.product)}</span>${esc(String(b.label || name).toUpperCase())}` +
      (rev ? ` <span class="bk-rev">${esc(R.label || REV_LABEL)}</span>` : '');
    const usable = !!(R && !R.error);
    q('dir').innerHTML = name !== 'intraday' ? '' : `<span class="bk-dir-l">DIRECTION</span><span class="seg bk-dir" role="group" aria-label="Direction shown">` +
      `<button type="button" data-dir="same" class="${rev ? '' : 'on'}" aria-pressed="${!rev}" title="Every trade as the fleet made it">SAME</button>` +
      `<button type="button" data-dir="reverse" class="${rev ? 'on' : ''}" aria-pressed="${rev}"${usable ? '' : ' disabled'} title="${esc(usable
        ? `${REV_LABEL}: every fill at its recorded price, quantity and moment, the other way round, so the P&L before charges is SAME's ` +
          'with the sign changed. Charges, the book value and the limits stay as traded.'
        : 'Reverse view unavailable' + (R && R.error ? ': ' + R.error : ''))}">REVERSE</button></span>`;
    q('rev').hidden = !rev;
    // The paper account is shown as recorded and apart: never a mirrored figure less a recorded charge.
    q('rev').innerHTML = rev ? `<b>${esc(R.label || REV_LABEL)}.</b> Every fill at its recorded price, quantity and moment, the other way round ` +
      `(each buy shown as a sale, each sale as a buy), so the P&L before charges is SAME's with the sign changed: today over the same opening ` +
      `value, since the start over the starting capital. <b>Paper account · as traded:</b> charges ${esc(money(b.charges_paid))}` +
      (live ? ` (${esc(money(b.charges_today))} today)` : '') + `, after charges ${esc(money(b.net))} since the start` +
      (live ? `, ${esc(money(b.today))} today` : '') + `, book value ${esc(money(b.nav))}. The fleet trades the same direction, so the status, ` +
      `limits, entries, sizes, room, stops and the curve below are its own.` : '';
    const rules = !lev && ltOn(), lw = rules ? lt.weight : null;           // the delivery book under the long-term rules
    q('sub').textContent = lev ? `${money(b.capital)} · long and short · Zerodha leverage up to 5x · flat by 15:00`
      : `${money(b.capital)} · long only · cash, no leverage · ` + (rules ? 'momentum holdings, reviewed monthly' : 'held up to five sessions');
    // Status: preview before the start; then paused (a loss limit), fleet stopped, no room, or taking entries.
    let st = ['ok', 'TAKING ENTRIES'];
    const why = [];
    if (!live) {
      st = ['warn', `PREVIEW · STARTS ${istDay(B.since).toUpperCase()}`];
      why.push(`Opens on ${istDay(B.since)} with ${money(b.capital)}` + (b.open ? `, holding the ${b.open} open position${b.open > 1 ? 's' : ''} below at ` +
        `${b.open > 1 ? 'their entry prices' : 'its entry price'}` : '') + '. The figures show how it would stand if it started now.');
    } else {
      if (b.paused.length) st = ['fail', 'PAUSED'];
      else if (!r.monitoring) st = ['skipped', 'FLEET STOPPED'];
      else if (b.room.length) st = ['warn', 'NO ROOM NOW'];
      why.push(...b.room.map(x => BOOK_WHY[x] || x));
      if (b.stop_guard === false) why.push("stop guard off (LIVE page switch): stop-outs don't pause new entries");
      if (!r.monitoring) why.push('fleet stopped: nothing is traded or managed until START ALL');
    }
    q('status').innerHTML = `<span class="st ${st[0]}">${esc(st[1])}</span>`;
    q('why').textContent = why.join(' · ');
    q('why').hidden = !why.length;
    // Intraday (owner, 15 Dec 2026): its P&L since start and today before charges, the charges paid on their own. In
    // REVERSE the P&L figures are SAME's with the sign changed (`P`), over SAME's own starting capital and opening value
    // (each figure rounded once); the charges and the book value are the paper account as traded.
    const pre = name === 'intraday' && b.net_before_charges != null, gp = inr(P.net_before_charges), gd = inr(P.today_before_charges);
    q('hero').classList.toggle('four', pre);
    q('hero').innerHTML = (pre ? [
      ['P&L since start · before charges', money(gp), tn(gp), `realised ${money(inr(P.gross))} · open ${money(inr(P.gross_unrealised))}`,
        pct1(ratio(P.net_before_charges, b.capital)),
        rev ? `SAME's ${money(inr(b.net_before_charges))} since the start with the sign changed (the same fills the other way round, before ` +
              `charges), over the starting capital of ${money(b.capital)}. The charges and the result after charges are the paper account's, as traded.`
          : `${money(gp)} before charges − ${money(b.charges_paid)} charges = ${money(b.net)} after charges`],
      ['Today · before charges', live ? money(gd) : '—', live ? tn(gd) : '', live ? `opened the day at ${money(b.opening)}` : `counts from ${istDay(B.since)}`,
        live ? pct1(ratio(P.today_before_charges, b.opening)) : '',
        !live ? '' : rev ? `SAME's ${money(inr(b.today_before_charges))} today with the sign changed, over the same opening value of ${money(b.opening)}.`
          : `${money(gd)} before charges − ${money(b.charges_today)} charges today = ${money(b.today)} after charges`],
      ['Charges paid' + asTraded, money(b.charges_paid), '', live ? `since the start · ${money(b.charges_today)} today` : 'since the start', '',
        (rev ? 'The paper account as traded: the reverse view has no charges of its own, and a charge is never shown as income. ' : '') +
        "Zerodha's charges on every fill: brokerage, STT, exchange and SEBI fees, stamp duty and GST (entry and exit fees of the " +
        'closed trades, entry fees of the open positions)'],
      ['Book value' + asTraded, money(b.nav), '', `started with ${money(b.capital)} · after charges`]] : [
      ['Book value', money(b.nav), '', `started with ${money(b.capital)}`],
      ['P&L since start', money(b.net), tn(b.net), `realised ${money(b.realised)} · open ${money(b.unrealised)}`, pct(b.net / b.capital, 2)],
      ['Today', live ? money(b.today) : '—', live ? tn(b.today) : '', live ? `opened the day at ${money(b.opening)}` : `counts from ${istDay(B.since)}`,
        live ? pct(b.opening ? b.today / b.opening : null, 2) : '']])
      .map(([k, v, c, s, p = '', tip = '']) => `<div title="${esc(tip || `${v} ${p} · ${s}`)}"><span>${esc(k)}</span><b class="${c}">${esc(v)}${p ? `<i>${esc(p)}</i>` : ''}</b><small>${esc(s)}</small></div>`).join('');
    bookChart(name, q('chart'), b, B);
    // The limits as bars: how much of the day's loss allowance, of the drawdown allowance and of the share cap is used.
    const allowed = L.loss_limit * (b.opening || b.capital), lossUsed = live ? Math.max(0, -b.today) / allowed : 0;
    const ddUsed = (b.drawdown || 0) / L.drawdown_limit, cap = L.max_exposure * base.nav, expUsed = cap > 0 ? b.exposure / cap : 0;
    const tone = u => u >= 0.8 ? 'bad' : u >= 0.5 ? 'warn' : 'ok';
    // One row per limit: name, how much of it is used, the figure against the limit (the full rule on hover).
    q('bars').innerHTML = [
      ["Today's loss", live ? `${money(Math.min(0, b.today))} of ${money(-allowed)}` : `limit ${money(-allowed)}`, lossUsed, tone(lossUsed),
        `New entries stop for the rest of the day once the book is down ${share(L.loss_limit, 1)} of the day's opening value (${money(-allowed)}).` +
        (pre ? ' The fleet counts it on the book value, after charges.' : ''), pre && live ? 'after charges' + asTraded : ''],
      ['Drawdown from peak', `${share(b.drawdown || 0, 2)} of ${share(L.drawdown_limit, 0)}`, ddUsed, tone(ddUsed),
        `New entries stop once the book is ${share(L.drawdown_limit, 0)} below its peak (${money(b.peak)}), until you review it.`],
      [lev ? 'Shares held' : 'Invested', `${money(b.exposure)} of ${money(cap)}` + (lev ? ` · ${num(b.leverage_used || 0, 2)}x` : ` · ${share(b.nav ? b.exposure / b.nav : 0, 0)}`),
        expUsed, expUsed >= 0.9 ? 'warn' : 'info',
        lev ? `At most ${num(L.max_exposure, 1)}x the book's value in shares (${money(cap)}); Zerodha's MIS leverage allows up to 5x, a fifth is kept as a cushion.`
          : `At most ${share(L.max_exposure, 0)} of the book invested (${money(cap)}); the rest is kept for charges.`]]
      .map(([k, v, u, t, f, note = '']) => { const w = Math.min(1, Math.max(0, u || 0));
        return `<span title="${esc(f)}">${esc(k)}</span><div class="bk-track" title="${esc(f)}" role="meter" aria-label="${esc(k)}" aria-valuemin="0" aria-valuemax="100" ` +
          `aria-valuenow="${Math.round(w * 100)}"><i class="${t}" style="width:${(w * 100).toFixed(1)}%"></i></div><b>${esc(v)}${note ? `<em> · ${esc(note)}</em>` : ''}</b>`; }).join('');
    // Sizes, room and the share cap are the fleet's own, from the book as traded (in the reverse view as well).
    const perTrade = Math.round(L.risk_fraction * base.nav), oneStock = Math.round(L.position_cap * base.nav);
    q('tiles').innerHTML = [
      ['FREE CASH', money(b.cash)],
      [lev ? 'MARGIN BLOCKED' : 'INVESTED AT COST', money(b.margin)],
      ['ROOM TO ADD', money(base.room_value), '', lev ? 'more shares it can take now' : 'more it can invest now'],
      [lev ? 'OPEN POSITIONS' : 'HOLDINGS', `${b.open} / ${L.open_cap}`, b.open >= L.open_cap ? 'warn' : '', `${L.sector_cap} per sector at most`],
      ['NEW ENTRIES TODAY', live ? `${b.entries_today} / ${L.daily_cap}` : `— / ${L.daily_cap}`, live && b.entries_today >= L.daily_cap ? 'warn' : ''],
      rules ? ['A NEW HOLDING', money(lw * b.nav), '', `${share(lw, 2)} of the book (long-term rules)`]
        : ['RISK PER TRADE', money(perTrade), '', `${share(L.risk_fraction, 1)} of the book, at the stop`],
      ['MOST IN ONE STOCK', money(oneStock), '', lev ? `${num(L.position_cap, 1)}x the book, in shares` : `${share(L.position_cap, 0)} of the book`],
      pre ? ['REALISED', money(inr(P.gross)), tn(inr(P.gross)), rev ? 'before charges · mirrored' : 'before charges'] : ['REALISED', money(b.realised), tn(b.realised)],
      pre ? ['UNREALISED', money(inr(P.gross_unrealised)), tn(inr(P.gross_unrealised)), rev ? 'before charges · mirrored' : 'before charges']
        : ['UNREALISED', money(b.unrealised), tn(b.unrealised), 'after entry charges'],
      ['WIN RATE', b.closed ? share(b.win_rate, 0) : '—', '', `${b.wins} of ${b.closed} closed` + (pre ? ', after charges' : '') + asTraded],
      pre ? null : ['CHARGES PAID', money(b.charges), '', 'on closed trades'],                // intraday: in the top row
      ['OPEN RISK AT STOPS', money(b.open_stressed_risk), '', `${share(b.nav ? b.open_stressed_risk / b.nav : 0, 2)} of the book` + asTraded],
      b.stop_guard === false ? ['STOP-OUTS · 4 H', String(b.stop_exits), '', 'stop guard off: no pause at 3' + asTraded]
        : ['STOP-OUTS · 4 H', `${b.stop_exits} / 3`, b.stop_exits >= 3 ? 'dn' : '', rev ? 'as traded · the fleet waits at 3' : 'at 3 the book waits']]
      .filter(Boolean).map(([k, v, c = '', s = '']) => `<div><span>${esc(k)}</span><b class="${c}">${esc(v)}</b>${s ? `<small>${esc(s)}</small>` : ''}</div>`).join('');
    // REVERSE: each open position the other way round at its recorded fill and mark, its gross with the sign changed
    // (SAME shows the net after its entry charges); its stop, target and margin are the paper account's, as traded.
    const rows = (rev ? R.positions || [] : b.positions).slice().sort((x, y) => String(x.opened).localeCompare(String(y.opened))).map(p => {
      const short = dirOf(p) === 'SHORT';
      const net = inr(rev ? p.gross_unrealised : p.unrealised != null ? p.unrealised : (p.mark - p.entry) * p.qty * (short ? -1 : 1));
      const move = p.entry ? (short ? p.entry - p.mark : p.mark - p.entry) / p.entry : null;       // direction-adjusted: mirrors with it
      const carried = String(p.opened || '') < String(B.since || '');
      const state = p.status && p.status !== 'OPEN' ? ` <b class="dn">${esc(p.status)}</b>` : '';
      return `<tr><td>${stockLink(p.symbol)}${state}</td>${lev ? `<td>${dirTag(p)}</td>` : ''}<td class="num">${p.qty}</td>` +
        `<td class="num">${money(p.entry)} → ${money(p.mark)}</td><td class="num ${tn(net)}">${money(net)} <span class="muted">${pct1(move, 1)}</span></td>` +
        `<td class="num">${money(p.stop)} · ${ltManaged(p) ? '<span class="muted">the rules sell</span>' : money(p.target)}</td>` +
        `<td class="num">${money(p.margin != null ? p.margin : p.qty * p.entry)}${lev && (p.leverage || 1) > 1 ? ` <span class="muted">${esc(+(+p.leverage).toFixed(2))}x</span>` : ''}</td>` +
        `<td class="muted">${esc(lev && !carried ? String(p.opened || '').slice(11, 16) : istDay(p.opened))}${carried ? ' · carried over' : ''}</td></tr>`;
    });
    q('positions').innerHTML = `<h4 class="rules-h">${lev ? 'OPEN POSITIONS' : 'HOLDINGS'}</h4>` +
      table(['Stock', ...(lev ? ['Side'] : []), '#Qty', '#Entry → mark', rev ? '#Gross (move)' : '#Net (move)', rev ? '#Stop · target (as traded)' : '#Stop · target',
        lev ? '#Margin · lev.' : '#Invested', lev ? 'Opened' : 'Bought'], rows,
        lev ? 'No open intraday positions.' : 'No holdings yet.', true);
    q('how').textContent = lev
      ? `MIS, long and short, every position squared off by 15:00. Each trade risks ${share(L.risk_fraction, 1)} of the book at its stop ` +
        `(${money(perTrade)} now), however near or far the stop is, so leverage raises the shares held, never the loss allowed. Zerodha's MIS ` +
        `leverage (up to 5x per stock) blocks only the margin, so the book holds up to ${num(L.max_exposure, 1)}x its value in shares (${money(cap)}), ` +
        `a fifth of the 5x buying power kept as a cushion; one stock at most ${num(L.position_cap, 1)}x the book (${money(oneStock)}). ` +
        `${L.open_cap} positions at once, ${L.sector_cap} per sector, ${L.daily_cap} new entries a day; after 3 stop-outs in 4 hours it waits. ` +
        `Losing ${share(L.loss_limit, 1)} of the day's opening value stops new entries for the rest of the day; ${share(L.drawdown_limit, 0)} below ` +
        `its peak stops them until you review it (books.intraday.peak_from in config/india.json). Longs and shorts keep their existing entry and ` +
        `exit rules. Open positions are always managed (stops, targets, square-off). P&L since start, today, realised and unrealised ` +
        `are shown before charges and the charges paid on their own; the book value, its curve, the limits and the fleet's own rules ` +
        `count after charges. The DIRECTION switch shows this book as traded (SAME) or ${REV_LABEL} (REVERSE): every fill at its ` +
        `recorded price, quantity and moment, the other way round (each buy shown as a sale, each sale as a buy), so its P&L before ` +
        `charges is SAME's with the sign changed, today over the same opening value and since the start over the starting capital. ` +
        `The charges, the result after charges, the book value and its curve, cash, margin, the limits, the win rate, stops and ` +
        `targets stay as recorded (the paper account as traded). It is a view: the fleet, its decisions and the ledger do not change.`
      : rules
      ? `CNC delivery, long only, cash only (no leverage), held for weeks to months. The long-term rules below decide what it buys and sells: ` +
        `a momentum portfolio of up to ${lt.settings.holdings} of the ${lt.settings.universe} most traded NSE stocks, reviewed after the last session of ` +
        `each month, with a weekly ${lt.settings.trend_sma}-day-average check and a disaster stop ${share(lt.settings.disaster_stop, 0)} below each buy; ` +
        `no target and no time limit. Each new holding is ${share(lw, 2)} of the book (${money(lw * b.nav)} now). Up to ${share(L.max_exposure, 0)} ` +
        `invested, the rest kept for charges; ${L.open_cap} holdings, ${L.sector_cap} per sector, at most ${L.daily_cap} new a day. Losing ` +
        `${share(L.loss_limit, 1)} of the day's opening value stops new buys for the day; ${share(L.drawdown_limit, 0)} below its peak stops them until ` +
        `you review it (books.delivery.peak_from). The rules fell up to 24 % in their backtest, so expect that pause in a deep correction. CNC ` +
        `holdings bought before the rules keep their own stop, target and five-session limit. Holdings are always managed.`
      : `CNC delivery, long only, cash only (no leverage), held across sessions. Each buy risks ${share(L.risk_fraction, 1)} of the book at its stop ` +
        `(${money(perTrade)} now) and is at most ${share(L.position_cap, 0)} of the book (${money(oneStock)}), so a tight stop never makes one stock ` +
        `too big. Up to ${share(L.max_exposure, 0)} invested, the rest kept for charges; ${L.open_cap} holdings, ${L.sector_cap} per sector, at most ` +
        `${L.daily_cap} new a day. Exits are the existing CNC rules: its stop, its target or five sessions, whichever comes first. ` +
        `Losing ${share(L.loss_limit, 1)} of the day's opening value stops new buys for the day; ${share(L.drawdown_limit, 0)} below its peak stops them ` +
        `until you review it (books.delivery.peak_from). Holdings are always managed.`;
  }
}

/* ---------------------------------------------------------------- the long-term rules (delivery book, 8 Dec 2026)
   longterm.py: a momentum portfolio after Clenow's "Stocks on the Move", re-implemented from published descriptions
   (no outside code). The panel: the plan the fleet made after the last close (sells, the buy queue), the holdings the
   rules manage, the ranking and the log. The Research tab: the backtest behind the rules, and its sources. */
let lt = null, ltCurve = null;
const LT_MODE = {paper: ['ok', 'PAPER ORDERS'], shadow: ['warn', 'SHADOW · PLANS ONLY'], off: ['skipped', 'OFF']};
const ltOn = () => !!(lt && lt.settings && lt.settings.mode !== 'off');
const ltManaged = p => !!p && p.exit_policy === 'longterm';
// Why a trade closed, in words: the ledger's own codes, then the long-term rules' (longterm.py sends their texts).
const EXIT_WHY = {stop: 'stop-loss', target: 'target', square_off: 'end-of-day square-off', time: 'holding time over', manual_close: 'closed by hand',
  gap_stop: 'stop-loss, price gapped past it', gap_target: 'target, price gapped past it', open_gap_stop: 'stop-loss at the open (overnight gap)',
  open_gap_target: 'target at the open (overnight gap)', deferred_stop: 'stop-loss, held back to the next day', unresolved_recovery: 'left over from an earlier session'};
const exitText = code => (lt && lt.exit_text && lt.exit_text[code]) || EXIT_WHY[code] || code;
const exitShort = code => exitText(code).replace(/^Long-term: /, '');
const ymd = iso => String(iso || '').slice(0, 10);
const istDate = new Intl.DateTimeFormat('sv-SE', {timeZone: 'Asia/Kolkata'});
const istToday = () => istDate.format(new Date());
const dayYear = d => d ? new Date(ymd(d) + 'T12:00:00+05:30').toLocaleDateString('en-IN', {timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', year: 'numeric'}) : '—';
const score = v => v == null ? '—' : num(100 * v, 0);   // Clenow: adjusted slope in % a year; blend: 0-100, 100 the best
const LT_WHY = {NO_FRESH_QUOTE: 'No usable fresh quote at that check', MARKET_CONTROLS: 'Exchange checks blocked this attempt',
  NO_LIQUIDITY: 'too little on the order book', SESSION: 'outside the session', LOSS_BREAKER: "the fleet's loss breaker is on",
  LOSS_COOLDOWN: 'a loss on it in the last hour', ALREADY_LONG: 'already held', DUPLICATE: 'already tried this minute',
  CORRELATION: 'moves too closely with a holding (correlation 0.85 or more)', SECTOR_CAP: 'the fleet-wide sector limit',
  BOOK_SECTOR_CAP: "the book's sector limit", OPEN_CAP: 'the fleet-wide position limit', DAILY_CAP: "the fleet's new-entry limit for today",
  MARGIN: 'not enough cash', NETWORK: 'Market data request failed',
  WIDE_SPREAD: 'Bid and ask unavailable, crossed or too far apart'};
const codes = t => String(t || '').split(/\s*,\s*/).filter(Boolean).map(c => BOOK_WHY[c] || LT_WHY[c] || c).join('; ');
const daysSince = iso => { const d = ymd(iso); return d ? Math.round((Date.parse(istToday()) - Date.parse(d)) / 864e5) : null; };
function ltcgFrom(iso) {
  // Listed shares held more than 12 months: long-term capital gains from the day after the first anniversary of the buy.
  const d = ymd(iso);
  if (!d) return null;
  const x = new Date(d + 'T00:00:00Z');
  x.setUTCFullYear(x.getUTCFullYear() + 1);
  x.setUTCDate(x.getUTCDate() + 1);
  return x.toISOString().slice(0, 10);
}
function sellState(s, p) {
  if (s.status === 'done') return `<span class="up">sold${s.price ? ' @ ' + esc(money(s.price)) : ''}</span>`;
  if (s.status === 'gone') return '<span class="muted">no longer held</span>';
  if (s.status === 'partial') return '<span class="warn">part sold, the rest is working</span>';
  if (s.status === 'armed') return '<span class="warn">working</span>';
  return p.for > istToday() ? `<span class="muted">sells ${esc(istDay(p.for))} from ${esc(lt.settings.trade_from)}</span>` : '<span class="warn">to sell</span>';
}
function buyWindow(p, settings, today) {
  if (p.preview) return 'Preview';
  if (settings.mode !== 'paper') return settings.mode === 'shadow' ? 'Shadow plan' : 'Rules off';
  if (p.for < today || p.waiting) return 'Awaiting next plan';
  if (p.for > today) return 'Queued for ' + istDay(p.for);
  const hm = new Date().toLocaleTimeString('en-GB', {timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit'});
  if (hm < settings.trade_from) return 'Queued from ' + settings.trade_from + ' IST';
  if (hm >= settings.trade_until) return 'Entry window ended';
  if (!r) return 'Checking fleet status';
  if (!r.monitoring || Z.status?.running === false) return 'Fleet stopped';
  if (Z.status?.session?.status !== 'Open') return 'Awaiting open session';
  return '';
}

function buyReason(attempt) {
  const specific = attempt.check_detail;
  const reasons = String(attempt.note || '').split(',').map(c => c.trim()).filter(Boolean);
  let text = reasons.map(code => specific && ['MARKET_CONTROLS', 'NO_FRESH_QUOTE'].includes(code)
    ? specific : codes(code)).join(' · ');
  if (attempt.note === 'WIDE_SPREAD' && attempt.spread_bps != null) {
    text += ` (${num(attempt.spread_bps, 1)} bp, limit ${num(lt.settings.max_spread_bps, 0)} bp)`;
  }
  return esc(text);
}

function buyState(q, p, windowLabel) {
  if (q.status === 'bought') return `<span class="up">bought ${esc(num(q.qty))} @ ${esc(money(q.price))}</span>` +
    (q.close && q.price ? `<br><span class="muted">${esc(pct(q.price / q.close - 1, 2))} vs the ${esc(istDay(p.as_of))} close` +
      `${q.spread_bps != null ? ' · spread ' + esc(num(q.spread_bps, 1)) + ' bp' : ''}</span>` : '');
  if (q.status === 'dropped') return '<span class="dn">dropped</span>' +
    (q.note ? `<br><span class="muted">${buyReason(q)}</span>` : '');
  // Older saved plans carried the prior session's retry fields directly on the row.
  const last = q.note ? q : q.previous_attempt;
  const checked = last && Number.isFinite(last.at) && last.at > 0 && Number.isFinite(new Date(last.at * 1000).getTime());
  const current = !windowLabel && q.status === 'retry' && last === q && checked && istDate.format(last.at * 1000) === p.for;
  if (current) return `<span class="warn">Waiting · ${esc(when(q.at))}</span><br><span class="muted">${buyReason(q)}</span>`;
  const status = `<span>${esc(windowLabel || 'Queued')}</span>`;
  if (!last?.note) return status;
  const label = checked ? 'Last check · ' + when(last.at) : 'Previous check';
  return status + `<details class="muted"><summary>${esc(label)}</summary>${buyReason(last)}</details>`;
}

function ltPausedSince(bk) {
  // The first day of the current stretch at or below the drawdown limit, from the book's own daily rows.
  const L = bk.limits || {}, dd = +L.drawdown_limit || 0, frm = ymd(L.peak_from || '');
  let peak = L.peak_from ? 0 : +bk.capital || 0, since = null;
  for (const e of (bk.equity || []).slice().sort((a, b) => String(a.day).localeCompare(String(b.day)))) {
    if (frm && ymd(e.day) < frm) continue;
    peak = Math.max(peak, +e.high || 0);
    since = +e.last <= peak * (1 - dd) ? (since || e.day) : null;
  }
  return since;
}
function ltPause(bk, p) {
  /* Research lab, 15 Dec 2026: when the book stops buying, say since when, from what peak, how far down, why and
     what waits, so the owner can review it (the pause itself and its release are unchanged). */
  if (!bk || !(bk.paused || []).length) return '';
  const L = bk.limits || {}, waiting = ((p && p.queue) || []).filter(b => b.status === 'queued' || b.status === 'retry');
  const wait = waiting.length ? `Waiting to buy: ${waiting.map(b => esc(b.symbol)).join(', ')}.` : 'Nothing is queued to buy.';
  const parts = [];
  if (bk.paused.includes('BOOK_DRAWDOWN')) {
    const since = ltPausedSince(bk);
    parts.push(`<b>PAUSED · DRAWDOWN${since ? ' · SINCE ' + esc(istDay(since).toUpperCase()) : ''}</b> The book is worth ${esc(money(bk.nav))}, ` +
      `${esc(share(bk.drawdown, 1))} below its peak of ${esc(money(bk.peak))}${L.peak_from ? ' (counted from ' + esc(istDay(L.peak_from)) + ')' : ''}; ` +
      `new buys stop at ${esc(share(L.drawdown_limit, 0))}. Sells, the weekly check and the disaster stops go on. ${wait} ` +
      'It stays paused until you re-base the peak after a review (books.delivery.peak_from in config/india.json, then STOP FLEET → START ALL).');
  }
  if (bk.paused.includes('BOOK_LOSS_LIMIT')) {
    parts.push(`<b>PAUSED FOR TODAY · DAY LOSS</b> The book is worth ${esc(money(bk.nav))}, ${esc(share(bk.opening ? (bk.opening - bk.nav) / bk.opening : null, 1))} ` +
      `below today's opening value of ${esc(money(bk.opening))}; new buys stop at ${esc(share(L.loss_limit, 0))} a day and resume next session. ${wait}`);
  }
  return `<p class="lt-pause">${parts.join('<br>')}</p>`;
}

function paintLongterm() {
  const sec = $('lt-panel');
  sec.hidden = !lt;
  if (!lt) return;
  if (!sec.dataset.built) {
    $('lt').innerHTML = '<p class="bk-why" data-k="why"></p><div data-k="pause"></div><div class="tiles bk-tiles" data-k="tiles"></div>' +
      '<div class="lt-cols"><div data-k="sells"></div><div data-k="buys"></div></div><div data-k="holdings"></div><div data-k="ranking"></div>' +
      '<div data-k="log"></div><details class="how"><summary>How the long-term rules work</summary><p data-k="how"></p></details>';
    sec.dataset.built = '1';
  }
  const q = k => sec.querySelector(`[data-k="${k}"]`);
  const S = lt.settings || {}, on = S.mode !== 'off', today = istToday();
  const P = lt.plan && lt.plan.for ? lt.plan : null, V = !P && lt.preview ? lt.preview : null, p = P || V;
  const B = r && r.books, bk = B && B.delivery, live = !!(B && B.active), w = lt.weight || (p && p.weight);
  const planW = P && P.weight && Math.abs(P.weight - w) > 1e-9 ? P.weight : null;      // a plan made before a size change
  const blendCfg = S.ranking === 'blend', blendPlan = p ? p.ranking === 'blend' : blendCfg;   // the blend: 15 Dec 2026
  const scoreH = blendPlan ? '#Blend' : '#Score';
  const dd = bk && live ? Math.round(Math.max(0, bk.drawdown || 0) * 1000) / 1000 : null;
  let st = LT_MODE[S.mode] || LT_MODE.off;
  if (on && !P) st = ['warn', V ? 'PREVIEW · NOT TRADED YET' : 'NO PLAN YET'];
  else if (on && r && !r.monitoring) st = ['skipped', 'FLEET STOPPED'];
  $('lt-status').innerHTML = `<span class="st ${st[0]}">${esc(st[1])}</span>`;
  $('lt-sub').textContent = `${lt.rule} · ${blendCfg ? "momentum blend: Clenow's score with 6- and 12-month momentum"
    : "momentum, after Clenow's Stocks on the Move"} · ${S.holdings} holdings · reviewed monthly`;
  const why = [];
  if (!on) why.push('Off (longterm.mode in config/india.json): no plans and no orders.');
  else if (V) why.push(`A preview from the ${istDay(V.as_of)} closes, worked out now from the candle archive: never saved, never traded. ` +
    'The fleet makes the real plan after START ALL.');
  else if (!P) why.push(lt.preview_error ? `No plan and no preview yet: ${lt.preview_error}` : "No plan yet: the fleet makes one after START ALL, once the evening download has the last session's daily candles.");
  if (P && P.waiting) why.push(P.waiting);
  const windowLabel = p ? buyWindow(p, S, today) : '';
  if (P && P.buys_wait && !windowLabel) why.push('Buys wait: ' + codes(P.buys_wait.replace(/^Buys wait:\s*/, '')));
  if (on && B && !live) why.push(`The long-term book opens on ${istDay(B.since)}; the rules buy from then.`);
  if (on && S.mode === 'shadow') why.push('Shadow: the plan is made and shown; no orders are placed.');
  if (on && r && !r.monitoring) why.push('Fleet stopped: no plan is made and no order placed until START ALL.');
  if (on && P && blendCfg !== blendPlan) why.push(`The ${istDay(P.for)} plan was ranked by ${blendPlan ? 'the blend' : "Clenow's score"}; ` +
    `the next plan ranks by ${blendCfg ? 'the blend (since 15 Dec 2026)' : "Clenow's score"}.`);
  q('why').textContent = why.join(' · ');
  q('why').hidden = !why.length;
  q('pause').innerHTML = ltPause(live ? bk : null, p);
  const pos = r ? r.positions : [], mine = pos.filter(ltManaged);
  const others = pos.filter(x => x.product === 'CNC' && !ltManaged(x) && dirOf(x) === 'LONG');
  const rg = (p && p.regime) || {}, keep = p ? p.keep_rank : S.keep_rank, cov = p && p.coverage;
  const size = S.size_scale && S.size_scale < 1 ? (S.size_scale === 0.5 ? 'half size' : `${num(S.size_scale, 2)} × size`) : '';
  const fall = S.max_move != null ? 1 - 1 / (1 + S.max_move) : null;     // the filter is symmetric on the log scale
  q('tiles').innerHTML = [
    ['ORDERS FOR', p ? istDay(p.for) : '—', '', p ? `from the ${istDay(p.as_of)} closes · ${p.why || (p.weekly_check ? 'weekly check' : 'daily check')}` : 'made after the evening download'],
    ['NEXT MONTHLY REVIEW', p && p.next_review ? istDay(p.next_review) : '—', '', p && !p.next_review
      ? "next month's NSE calendar is not loaded yet" : `its orders that day · ${S.trend_sma}-day check weekly`],
    ['HOLDINGS UNDER THE RULES', `${mine.length} / ${S.holdings}`, '', others.length
      ? `+ ${others.length} older CNC holding${others.length > 1 ? 's' : ''} in the slots` : `${S.sector_cap} per sector at most`],
    ['A NEW HOLDING', bk ? money(w * bk.nav) : share(w, 2), '', `${share(w, 2)} of the book${size ? ' · ' + size : ''}` +
      (planW ? ` from the next plan (the ${istDay(P.for)} plan was made at ${share(planW, 2)})` : ', bought at the ask')],
    ['FROM THE PEAK', dd == null ? '—' : dd > 0 ? pct(-dd, 1) : '0.0%', dd > 0 ? 'dn' : '',
      bk ? `new buys stop at −${share(bk.limits.drawdown_limit, 0)} · or ${share(bk.limits.loss_limit, 0)} down in a day` : 'counted once the book opens'],
    ['RANKED', p ? `${p.ranked} of ${p.universe_size}` : '—', cov && cov.share != null && cov.share < (S.min_coverage || 0.9) ? 'dn' : '',
      `pass every filter, of the ${S.universe} most traded` + (!cov || cov.share == null ? '' : cov.share < (S.min_coverage || 0.9)
        ? ` · the ${istDay(cov.day)} candles ${share(cov.share, 0)} complete` : ` · candles ${share(Math.min(1, cov.share), 0)} complete`)],
    ['DISASTER STOP', share(S.disaster_stop, 0), '', 'below the buy price · no target, no time limit'],
    ['NIFTY 50 · 200-DAY AVERAGE', rg.nifty ? `${num(rg.nifty, 0)} · ${num(rg.sma200, 0)}` : '—', rg.above == null ? '' : rg.above ? 'up' : 'dn',
      'shown only: a market filter hurt in the tests']]
    .map(([k, v, c, s]) => `<div><span>${esc(k)}</span><b class="${c}">${esc(v)}</b><small>${esc(s)}</small></div>`).join('');
  const sells = (p && p.sell) || [], queue = (p && p.queue) || [];
  q('sells').innerHTML = `<h4 class="rules-h">SELLS${p ? ' · ' + esc(istDay(p.for).toUpperCase()) : ''}</h4>` + table(['Stock', 'Why', 'Status'], sells.map(s =>
    `<tr><td>${stockLink(s.symbol)}</td><td class="wrap">${esc(exitShort(s.code))}<br><span class="muted">${esc(s.why)}</span></td>` +
    `<td class="lt-st">${sellState(s, p)}${s.note ? `<br><span class="muted">${esc(s.note)}</span>` : ''}</td></tr>`), 'No sells.');
  const schedule = queue.length && S.mode === 'paper' && !V
    ? `<p class="bk-why">Paper checks · ${esc(istDay(p.for))} · ${esc(S.trade_from)}–${esc(S.trade_until)} IST` +
      (r && !r.monitoring ? ' · Fleet stopped' : '') + '</p>' : '';
  q('buys').innerHTML = `<h4 class="rules-h">BUY QUEUE · BEST RANK FIRST</h4>` + schedule + table(['#Rank', 'Stock', 'Sector', scoreH, '#Close', 'Status'], queue.map(b =>
    `<tr><td class="num">${b.rank == null ? '—' : b.rank}</td><td>${stockLink(b.symbol)}</td><td class="muted lt-sec">${esc(b.sector || '—')}</td>` +
    `<td class="num">${score(b.score)}</td><td class="num">${money(b.close)}</td>` +
    `<td class="lt-st">${buyState(b, p, windowLabel)}</td></tr>`),
    p && p.rebalance ? 'Nothing to buy: every slot is taken or nothing qualifies.' : 'Empty: buys are queued at the monthly review.');
  const hold = Object.fromEntries(((p && p.holdings) || []).map(h => [h.symbol, h]));
  const selling = Object.fromEntries(sells.filter(s => s.status !== 'done' && s.status !== 'gone').map(s => [s.symbol, s]));
  const holdRows = mine.slice().sort((a, b) => String(a.opened).localeCompare(String(b.opened))).map(x => {
    const h = hold[x.symbol] || {}, net = x.unrealised != null ? x.unrealised : (x.mark - x.entry) * x.qty;
    const days = daysSince(x.opened), ltcg = ltcgFrom(x.opened), s = selling[x.symbol], vs = h.close != null && h.sma ? h.close / h.sma - 1 : null;
    const state = s ? `<span class="warn">selling: ${esc(exitShort(s.code))}</span>`
      : h.data_gap ? `<span class="warn">kept: ${esc(h.why_not || 'its daily candles are incomplete')} (missing data never sells)</span>`
      : h.why_not ? `<span class="warn">${esc(h.why_not)}</span>`
      : h.rank != null && h.rank > keep ? `<span class="warn">rank ${h.rank}: sold at the next review if still below ${keep}</span>` : '<span class="up">kept</span>';
    return `<tr class="lt-held"><td>${stockLink(x.symbol)}</td><td class="num">${h.rank == null ? '—' : h.rank}</td><td class="num">${score(h.score)}</td>` +
      `<td class="num">${money(x.entry)} → ${money(x.mark)}</td><td class="num ${tn(net)}">${money(net)} <span class="muted">${pct(x.entry ? x.mark / x.entry - 1 : null, 1)}</span></td>` +
      `<td class="num ${tn(vs)}">${pct(vs, 1)}</td><td class="num">${money(x.stop)}</td><td class="muted">${esc(istDay(x.opened))} · ${days == null ? '—' : days + ' d'}</td>` +
      `<td class="muted">${esc(dayYear(ltcg))}</td><td class="lt-st">${state}</td></tr>`;
  });
  q('holdings').innerHTML = `<h4 class="rules-h">HOLDINGS UNDER THE RULES</h4>` +
    table(['Stock', '#Rank', scoreH, '#Entry → mark', '#Net (move)', '#vs 100-day avg', '#Disaster stop', 'Bought · held', 'Long-term gains from', 'Status'], holdRows,
      on ? 'None yet: the first buys come with the first plan.' : 'None.', true) +
    (others.length ? `<p class="note">Also in the book, outside the rules: ${others.map(x => esc(x.symbol)).join(', ')} (CNC bought before the rules). ` +
      `${others.length > 1 ? 'They keep their' : 'It keeps its'} own stop, target and time limit and take${others.length > 1 ? '' : 's'} ${others.length} of the ${S.holdings} slots ` +
      `and room in ${others.length > 1 ? 'their sectors' : 'its sector'}; the rules never sell ${others.length > 1 ? 'them' : 'it'}.</p>` : '');
  const held = new Set(mine.map(x => x.symbol)), outside = new Set(others.map(x => x.symbol));
  const queued = new Set(queue.filter(b => b.status !== 'dropped' && b.status !== 'bought').map(b => b.symbol));
  const inSector = {};                                         // holdings and queued buys per sector (the sector cap)
  for (const x of [...mine, ...others, ...queue.filter(b => queued.has(b.symbol))]) inSector[x.sector] = (inSector[x.sector] || 0) + 1;
  const notBought = t => t.rank > keep ? `<span class="muted">below ${keep}: not bought</span>`
    : (inSector[t.sector] || 0) >= S.sector_cap ? `<span class="muted">sector full (${S.sector_cap})</span>`
    : p && !p.rebalance ? '<span class="muted">bought only at a monthly review</span>' : '<span class="muted">no free slot</span>';
  q('ranking').innerHTML = `<h4 class="rules-h">RANKING · TOP ${((p && p.top) || []).length}${p ? ' · CLOSES OF ' + esc(istDay(p.as_of).toUpperCase()) : ''}</h4>` +
    table(['#Rank', 'Stock', 'Sector', ...(blendPlan ? ['#Blend', '#Clenow', '#6 months', '#12 months'] : ['#Score', '#Trend a year', '#R²']),
      '#Close', '#vs 100-day avg', '#Largest 1-day move ±', ''], ((p && p.top) || []).map(t =>
      `<tr${held.has(t.symbol) ? ' class="lt-held"' : ''}><td class="num">${t.rank}</td><td>${stockLink(t.symbol)}</td><td class="muted lt-sec">${esc(t.sector || '—')}</td>` +
      (blendPlan
        ? `<td class="num">${score(t.score)}</td><td class="num">${score(t.clenow)}</td>` +
          `<td class="num ${tn(t.r6)}" title="÷ volatility: ${esc(num(t.m6, 2))}">${pct(t.r6, 0)}</td>` +
          `<td class="num ${tn(t.r12)}" title="÷ volatility: ${esc(num(t.m12, 2))}">${pct(t.r12, 0)}</td>`
        : `<td class="num">${score(t.score)}</td><td class="num">${pct(t.slope, 0)}</td><td class="num">${num(t.r2, 2)}</td>`) +
      `<td class="num">${money(t.close)}</td>` +
      `<td class="num">${t.sma ? pct(t.close / t.sma - 1, 1) : '—'}</td><td class="num">${share(t.move, 1)}</td>` +
      `<td>${held.has(t.symbol) ? '<span class="up">held</span>' : queued.has(t.symbol) ? '<span class="warn">queued</span>' : outside.has(t.symbol) ? '<span class="muted">held outside the rules</span>'
        : notBought(t)}</td></tr>`), 'No ranking yet.', true) +
    (blendPlan ? `<p class="note">Blend = 50% the percentile of Clenow's score + 25% the percentile of 6-month and 25% of 12-month momentum, ` +
      `among the ranked stocks (100 is the best). Clenow's score is the yearly trend of the last ${S.lookback} closes × R² (shown × 100). The 6- and ` +
      `12-month returns end a month (21 sessions) before the close and are divided by the stock's yearly volatility (at least 8%) before they are ` +
      `ranked: the table shows the plain returns, the divided figure on hover. A stock needs 274 unbroken daily closes; ties go by the symbol. ` +
      `This is the owner's research lab's ranking (15 Dec 2026).</p>` : '') +
    `<p class="note">${blendPlan ? "Clenow's score" : 'Score'} = the yearly trend of the last ${S.lookback} closes (a straight line fitted to their logarithm) × R², how closely the closes ` +
    `follow that line: a steady rise outranks a jumpy one. Only stocks above their ${S.trend_sma}-day average with no one-day rise of ${share(S.max_move, 0)} ` +
    `or fall of ${share(fall, 0)} or more are ranked (the same move on the log scale: the largest move column shows a fall as the rise that undoes it).</p>`;
  const log = ((P && P.log) || []).slice(-15).reverse();
  q('log').innerHTML = `<h4 class="rules-h">LOG</h4>` + (log.length ? `<ul class="lt-log">${log.map(e => `<li><b>${esc(when(e.at))}</b>${esc(e.text)}</li>`).join('')}</ul>`
    : '<p class="muted">Nothing yet: each plan, sale and buy is logged here.</p>');
  const tier = {mis: 'the intraday book (MIS) instead', cnc: 'this book as five-session swings (CNC), as before', off: 'nowhere: they are skipped'}[S.trend_tier] || S.trend_tier;
  q('how').textContent = `Each evening, once the evening download has the day's daily candles, the rules rank the ${S.universe} most traded NSE stocks ` +
    `(at least ₹50 a share, ₹10 Cr traded a day, a year of history and a known sector) by ` + (blendCfg
      ? `a blend of three momentum measures (the owner's research lab, live since 15 Dec 2026): 50% the percentile of Andreas Clenow's score ` +
        `(a straight line through the logarithm of the last ${S.lookback} closes, its slope as a yearly rate, times R²) and 25% each of 6- and ` +
        `12-month momentum, measured to a month before the close and divided by the stock's volatility; a stock needs 274 unbroken closes. `
      : `Andreas Clenow's momentum score: a straight line through the logarithm of the last ${S.lookback} closes, its slope as a yearly rate, times R². `) +
    `A stock is ranked only if it closed above its ${S.trend_sma}-day ` +
    `average and rose less than ${share(S.max_move, 0)} and fell less than ${share(fall, 0)} in every one of those sessions. After the last session of each month the rules review the book: ` +
    `a holding that has fallen below rank ${keep} or fails a filter is sold, and the best-ranked stocks within the top ${keep} are queued for the empty ` +
    `slots, ${S.sector_cap} per sector at most. After the last session of each week, a holding that closed below its ${S.trend_sma}-day average is sold. ` +
    `Each new holding gets ${share(w, 2)} of the book` + (size
      ? ` (${size === 'half size' ? 'half' : num(S.size_scale, 2) + ' ×'} of ${share(S.invest, 0)} over ${S.holdings} holdings since 15 Dec 2026: at full size the research lab's replay ` +
        `fell past the book's ${bk ? share(bk.limits.drawdown_limit, 0) : '15%'} drawdown pause in a correction and then sat in cash), `
      : ` (${share(S.invest, 0)} invested over ${S.holdings} holdings, ${share(S.weight_cap, 0)} at most), `) +
    `bought at the ask between ${S.trade_from} and ${S.trade_until} the next session, after the sells; a buy waits while the bid-ask spread is wider than ` +
    `${num((S.max_spread_bps || 20) / 100, 2)}%. A plan is made only from complete daily candles (${share(S.min_coverage || 0.9, 0)} of a usual day's stocks on each of the last 5 sessions), and missing ` +
    `data never sells a holding. The book's own limits still apply (${bk ? bk.limits.daily_cap : 4} new ` +
    `a day, cash, the loss pauses); a buy that has to wait stays queued until the next monthly review. Every holding has a disaster stop ` +
    `${share(S.disaster_stop, 0)} below its price and no target or time limit, so a winner can run for months; one held more than a year is taxed ` +
    `as a long-term gain. NIFTY's 200-day average is shown but never acts: buying only above it lost most of the edge in the tests. Ordinary ` +
    `TREND-tier long signals now go to ${tier}. The rules were rewritten in longterm.py from the published descriptions listed on the Research tab; ` +
    `no outside code was downloaded or run.`;
}

function paintLtResearch() {
  const el = $('lt-research'), R = lt && lt.research;
  if (!R) { el.innerHTML = '<p class="muted">No research file yet (india_terminal/longterm_research.json).</p>'; return; }
  const made = R.made + '|' + ((R.followup && R.followup.made) || '');
  if (el.dataset.made === made) return;                      // drawn once: the details stay open across refreshes
  el.dataset.made = made;
  const C = R.chosen || {}, W = R.window || {}, bm = R.benchmarks || [], ew = bm[1] || {};
  const row = (n, x, c = '') => `<tr${c}><td class="wrap">${esc(n)}</td><td class="num ${tn(x.cagr)}">${pct(x.cagr, 1)}</td><td class="num dn">${pct(x.dd, 1)}</td>` +
    `<td class="num">${num(x.sharpe, 2)}</td><td class="num ${tn(x.total)}">${pct(x.total, 1)}</td><td class="num ${tn(x.holdout)}">${pct(x.holdout, 1)}</td></tr>`;
  const exits = Object.entries(C.exits || {}).map(([k, v]) => `${k === 'stop' ? 'disaster stop' : exitShort(k)} ${v}`).join(' · ');
  const best = (R.rows || []).slice().sort((a, b) => (b.cagr ?? -9) - (a.cagr ?? -9));
  const safe = u => typeof u === 'string' && /^https?:\/\//.test(u);
  el.innerHTML = ltLab(R.followup) + `<h4 class="rules-h">8 DEC 2026 · THE STRATEGIES TESTED, AND WHY MOMENTUM</h4><p class="lt-verdict">${esc(R.verdict)}</p>` +
    `<p class="note">${esc(R.method)} ${esc(W.sessions)} sessions, ${esc(W.stocks)} stocks, ${esc(dayYear(W.from))} to ${esc(dayYear(W.to))}; holdout from ${esc(dayYear(W.holdout_from))}. ` +
    `The rules were rewritten in longterm.py from the sources below: no code was downloaded from GitHub or anywhere else, and nothing outside was run.</p>` +
    table(['Over the same days', '#A year (CAGR)', '#Worst drop', '#Sharpe', '#Total', '#Holdout'],
      [row('The long-term rules: ' + (C.name || ''), C, ' class="lt-held"'), ...bm.map(b => row(b.name, b))]) +
    '<div class="lt-cols"><div>' + `<h4 class="rules-h">BY YEAR</h4>` + table(['Year', '#The rules', '#Equal weight 200', '#NIFTY 50'], (C.years || []).map(y =>
      `<tr><td>${esc(y.year)}${String(y.year) === String(W.to || '').slice(0, 4) ? ' (to date)' : ''}${String(y.year) === String(W.from || '').slice(0, 4) ? ' (from ' + esc(istDay(W.from)) + ')' : ''}</td>` +
      `<td class="num ${tn(y.rules)}">${pct(y.rules, 1)}</td><td class="num ${tn(y.ew)}">${pct(y.ew, 1)}</td><td class="num ${tn(y.nifty)}">${pct(y.nifty, 1)}</td></tr>`)) +
    '</div><div>' + `<h4 class="rules-h">HOW SURE</h4>` +
    kv('Trades', `${num(C.trades)} · ${share(C.won, 0)} won · ${pct(C.avg_trade, 2)} a trade after costs`) +
    kv('Exits', exits || '—') +
    kv('Ahead of the equal-weight basket', `${pct(C.excess, 1)} a year · t ${num(C.t_excess, 2)}`, tn(C.excess)) +
    kv('Probabilistic Sharpe (true Sharpe above 0)', share(C.psr, 0)) +
    kv(`Deflated Sharpe (after ${num(C.trials)} variants)`, `${num(C.dsr, 2)} · 0.95 would be convincing`, C.dsr >= 0.95 ? 'up' : 'warn') +
    '</div></div>' +
    `<h4 class="rules-h">GROWTH OF ₹100 · EVERY 5 SESSIONS</h4><div class="lt-key"><span><i style="background:#b18cff"></i>The rules</span>` +
    `<span><i style="background:#6aa8ff"></i>Equal weight, 200 most traded</span><span><i style="background:#8b919e"></i>NIFTY 50</span>` +
    `<span><i style="background:#ffc56b"></i>Holdout from ${esc(istDay(W.holdout_from))}</span></div><div class="lt-curve" id="lt-curve"></div>` +
    `<details class="how"><summary>All ${best.length} variants tested, best first</summary>` +
    table(['Family', 'Strategy', 'Rule', '#A year (CAGR)', '#Worst drop', '#Sharpe', '#Holdout', '#Trades'], best.map(x =>
      `<tr><td class="muted">${esc(x.family)}</td><td>${esc(x.strategy)}</td><td class="wrap">${esc(x.rule)}</td>` +
      `<td class="num ${x.cagr > (ew.cagr ?? 0) ? 'up' : x.cagr < 0 ? 'dn' : ''}">${pct(x.cagr, 1)}</td><td class="num dn">${pct(x.dd, 1)}</td>` +
      `<td class="num">${num(x.sharpe, 2)}</td><td class="num ${tn(x.holdout)}">${pct(x.holdout, 1)}</td><td class="num">${num(x.trades)}</td></tr>`), 'No variants.', true) +
    `<p class="note">Green: a yearly return above the equal-weight basket (${pct(ew.cagr, 1)}). "Signal" rows buy when a stock's own setup fires and sell on ` +
    `its exit; "rotation" rows hold the best-ranked stocks and review them on a calendar.</p></details>` +
    `<details class="how"><summary>Robustness: ${(R.robust || []).length} checks, each started on different days</summary>` +
    table(['Check', '#A year (average)', '#Lowest … highest', '#Worst drop', '#Sharpe', '#Start dates'], (R.robust || []).map(x =>
      `<tr><td class="wrap">${esc(x.test)}</td><td class="num ${tn(x.cagr)}">${pct(x.cagr, 1)}</td><td class="num">${pct(x.low, 1)} … ${pct(x.high, 1)}</td>` +
      `<td class="num dn">${pct(x.dd, 1)}</td><td class="num">${num(x.sharpe, 2)}</td><td class="num">${num(x.phases)}</td></tr>`), 'No checks.', true) +
    `<p class="note">Each check is run from several start dates (the monthly review falls on different days) and averaged, so one lucky calendar cannot carry it.</p></details>` +
    `<h4 class="rules-h">SOURCES</h4><ol class="lt-src">${(R.sources || []).map(s =>
      `<li>${safe(s.url) ? `<a href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">${esc(s.name)}</a>` : `<b>${esc(s.name)}</b>`}<br><span>${esc(s.took)}</span></li>`).join('')}</ol>`;
  paintLtCurve(R);
}

function ltLab(F) {
  // The owner's CNC research lab (15 Dec 2026): position size and ranking, and what went live.
  if (!F) return '';
  const W = F.window || {}, N = F.nifty || {};
  const row = c => `<tr${c.key === (F.live || 'reference') ? ' class="lt-held"' : ''}><td class="wrap">${esc(c.name)}</td>` +
    `<td class="num ${tn(c.total)}">${pct(c.total, 1)}</td><td class="num ${tn(c.cagr)}">${pct(c.cagr, 1)}</td><td class="num dn">${pct(c.dd, 1)}</td>` +
    `<td class="num">${num(c.sharpe, 2)}</td><td class="num ${tn(c.y2025)}">${pct(c.y2025, 1)}</td>` +
    `<td class="num ${tn(c.paused_total)}">${pct(c.paused_total, 1)}</td><td class="num">${c.pause_days == null ? '—' : num(c.pause_days)}</td>` +
    `<td class="num ${tn(c.half_total)}">${c.half_total == null ? '—' : pct(c.half_total, 1)}</td><td class="num dn">${c.half_dd == null ? '—' : pct(c.half_dd, 1)}</td>` +
    `<td class="num">${c.half_pause_days == null ? '—' : num(c.half_pause_days)}</td></tr>`;
  return `<div class="lt-lab"><h4 class="rules-h">${esc(String(F.title || '').toUpperCase())}</h4><p class="lt-verdict">${esc(F.verdict)}</p>` +
    `<p class="lt-verdict"><b>${esc(F.decision)}</b></p>` +
    table(['Over the same days', '#Total', '#A year', '#Worst drop', '#Sharpe', '#2025', '#With the pauses', '#Days paused', '#Half size, with the pauses', '#Its worst drop', '#Days paused'],
      [...(F.cases || []).map(row),
       `<tr><td class="wrap">${esc(N.name || 'NIFTY 50')}</td><td class="num ${tn(N.total)}">${pct(N.total, 1)}</td><td class="num ${tn(N.cagr)}">${pct(N.cagr, 1)}</td>` +
       `<td class="num dn">${pct(N.dd, 1)}</td><td class="num">${num(N.sharpe, 2)}</td><td class="num ${tn(N.y2025)}">${pct(N.y2025, 1)}</td>` +
       '<td class="num">—</td><td class="num">—</td><td class="num">—</td><td class="num">—</td><td class="num">—</td></tr>'], 'No cases.', true) +
    `<p class="note">${esc(F.method)} ${esc(num(W.sessions))} sessions, ${esc(dayYear(W.from))} to ${esc(dayYear(W.to))}. The lab itself: ${esc(F.file)}.</p></div>`;
}

function paintLtCurve(R) {
  const el = $('lt-curve'), pts = (R.curve || []).filter(d => d && d.t);
  if (ltCurve) { ltCurve.ro.disconnect(); ltCurve.chart.remove(); ltCurve = null; }
  if (pts.length < 2 || !window.LightweightCharts) { el.innerHTML = '<p class="muted">No curve in the research file.</p>'; return; }
  const chart = LightweightCharts.createChart(el, {width: el.clientWidth || 600, height: 240,
    layout: {background: {color: 'transparent'}, textColor: '#8b919e', fontFamily: 'Consolas, monospace', fontSize: 10, attributionLogo: false},
    grid: {vertLines: {visible: false}, horzLines: {color: 'rgba(220,225,235,0.05)'}}, rightPriceScale: {borderColor: 'rgba(220,225,235,0.16)'},
    timeScale: {borderColor: 'rgba(220,225,235,0.16)'}, handleScroll: false, handleScale: false});
  const line = (k, color, width) => { const s = chart.addLineSeries({color, lineWidth: width, priceLineVisible: false, lastValueVisible: true});
    s.setData(pts.filter(d => Number.isFinite(d[k])).map(d => ({time: d.t, value: d[k]}))); return s; };
  line('nifty', '#8b919e', 1); line('ew', '#6aa8ff', 1);
  const rules = line('rules', '#b18cff', 2);
  const h = pts.find(d => d.t >= ((R.window || {}).holdout_from || '9999'));
  if (h) rules.setMarkers([{time: h.t, position: 'aboveBar', color: '#ffc56b', shape: 'arrowDown', text: 'holdout'}]);
  chart.timeScale().fitContent();
  const ro = new ResizeObserver(() => { if (el.clientWidth) { chart.applyOptions({width: el.clientWidth}); chart.timeScale().fitContent(); } });
  ro.observe(el);
  ltCurve = {chart, ro};
}

async function loadLongterm() {
  try { lt = await api('pnl/longterm'); }
  catch (e) { lt = null; $('lt-research').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
  paintLongterm();
  if (lt) { paintLtResearch(); if (r) paintBooks(); }
}

function paint() {
  if (!r) return;
  const tax = Object.values(r.tax_years || {}).reduce((a, v) => a + (v.estimate || 0), 0);
  const unreal = r.net - r.realised;
  // From the books' start the totals are both books together, from their fresh capital; before it, the one old pot.
  const B = r.books, on = !!(B && B.active), from = B ? istDay(B.since).toUpperCase() : '';
  const both = on ? B.order.map(n => B[n]) : [], sum = k => both.reduce((a, b) => a + (b[k] || 0), 0);
  const closedN = sum('closed'), winsN = sum('wins');
  $('acct-h').textContent = on ? 'PAPER ACCOUNT · BOTH BOOKS' : 'PAPER ACCOUNT';
  $('acct-sub').textContent = (on ? `${money(B.total_capital)} from ${istDay(B.since)}: intraday ${money(B.intraday.capital)} + long-term ${money(B.delivery.capital)} · marks are the last fill or quote`
    : B ? `one ${money(r.start_capital)} pot until the two books start on ${istDay(B.since)} · below: how each book opens` : 'SQLite paper journal · marks are the last fill or quote') +
    (reversed() ? ' · these totals are as traded; the Intraday panel below is switched to REVERSE' : '');
  const lg = r.legacy;
  $('legacy').hidden = !lg;
  if (lg) $('legacy').innerHTML = `<b>Before the books</b> (${esc(istDay(lg.from))} – ${esc(istDay(lg.to))}, one ${esc(money(lg.capital))} pot): ${lg.trades} closed trades, ` +
    `${lg.wins} won · net <b class="${cls(lg.net)}">${esc(money(lg.net))}</b> after ${esc(money(lg.charges))} charges. ` +
    (on ? 'Kept on record in Trades and Performance (Book: "before the books"); counted in neither book.'
      : `From ${esc(istDay(B && B.since))} they stay on record but count in neither book; the open positions move into their book at their entry prices.`);
  $('tiles').innerHTML = [[on ? 'VALUE · BOTH BOOKS' : 'NAV', money(r.nav)],
    [on ? `NET P&L SINCE ${from}` : 'NET P&L', on ? `${money(r.net)} · ${pct(r.net / r.start_capital, 2)}` : money(r.net), cls(r.net)],
    ...(on ? [['TODAY · BOTH BOOKS', money(sum('today')), cls(sum('today'))]] : []),
    [on ? `REALISED SINCE ${from}` : 'REALISED', money(r.realised), cls(r.realised)],
    ['UNREALISED', money(unreal), cls(unreal)], [on ? 'FREE CASH' : 'CASH', money(r.cash)], ['MARGIN IN USE', money(r.margin_used || 0)],
    ['SHARES HELD (VALUE)', money(r.exposure || 0)],
    on ? [`CHARGES SINCE ${from} (CLOSED)`, money(sum('charges'))] : ['CHARGES PAID', money(r.charges)],
    on ? [`WIN RATE SINCE ${from}`, closedN ? `${share(winsN / closedN, 0)} · ${winsN}/${closedN}` : '—'] : ['WIN RATE', share(r.win_rate, 0)],
    [on ? 'BREAK-EVEN WIN RATE (ALL TRADES)' : 'BREAK-EVEN WIN RATE', share(r.break_even, 0)], ['TAX ESTIMATE', money(tax)],
    ['OPEN P&L AFTER ENTRY FEES', money(r.unrealised_after_entry_fees || 0), cls(r.unrealised_after_entry_fees)],
    ['EST. EXIT CHARGES (OPEN)', money(r.estimated_exit_charges || 0)], ['EXITS PENDING / UNRESOLVED', String((r.pending || []).length)],
    ['OPEN RISK IF ALL STOPS HIT', `${money(r.open_stressed_risk || 0)} · ${r.open_stressed_risk_pct == null ? '—' : num(100 * r.open_stressed_risk_pct, 2) + '%'} of NAV` +
      (r.open_risk_cap ? ` · cap ${num(100 * r.open_risk_cap, 1)}%` : ' · no cap'),
      (r.open_stressed_risk_pct || 0) >= (r.open_risk_cap || r.loss_limit || 1) * 0.9 ? 'dn' : '']]
    .map(([k, v, c = '']) => `<div><span>${esc(k)}</span><b class="${c}">${esc(v)}</b></div>`).join('');
  const el = $('equity'), eq = on ? r.equity.filter(d => d.day >= B.since.slice(0, 10)) : r.equity;
  if (eq.length) {
    if (!chart) {
      el.innerHTML = ''; el.style.height = '';
      chart = LightweightCharts.createChart(el, {width: el.clientWidth, height: el.clientHeight, layout: {background: {color: 'transparent'}, textColor: '#8b919e',
        fontFamily: 'Consolas, monospace', fontSize: 10, attributionLogo: false}, grid: {vertLines: {color: 'rgba(220,225,235,0.05)'}, horzLines: {color: 'rgba(220,225,235,0.05)'}},
        rightPriceScale: {borderColor: 'rgba(220,225,235,0.16)'}, timeScale: {borderColor: 'rgba(220,225,235,0.16)'}});
      new ResizeObserver(() => chart.applyOptions({width: el.clientWidth})).observe(el);
      series = chart.addAreaSeries({lineColor: '#2ee6a6', topColor: 'rgba(46,230,166,.25)', bottomColor: 'rgba(46,230,166,0)', lineWidth: 2});
    }
    series.setData(eq.map(d => ({time: d.day, value: d.last})));
    chart.timeScale().fitContent();
    // Drawdowns come from the server, computed once in time order and labelled by what they measure (PAPER-06).
    const dd = r.drawdown || {};
    $('eq-note').innerHTML = (on ? `<p class="note">Both books together, from ${esc(istDay(B.since))} (${esc(money(B.total_capital))}); before it, one ${esc(money(lg ? lg.capital : 0))} pot.</p>` : '') +
      [['chronological', 'Intraday (NAV marks)'], ['close_to_close', 'Close-to-close'], ['realised_only', 'Realised only']]
      .filter(([k]) => dd[k]).map(([k, n]) => kv(`${n} drawdown`, pct(-dd[k].max_drawdown, 2), 'dn') +
        `<p class="note">${esc(dd[k].label)}${dd[k].since ? ' · since ' + esc(dd[k].since) : ''}</p>`).join('');
  } else {
    if (chart) { chart.remove(); chart = series = null; }
    el.style.height = 'auto'; el.innerHTML = `<p class="muted">${on ? 'No marks since the books started yet' : 'No account marks yet'}: the paper fleet records one each session.</p>`;
  }
  const today = new Intl.DateTimeFormat('en-CA', {timeZone: 'Asia/Kolkata'}).format(new Date());
  const ago = d => new Date(Date.now() - d * 86400000).toISOString().slice(0, 10);
  const fy = (Number(today.slice(0, 4)) - (Number(today.slice(5, 7)) < 4 ? 1 : 0)) + '-04-01';
  $('periods').innerHTML = table(['Period', '#Closed trades', '#Realised net'], [['Today', today], ['7 days', ago(6)], ['30 days', ago(29)], ['Financial year', fy], ...(on ? [['Since the books', B.since.slice(0, 10)]] : []), ['All', '']]
    .map(([n, start]) => { const t = r.trades.filter(x => x.closed >= start), s = t.reduce((a, x) => a + x.net, 0);
      return `<tr><td>${n}</td><td class="num">${t.length}</td><td class="num ${cls(s)}">${money(s)}</td></tr>`; }));
  $('tax').innerHTML = table(['FY', '#Short-term', '#Long-term', '#Intraday (business)', '#Estimate'], Object.entries(r.tax_years || {}).map(([y, v]) =>
    `<tr><td>${y}-${String(Number(y) + 1).slice(2)}</td><td class="num">${money(v.short)}</td><td class="num">${money(v.long)}</td><td class="num">${money(v.business)}</td><td class="num">${money(v.estimate)}</td></tr>`),
    'No closed trades yet.') + '<p class="note">STCG / LTCG estimate only; intraday (MIS) profit is business income and needs your own tax inputs.</p>';
  const bk = !!B;
  $('positions').innerHTML = table(['Stock', ...(bk ? ['Book'] : []), 'Direction', 'Status', 'Entry → exit side', '#Qty', '#Leverage', '#Margin', 'Opened', '#Entry', '#Mark', 'Mark time · source', '#Gross', '#Fees so far', '#Net', '#Est. exit charges', '#Est. net if closed now', '#Planned net R', '#Stressed loss at stop', '#Stop (from entry)', '#Loss at stop', '#Price to stop', '#Target (from entry)', '#Price to target', 'Product', 'Tier', 'Strategy', 'Entry evidence'], r.positions.map(p => {
    const gross = p.gross_unrealised != null ? p.gross_unrealised : (p.mark - p.entry) * p.qty, net = p.unrealised != null ? p.unrealised : gross - (p.buy_fee || 0);
    const atStop = (p.direction === 'SHORT' ? p.entry - p.stop : p.stop - p.entry) * p.qty;     // gross, before charges
    const st = p.status || 'OPEN', watched = r.monitoring ? '' : ' · UNMONITORED (fleet stopped)';
    const extra = (p.lock_text ? `<br><span class="warn">LOCKED · ${esc(p.lock_text)}</span>` : '') +
      (p.trailing ? `<br><span class="up">TRAILING · stop follows highest high − ${num(p.trailing.k, 1)} ATR</span>` : '') +
      (p.revisions ? `<br><span class="muted">${p.revisions} automatic target revision${p.revisions > 1 ? 's' : ''}</span>` : '');
    const status = `<b class="${st === 'OPEN' ? '' : 'dn'}">${esc(st)}</b>${p.why_open ? `<br><span class="muted">${esc(p.why_open)}</span>` : ''}${extra}<span class="muted">${esc(watched)}</span>`;
    const markAt = (p.mark_at || p.last_bar) ? new Date((p.mark_at || p.last_bar) * 1000).toLocaleTimeString('en-IN', {timeZone: 'Asia/Kolkata', hour12: false}) : '—';
    return `<tr><td>${stockLink(p.symbol)}</td>${bk ? `<td>${bookCell(p.book)}</td>` : ''}<td>${dirTag(p)}</td><td>${status}</td><td>${sides(p)}</td><td class="num">${p.qty}</td>` +
      `<td class="num">${(p.leverage || 1) > 1 ? esc(+(+p.leverage).toFixed(2)) + 'x' : '—'}</td><td class="num">${money(p.margin != null ? p.margin : p.qty * p.entry)}</td><td class="muted">${stamp(p.opened)}</td>` +
      `<td class="num">${money(p.entry)}</td><td class="num">${money(p.mark)}</td><td class="muted">${esc(markAt)} · ${esc(p.mark_source || 'last fill or quote')}${p.mark_age_s != null ? ` · ${num(p.mark_age_s, 0)} s ago` : ''}</td>` +
      `<td class="num ${cls(gross)}">${money(gross)}</td><td class="num">${money(p.entry_fee != null ? p.entry_fee : p.buy_fee || 0)}</td>` +
      `<td class="num ${cls(net)}">${money(net)}</td><td class="num">${money(p.estimated_exit_charges)}</td><td class="num ${cls(p.estimated_liquidation_net)}">${money(p.estimated_liquidation_net)}</td>` +
      `<td class="num">${ltManaged(p) ? '—' : num(p.planned_net_r, 2)}</td><td class="num dn">${money(-(p.stressed_loss || 0))}</td>` +
      `<td class="num">${money(p.stop)} <span class="muted">${pct(p.stop / p.entry - 1, 1)}</span></td><td class="num ${cls(atStop)}">${money(atStop)}</td><td class="num">${pct(p.stop / p.mark - 1, 2)}</td>` +
      (ltManaged(p) ? '<td class="muted">none: the long-term rules sell</td><td class="num">—</td>'
        : `<td class="num">${money(p.target)} <span class="muted">${pct(p.target / p.entry - 1, 1)}</span></td><td class="num">${pct(p.target / p.mark - 1, 2)}</td>`) +
      `<td>${esc(p.product || '—')}</td><td>${esc(p.tier)}</td>` +
      `<td>${esc(p.strategy || '—')}</td><td class="muted">${esc(p.entry_evidence_label || '')}</td></tr>`;
  }), 'No open paper positions.', true);
  $('trades').innerHTML = table(['Stock', ...(bk ? ['Book'] : []), 'Direction', 'Status', 'Entry → exit side', '#Qty', 'Opened', 'Closed', '#Minutes', '#Entry', '#Exit', 'Exit reason', '#Slippage / share', '#Planned net R', '#Gross', '#Fees', '#Net', 'Strategy', 'Fill evidence', 'Tier'], r.trades.slice().reverse().slice(0, 200).map(t =>
    `<tr><td>${stockLink(t.symbol)}</td>${bk ? `<td>${bookCell(t.book)}</td>` : ''}<td>${dirTag(t)}</td><td>${esc(t.status || 'CLOSED')}</td><td>${sides(t)}</td><td class="num">${t.qty}</td><td class="muted">${stamp(t.opened)}</td><td class="muted">${stamp(t.closed)}</td>` +
    `<td class="num">${num(t.duration_min, 0)}</td><td class="num">${money(t.entry)}</td><td class="num">${money(t.exit)}</td><td>${esc(exitText(t.reason))}</td><td class="num">${t.slippage == null ? '—' : money(t.slippage)}</td><td class="num">${num(t.planned_net_r, 2)}</td><td class="num ${cls(gross(t))}">${money(gross(t))}</td>` +
    `<td class="num">${money(t.charges)}</td><td class="num ${cls(t.net)}">${money(t.net)}</td><td>${esc(t.strategy || '—')}</td><td class="muted">${esc(t.evidence || '')}` +
    `${t.trigger_source || t.fill_source ? `<br>trigger: ${esc(t.trigger_source || '—')} · fill: ${esc(t.fill_source || '—')}` : ''}` +
    `${t.fill_observation ? ` · obs ${esc(t.fill_observation)}` : ''}</td><td>${esc(t.tier)}</td></tr>`), 'No closed trades yet.', true);
  const bd = r.by_direction || {};
  $('directions').innerHTML = table(['Direction', 'Entry → exit', '#Open', '#Closed', '#Wins', '#Gross', '#Fees', '#Net'], ['LONG', 'SHORT'].map(d => {
    const v = bd[d] || {closed: 0, open: 0, wins: 0, gross: 0, fees: 0, net: 0};
    return `<tr><td>${dirTag({direction: d})}</td><td>${d === 'LONG' ? 'BUY → SELL' : 'SELL → BUY'}</td><td class="num">${v.open}</td><td class="num">${v.closed}</td><td class="num">${v.wins}</td>` +
      `<td class="num ${cls(v.gross)}">${money(v.gross)}</td><td class="num">${money(v.fees)}</td><td class="num ${cls(v.net)}">${money(v.net)}</td></tr>`;
  }));
  // The short groups first, the stocks last; within each group the biggest gain on top, the biggest loss at the bottom.
  const by = r.by || {}, GROUP = {reason: 'Exit reason', tier: 'Tier', direction: 'Direction', symbol: 'Stock'}, order = Object.keys(GROUP);
  $('by').innerHTML = table(['Group', 'Value', '#Net'], Object.keys(by).sort((a, b) => order.indexOf(a) - order.indexOf(b)).flatMap(g =>
    Object.entries(by[g]).sort((a, b) => b[1] - a[1]).map(([k, v]) => `<tr><td class="muted">${esc(GROUP[g] || g)}</td>` +
      `<td>${g === 'symbol' ? stockLink(k) : esc(g === 'reason' ? exitText(k) : k)}</td><td class="num ${cls(v)}">${money(v)}</td></tr>`)), 'No closed trades yet.', true);
  const meta = [];
  for (const key of ['thx02_p', 'laya_p']) for (const take of [true, false]) {
    const t = r.trades.filter(x => x.meta && x.meta[key] != null && (x.meta[key] >= .5) === take);
    meta.push(`<tr><td>${key === 'thx02_p' ? 'THX-02' : 'Laya'}</td><td>${take ? 'take' : 'skip'}</td><td class="num">${t.length}</td>` +
      `<td class="num">${t.length ? money(t.reduce((a, x) => a + x.net, 0) / t.length) : '—'}</td></tr>`);
  }
  $('meta').innerHTML = table(['Model', 'Said', '#Trades', '#Mean net'], meta) + '<p class="note">Enforce the filter only once at least 100 closed trades show skipped trades doing clearly worse than taken ones.</p>';
  $('funnel').innerHTML = table(['Event', '#Count'], Object.entries({...r.funnel, ...r.vetoes}).map(([k, v]) => `<tr><td>${esc(k)}</td><td class="num">${v}</td></tr>`), 'No fleet events yet.');
  $('fills').innerHTML = table(['Stock', 'Direction', 'Leg', 'Side', 'Time', '#Qty', '#Price', '#Charges', 'Breakdown'], r.fills.slice(-60).reverse().map(f =>
    `<tr><td>${stockLink(f.symbol)}</td><td>${dirTag(f)}</td><td>${esc(f.leg || (f.side === 'BUY' ? 'ENTRY' : 'EXIT'))}</td><td>${esc(f.side)}</td><td class="muted">${stamp(f.time)}</td><td class="num">${f.qty}</td><td class="num">${money(f.price)}</td><td class="num">${money(f.charges.total)}</td>` +
    `<td class="muted">${esc(Object.entries(f.charges).filter(([k]) => k !== 'total').map(([k, v]) => `${k} ${money(v)}`).join(' · '))}</td></tr>`), 'No fills yet.', true);
  paintBooks();
  paintLongterm();
}

function paintCohorts() {
  if (!co) return;
  const opt = co.options || {}, groups = DIMS.concat([['close_date', 'Close date'], ['reason', 'Exit reason'], ['tier', 'Tier']]);
  const said = (dim, v) => dim === 'book' ? bookName(v) : dim === 'reason' ? exitText(v) : v;            // codes in words
  $('cohort-filters').innerHTML = `<label>Group by<select id="f-group">${groups
    .map(([k, n]) => `<option value="${k}"${k === groupBy ? ' selected' : ''}>${esc(n)}</option>`).join('')}</select></label>` +
    DIMS.map(([k, n]) => `<label>${esc(n)}<select data-f="${k}"><option value="">All</option>${(opt[k] || []).map(v =>
      `<option value="${esc(v)}"${filters[k] === v ? ' selected' : ''}>${esc(said(k, v))}</option>`).join('')}</select></label>`).join('') +
    `<label>From<input type="date" data-f="from" value="${esc(filters.from || '')}"></label><label>To<input type="date" data-f="to" value="${esc(filters.to || '')}"></label>`;
  $('f-group').onchange = e => { groupBy = e.target.value; paintCohorts(); };
  document.querySelectorAll('#cohort-filters [data-f]').forEach(el => el.onchange = () => { filters[el.dataset.f] = el.value; loadCohorts(); });
  const d = co.denominator || {}, T = co.total || {};
  const row = (k, v) => `<tr><td>${esc(k)}</td><td class="num">${v.n}</td><td class="num">${v.dates}</td><td class="num">${v.wins}</td><td class="num">${share(v.win_rate, 0)}</td>` +
    `<td class="num ${cls(v.gross)}">${money(v.gross)}</td><td class="num">${money(v.fees)}</td><td class="num">${share(v.fee_drag, 0)}</td><td class="num ${cls(v.net)}">${money(v.net)}</td>` +
    `<td class="num ${cls(v.mean)}">${money(v.mean)}</td><td class="num ${cls(v.median)}">${money(v.median)}</td><td class="num ${cls(v.best)}">${money(v.best)}</td><td class="num ${cls(v.worst)}">${money(v.worst)}</td>` +
    `<td class="num">${v.profit_factor == null ? '—' : num(v.profit_factor, 2)}</td><td class="num">${num(v.median_minutes, 0)}</td><td class="${v.evidence === 'OK' ? 'muted' : 'dn'}">${esc(v.evidence)}</td></tr>`;
  $('cohorts').innerHTML = `<p class="note">${d.trades} of ${d.of_all} closed trade rows (${d.positions} positions) on ${d.dates} close dates. ${esc(co.note)}</p>` +
    table([groups.find(([k]) => k === groupBy)[1], '#Trades', '#Dates', '#Wins', '#Win rate', '#Gross', '#Fees', '#Fee drag', '#Net', '#Mean', '#Median', '#Best', '#Worst', '#Profit factor', '#Median minutes', 'Evidence'],
      Object.entries((co.by || {})[groupBy] || {}).map(([k, v]) => row(said(groupBy, k), v)).concat(T.n ? [row('ALL (filtered)', T)] : []), 'No closed trades match these filters (no win rate without trades).');
  const s = co.stress || {};
  $('stress').innerHTML = `<p class="note">Cost sensitivity: closed net with extra adverse price friction on both legs, same sizes and booked charges (not a replay). Break-even: ${s.break_even_bps_per_leg == null ? '—' : num(s.break_even_bps_per_leg, 1) + ' bps per leg'}.</p>` +
    table(['Extra friction per leg', '#Closed net'], ['0', '5', '10', '15', '20'].filter(k => k in s).map(k => `<tr><td>+${k} bps</td><td class="num ${cls(s[k])}">${money(s[k])}</td></tr>`));
}

async function loadCohorts() {
  try { const q = new URLSearchParams(Object.entries(filters).filter(([, v]) => v)); co = await api('pnl/cohorts' + (q.toString() ? '?' + q : '')); paintCohorts(); }
  catch (e) { $('cohorts').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
}

function paintShadow() {
  if (!sh) return;
  const g = sh.gates || {}, names = {all_decided: 'Every decided candidate', deterministic_gate_passed: 'Passed the deterministic rules',
    deterministic_passed_llm_approved: '… and the AI debate approved', deterministic_passed_llm_rejected: '… but the AI debate rejected', taken: 'Actually taken'};
  const row = (n, v) => `<tr><td>${esc(n)}</td><td class="num">${v.n}</td><td class="num">${v.with_path}</td><td class="num">${v.dates}</td><td class="num">${v.missing}</td>` +
    `<td class="num ${cls(v.mean_net_bps)}">${num(v.mean_net_bps, 1)}</td><td class="num">${num(v.median_net_bps, 1)}</td><td class="num">${share(v.target_first, 0)}</td>` +
    `<td class="num">${v.stress ? num(v.stress['+10bps/leg'], 1) : '—'}</td><td class="${v.evidence === 'INSUFFICIENT_EVIDENCE' ? 'dn' : 'muted'}">${esc(v.evidence)}</td></tr>`;
  const head = ['Group', '#Candidates', '#With path', '#Dates', '#No data', '#Mean net bps', '#Median net bps', '#Target first', '#Mean at +10 bps/leg', 'Evidence'];
  $('shadow').innerHTML = `<p class="note">${esc(sh.model)}. ${esc(sh.note)} AI take rate among rule-passing candidates: ${share(sh.llm_take_rate, 0)}; ` +
    `rejected ones that reached their target first: ${share(sh.llm_rejected_valid_move_rate, 0)}. Candidates matched to their decision: ` +
    `${num((sh.pairing || {}).proposal_id)} by proposal id, ${num((sh.pairing || {}).nearest_following)} (older records) by the next decision on the same stock.</p>` +
    table(head, Object.entries(names).filter(([k]) => g[k]).map(([k, n]) => row(n, g[k]))) +
    '<h4 class="rules-h">By direction and strategy (short controls: EMA 9/21 and volatility breakout)</h4>' +
    table(head, Object.entries(sh.by_direction || {}).map(([k, v]) => row(k, v)).concat(Object.entries(sh.by_strategy || {}).map(([k, v]) => row(k, v)))) +
    paintPolicies(sh.bracket_policies, row, head);
}

function paintPolicies(bp, row, head) {
  if (!bp) return '';
  const g = bp.min_net_r, two = Number(g) !== 1;          // the gate at 1 is the "under 1" column itself
  const r = (k, v) => `<tr><td>${esc(k)}</td><td class="num">${v.n}</td><td class="num">${num(v.median, 2)}</td><td class="num">${v.under_1}</td>` +
    `${two ? `<td class="num">${v['under_' + g]}</td>` : ''}<td class="num ${cls(v.gate_kept.mean_net_bps)}">${num(v.gate_kept.mean_net_bps, 1)} <span class="muted">(${v.gate_kept.with_path})</span></td>` +
    `<td class="num ${cls(v.gate_rejected.mean_net_bps)}">${num(v.gate_rejected.mean_net_bps, 1)} <span class="muted">(${v.gate_rejected.with_path})</span></td></tr>`;
  return '<h4 class="rules-h">Stop / target policies re-scored on the same candidates (live: recorded bracket + net R gate at ' + esc(num(g)) + ' + Chandelier trail; adaptive bracket off since 2 Dec 2026)</h4>' +
    `<p class="note">${esc(bp.note)}</p>` +
    table(head, Object.values(bp.policies || {}).map(v => row(v.label, v))) +
    table(['Bracket', '#Candidates', '#Median planned net R', '#Net R under 1', ...(two ? [`#Net R under ${g}`] : []), `#Mean net bps if net R ≥ ${g} (n)`, `#Mean net bps if net R < ${g} (n)`],
      [['Recorded bracket', bp.current_net_r], ['Adaptive bracket', bp.adaptive_net_r]].filter(([, v]) => v).map(([k, v]) => r(k, v))) +
    `<p class="note">On trades actually taken: recorded bracket ${num((bp.taken_only.current || {}).mean_net_bps, 1)} bps vs adaptive ${num((bp.taken_only.adaptive || {}).mean_net_bps, 1)} bps (bar proxy).</p>`;
}

function paintShadowRules(sr, row, head) {
  if (!sr) return '';
  return '<h4 class="rules-h">Shadow-only short rules (never traded)</h4>' + `<p class="note">${esc(sr.note)} Recorded: ${sr.candidates}; ` +
    `${sr.would_have_been_blocked} would have been blocked by the portfolio checks at the time.</p>` +
    table(head, Object.entries(sr.by_rule || {}).map(([k, v]) => row(k, v)).concat(sr.candidates ? [row('Not blocked by portfolio checks', sr.not_blocked)] : []),
      'No shadow candidates yet: they are recorded from the next session (09:30-10:45 bars).');
}

async function loadShadow() {
  try { sh = await api('pnl/shadow'); paintShadow(); } catch (e) { shadowAsked = false; $('shadow').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
}

async function exportCsv(kind) {
  try {
    const x = await api('pnl/export?kind=' + kind), a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([x.csv], {type: 'text/csv'})); a.download = x.filename; a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  } catch (e) { toast(e.message, false); }
}

function ul(items) { return '<ul>' + (items || []).map(x => `<li>${esc(x)}</li>`).join('') + '</ul>'; }
function paintRules() {
  if (!rules) return;
  const rows = [['Entry', 'entry'], ['Exit', 'exit'], ['Stop-loss', 'stop_loss'], ['Target', 'target'], ['Sizing', 'sizing'], ['Risk controls', 'risk'], ['Fees', 'fees']];
  const col = d => `<td>${esc(rules[d].entry_side)} first, then ${esc(rules[d].exit_side)}</td>`;
  $('rules').innerHTML = `<p class="note">${esc(rules.note)}</p>` +
    `<div class="tbl-wrap"><table class="tbl rules"><thead><tr><th></th><th class="up">${esc(rules.LONG.title)}</th><th class="dn">${esc(rules.SHORT.title)}</th></tr></thead><tbody>` +
    `<tr><td>Products</td><td>${esc(rules.LONG.products.join(', '))}</td><td>${esc(rules.SHORT.products.join(', '))}</td></tr>` +
    rows.map(([name, k]) => `<tr><td>${name}</td><td>${ul(rules.LONG[k])}</td><td>${ul(rules.SHORT[k])}</td></tr>`).join('') + '</tbody></table></div>' +
    '<h4 class="rules-h">Strategy rules by direction</h4>' +
    table(['Strategy', 'Long', 'Short', 'Short status'], rules.strategies.map(x => `<tr><td>${esc(x.name)}</td><td>${esc(x.long)}</td><td>${esc(x.short)}</td><td class="muted">${esc(x.short_status)}</td></tr>`));
}

async function loadRules() {
  try { rules = await api('direction-rules'); paintRules(); } catch (e) { $('rules').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
}

/** CNC holding rule + adaptive target: lock status, research verdicts, own trades under the rule, recent events. */
let cn = null;
const ci = x => x && x[0] != null ? `${num(x[0], 1)} … ${num(x[1], 1)}` : '—';
function paintCnc() {
  if (!cn) return;
  const s = cn.settings || {}, hold = s.holding || {}, ad = s.adaptive || {}, res = cn.research || {};
  const pos = table(['Stock', '#Qty', 'Sellable now', 'Lock', 'Stop · target (initial)', 'Exit policy', 'Pending'], (cn.positions || []).map(p =>
    `<tr><td>${stockLink(p.symbol)}</td><td class="num">${p.qty}</td><td class="num">${num(p.lock.sellable)}</td>` +
    `<td>${p.lock.locked ? `<span class="warn">${esc(p.lock_text)}</span>` : '<span class="up">eligible</span>'}</td>` +
    `<td class="num">${money(p.stop)} · ${money(p.target)} <span class="muted">(${money(p.initial_stop)} · ${money(p.initial_target)})</span></td>` +
    `<td>${p.trail ? `trailing (${num(p.trail.k, 1)} ATR from ${money(p.trail.hh)})` : (p.revisions || []).length ? `${p.revisions.length} revision(s)` : 'fixed bracket'}</td>` +
    `<td class="muted">${p.pending ? esc(p.pending.reason + (p.pending.deferred ? ' (deferred to ' + p.pending.deferred_until + ')' : '')) : '—'}</td></tr>`),
    'No open CNC positions.');
  const polRows = policies => Object.entries(policies || {}).map(([n, v]) => {
    const h = v.holdout || {}, a = v.all || {}, b = v.ungated_baseline || {};
    return `<tr><td>${esc(n.replace(/_/g, ' '))}</td><td class="${v.verdict === 'ADOPT_CANDIDATE' ? 'up' : v.verdict === 'NO_EDGE' ? 'dn' : 'muted'}">${esc(v.verdict || '—')}</td>` +
      `<td class="num">${num(a.n)}</td><td class="num ${cls(a.mean_delta_bps)}">${num(a.mean_delta_bps, 1)}</td><td class="num">${ci(a.ci90)}</td>` +
      `<td class="num ${cls(h.mean_delta_bps)}">${num(h.mean_delta_bps, 1)}</td><td class="num">${ci(h.ci90)}</td><td class="num">${num(a.median_delta_bps, 1)}</td>` +
      `<td class="num">${a.better_share == null ? '—' : num(a.better_share * 100, 0) + '%'}</td><td class="num">${num(a.median_bars_held)} vs ${num(a.median_bars_fixed)}</td>` +
      `<td class="num ${cls(b.mean_delta_bps)}">${num(b.mean_delta_bps, 1)}</td><td class="num">${v.deflated_sharpe == null ? '—' : num(v.deflated_sharpe, 3)}</td></tr>`;
  });
  const pol = polRows(res.policies), ir = res.intraday || {}, id = ir.data || {};
  const head = ['Policy vs fixed target (bp of the bid, after fees)', 'Verdict', '#Events', '#Mean', '90% CI', '#Holdout mean', 'Holdout 90% CI', '#Median', '#Better', 'Bars held (policy vs fixed)', '#Without gates', '#Deflated Sharpe'];
  const d = res.data || {};
  const own = table(['Stock', 'Bought', 'Sold', 'Recorded reason', '#Recorded net', 'Under the holding rule', '#Net under rule', '#Difference'], (res.own_trades || []).filter(t => t.same_day).map(t =>
    `<tr><td>${esc(t.symbol)}</td><td class="muted">${esc(t.opened)}</td><td class="muted">${esc(t.closed)}</td><td>${esc(t.reason)}</td>` +
    `<td class="num ${cls(t.recorded_net)}">${money(t.recorded_net)}</td><td class="muted" style="white-space:normal">${esc(t.under_rule)}</td>` +
    `<td class="num ${cls(t.lock_net)}">${t.lock_net == null ? '—' : money(t.lock_net)}</td><td class="num ${cls(t.difference)}">${t.difference == null ? '—' : money(t.difference)}</td></tr>`),
    'Run the CNC research to replay your same-day CNC exits under the holding rule.');
  const ev = table(['Time', 'Event', 'Stock', 'Detail'], (cn.events || []).map(e =>
    `<tr><td class="muted">${esc(e.stamp.slice(5, 16).replace('T', ' '))}</td><td>${esc(e.kind)}</td><td>${esc(e.symbol)}</td>` +
    `<td class="muted" style="white-space:normal">${esc(Object.entries(e.summary || {}).filter(([, v]) => v != null).map(([k, v]) => `${k}: ${Array.isArray(v) ? v.join(', ') : v}`).join(' · '))}</td></tr>`),
    'No adaptive-target events yet (they start with a CNC position near its target, on an eligible day).');
  $('cnc').innerHTML =
    kv('Holding rule', hold.lock ? `ON · release ${hold.release === 'settled' ? 'after T+1 settlement' : 'from the next NSE trading date'}` : 'off') +
    kv('Adaptive target · CNC', `${(ad.mode || '').toUpperCase()} · policy ${(ad.policy || '').replace(/_/g, ' ')} · at most ${num(ad.max_revisions)} revisions`, ad.mode === 'active' ? 'up' : '') +
    kv('Adaptive target · intraday (MIS)', `${(ad.intraday_mode || 'shadow').toUpperCase()} · ${ad.intraday_mode === 'active' ? 'applied to longs with the measured intraday edge (shorts: logged until a short-side edge is measured)' : 'logged and scored, never applied'} · at most ${num(ad.intraday_max_per_bar)} evaluations a bar while ${num(ad.intraday_min_allowance)}+ FYERS requests are left`, ad.intraday_mode === 'active' ? 'up' : '') + pos +
    `<h4 class="rules-h">Exit-policy research on your candle archive</h4>` +
    `<p class="note">${d.events ? `${num(d.symbols)} stocks · ${num(d.events)} events (${num(d.gated_events)} with every continuation gate) · ${esc(d.first_date || '')} to ${esc(d.last_date || '')} · holdout from ${esc(res.holdout_from || '')} · benchmark: ${esc(d.benchmark || '')}` : 'Not run yet: press RUN CNC RESEARCH (local data only).'}</p>` +
    `<h4 class="rules-h">CNC (delivery, up to five sessions, overnight gaps included)</h4>` + table(head, pol, 'No research yet.') +
    `<h4 class="rules-h">Intraday (MIS, to the 15:00 square-off: ${esc(ad.intraday_mode || 'shadow')})</h4>` +
    (id.events ? `<p class="note">${num(id.events)} events (${num(id.gated_events)} with every gate) · ${esc(id.bracket || '')} · ${esc(id.horizon || '')}</p>` : '') +
    table(head, polRows(ir.policies), 'Intraday research appears after the next research run.') +
    `<p class="note">Same events, same bars for every policy: gap fills at the open, a bar touching both levels counts as the stop (pessimistic), 2 bp stop slippage. Holdout = the last 30 % of dates, never used to choose a setting. A trailing policy wins on the mean but loses on the median: many small give-backs, a few large winners. Adoption needs a positive holdout interval and a deflated Sharpe above 0.95 (${num(res.trials)} variants were tried).</p>` +
    `<h4 class="rules-h">Your same-day CNC exits under the holding rule</h4>` + own +
    `<h4 class="rules-h">Adaptive-target events</h4>` + ev;
  $('cnc-run').disabled = !!cn.research_running;
  $('cnc-run').textContent = cn.research_running ? 'RESEARCH RUNNING…' : 'RUN CNC RESEARCH';
}
async function loadCnc() {
  try { cn = await api('pnl/cnc'); paintCnc(); } catch (e) { $('cnc').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
}
$('cnc-run').onclick = async () => {
  if (!Z.signedIn()) return Z.signIn();
  try { const x = await api('pnl/cnc/research', {}); toast(x.note); setTimeout(loadCnc, 40000); loadCnc(); } catch (e) { toast(e.message, false); }
};

const PRIVATE = ['equity', 'periods', 'tax', 'positions', 'trades', 'fills', 'by', 'cohorts', 'directions', 'funnel', 'meta', 'lt-research', 'shadow', 'cnc'];
let loadedAt = 0, shadowAsked = false;
async function load() {
  await Z.refresh();
  const old = $('acct-old');
  if (!Z.canView()) {
    if (r) {                                              // the sign-in ran out (16:00): the figures stay, marked as old
      old.textContent = `Your sign-in has ended: these figures stopped updating at ${when(loadedAt)}. Sign in again to refresh them.`;
      old.hidden = false;
      return;
    }
    $('tiles').innerHTML = '<p class="muted">Sign in to view your paper account.</p>';
    $('equity').style.height = 'auto';
    for (const id of PRIVATE) $(id).innerHTML = '<p class="muted">Sign in to see this.</p>';
    return;
  }
  try {
    r = await api('pnl');
    loadedAt = Date.now() / 1000; old.hidden = true;
    paint();
  } catch (e) {                                           // a missed update keeps the last figures and says how old they are
    if (!r) $('tiles').innerHTML = `<p class="muted">${esc(e.message)}</p>`;
    else { old.textContent = `Not updated (${e.message}): these figures are from ${when(loadedAt)}.`; old.hidden = false; }
  }
  loadLongterm();
  loadCohorts();
  loadCnc();
  if (!shadowAsked) { shadowAsked = true; loadShadow(); }
}
$('exp-trades').onclick = () => exportCsv('trades');
$('exp-cands').onclick = () => exportCsv('candidates');
Z.on(k => { if (k === 'units') paint(); else load(); });
load();
loadRules();
setInterval(() => { if (!document.hidden && Z.canView()) load(); }, 30000);
})();
