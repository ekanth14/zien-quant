/* Avyakta Live: admin controls. Manual paper trades, close / edit a position, pause bot entries and the
   stocks the bot trades. Each action needs the administrator signed in AND the password typed again; the
   server re-checks both. Manual orders still pass every risk limit in the paper ledger. */
(() => {
'use strict';
const {$, num, money, esc, api, toast} = Z;
const panel = $('controls-panel');
let ctl = {}, pendingAction = null;

panel.innerHTML = `<div class="ph"><span><b>ADMIN CONTROLS</b> <em>paper only · password on every action</em></span>
  <span class="tools"><button class="btn primary" id="btn-manual">+ MANUAL TRADE</button><button class="btn" id="btn-stocks">STOCKS</button>
  <button class="btn" id="btn-pause">PAUSE BOT ENTRIES</button><button class="btn" id="btn-shorts">BOT SHORTS: OFF</button><button class="btn" id="btn-lev">LEVERAGE: ON</button><button class="btn" id="btn-guard">STOP GUARD: ON</button><span class="chip" id="ctl-state">…</span></span></div>
  <div id="positions-ctl"></div>
  <details class="how"><summary>What these controls do</summary><p><b>Manual trade</b> opens a long (buy at the live ask, sell later) or a short (sell at the live bid, buy back later; intraday MIS only) through the running paper fleet, with your stop and target. A short's stop sits above the entry and its target below. It skips the AI debate, because you decided, but must pass every ledger limit: NSE session, exchange controls (surveillance, circuit band, spread, depth), open-position, sector and daily caps, cooldowns, and a target worth at least 3× the round-trip charges. Your amount can only make the order smaller than the risk caps allow. <b>Close</b> sells a long at the live bid, or buys a short back at the live ask. <b>Edit</b> moves the stop and target (long: stop &lt; last price &lt; target; short: target &lt; last price &lt; stop). <b>Pause</b> stops new bot entries while exits keep working. <b>Bot shorts</b> lets the bots open short entries; it is OFF by default, and the Lab strategies never short. <b>Leverage</b> (ON by default) uses Zerodha's published intraday (MIS) margin for each stock, like a broker does, to block less money, not to buy more: a company is still bought for at most 15% of the money in shares (₹1,50,000 of ₹10 lakh), and at 5x only ₹30,000 of that is blocked as margin. The money left free lets the bot hold more companies (up to 35), but it buys only stocks that pass every check: free money never forces a buy. Profit and loss are on the shares held. Delivery (CNC) is never leveraged. <b>Stop guard</b> (ON by default): after 3 stop-outs in 4 hours a book takes no new entries until they are 4 hours old; OFF lets entries continue, while the day-loss and drawdown limits still apply. <b>Stocks</b> pins stocks the bot always watches, plus N scanner picks.</p></details>`;
document.body.insertAdjacentHTML('beforeend', `
<dialog id="dlg-manual"><form method="dialog" id="f-manual"><h3>Manual paper trade</h3>
  <label>Direction <select id="mt-dir"><option value="LONG">LONG — buy first, then sell to close</option><option value="SHORT">SHORT — sell first, then buy to cover (MIS only)</option></select></label>
  <label>Stock <input id="mt-sym" list="mt-syms" required autocomplete="off" placeholder="e.g. RELIANCE"></label><datalist id="mt-syms"></datalist>
  <label>Amount of your money (₹) <input id="mt-inr" type="number" min="1000" max="10000000" step="any" value="50000" required></label>
  <p class="note">Intraday (MIS) with Leverage ON: this is the margin, so at 5x ₹20,000 buys up to ₹1,00,000 of shares. A company is never more than 15% of the money in shares (₹1,50,000), so at 5x an amount above ₹30,000 buys no more. Delivery (CNC) pays the full price.</p>
  <label>Product <select id="mt-prod"><option value="CNC">CNC (delivery)</option><option value="MIS">MIS (intraday, flat from 15:00)</option></select></label>
  <label>Stop-loss % <input id="mt-stop" type="number" min="0.5" max="20" step="0.1" value="2" required></label>
  <label>Take-profit % <input id="mt-target" type="number" min="0.2" max="100" step="0.1" value="4" required></label>
  <p class="err" id="mt-err"></p><div class="row"><button type="button" class="btn" data-close>Cancel</button><button class="btn primary">Continue</button></div></form></dialog>
<dialog id="dlg-stocks"><form method="dialog" id="f-stocks"><h3>Stocks the bot trades</h3>
  <label>Pinned stocks (comma separated, max 25) <input id="st-pinned" placeholder="RELIANCE, TCS"></label>
  <label>Plus scanner picks (0-20) <input id="st-picks" type="number" min="0" max="20" value="5"></label>
  <p class="note">Pinned stocks are always watched; every trade still has to pass the exchange controls and risk limits.</p>
  <p class="err" id="st-err"></p><div class="row"><button type="button" class="btn" data-close>Cancel</button><button class="btn primary">Continue</button></div></form></dialog>
<dialog id="dlg-edit"><form method="dialog" id="f-edit"><h3>Edit <span id="ed-sym"></span></h3><p class="note" id="ed-hint"></p>
  <label>Stop (₹) <input id="ed-stop" type="number" step="any" required></label>
  <label>Target (₹) <input id="ed-target" type="number" step="any" required></label>
  <p class="err" id="ed-err"></p><div class="row"><button type="button" class="btn" data-close>Cancel</button><button class="btn primary">Continue</button></div></form></dialog>
<dialog id="dlg-pass"><form method="dialog" id="f-pass"><h3>Confirm with your password</h3><p class="note" id="pw-what"></p>
  <label>Administrator password <input id="pw" type="password" autocomplete="current-password" required></label>
  <p class="err" id="pw-err"></p><div class="row"><button type="button" class="btn" data-close>Cancel</button><button class="btn danger">Confirm</button></div></form></dialog>`);
document.querySelectorAll('dialog [data-close]').forEach(b => b.addEventListener('click', () => b.closest('dialog').close()));

const needAdmin = () => Z.signedIn() || (Z.signIn(), false);
function confirmWith(what, run) {
  pendingAction = run; $('pw-what').textContent = what; $('pw').value = ''; $('pw-err').textContent = ''; $('dlg-pass').showModal();
}
$('f-pass').addEventListener('submit', async e => {
  e.preventDefault();
  try { await pendingAction($('pw').value); $('dlg-pass').close(); await loadCtl(); }
  catch (err) { $('pw-err').textContent = err.message; }
});
async function track(id, label) {
  toast(`${label}: sent to the paper fleet…`);
  for (let i = 0; i < 40; i++) {
    await new Promise(r => setTimeout(r, 1500));
    try {
      const c = await api('live/commands/' + id);
      if (c.status !== 'PENDING' && c.status !== 'RUNNING') { toast(`${label}: ${c.status} — ${c.result || ''}`, c.status === 'DONE'); return; }
    } catch { /* keep waiting */ }
  }
  toast(`${label}: still waiting for the fleet`, false);
}

$('btn-manual').addEventListener('click', () => {
  if (!needAdmin()) return;
  const d = window.__live() || {};
  $('mt-syms').innerHTML = (d.tiles || []).map(t => `<option value="${esc(t.symbol)}">`).join('');
  $('mt-err').textContent = ''; syncDir(); $('dlg-manual').showModal();
});
function syncDir() {                                    // a short is intraday only: lock the product to MIS
  const short = $('mt-dir').value === 'SHORT';
  if (short) $('mt-prod').value = 'MIS';
  $('mt-prod').querySelector('[value=CNC]').disabled = short;
}
$('mt-dir').addEventListener('change', syncDir);
$('f-manual').addEventListener('submit', e => {
  e.preventDefault();
  const short = $('mt-dir').value === 'SHORT';
  const body = {symbol: $('mt-sym').value.trim().toUpperCase(), inr: +$('mt-inr').value, product: short ? 'MIS' : $('mt-prod').value, direction: short ? 'SHORT' : 'LONG',
                stop_pct: +$('mt-stop').value, target_pct: +$('mt-target').value};
  $('dlg-manual').close();
  confirmWith(short ? `Paper SHORT (sell first) up to ${money(body.inr)} of ${body.symbol} (MIS), stop +${body.stop_pct}%, target −${body.target_pct}%`
                    : `Paper BUY up to ${money(body.inr)} of ${body.symbol} (${body.product}), stop −${body.stop_pct}%, target +${body.target_pct}%`, async pw => {
    const r = await api('live/manual', {...body, password: pw}); track(r.command_id, `${short ? 'Short' : 'Buy'} ${body.symbol}`);
  });
});
$('btn-stocks').addEventListener('click', () => {
  if (!needAdmin()) return;
  $('st-pinned').value = (ctl.pinned || []).join(', '); $('st-picks').value = ctl.picks ?? 5; $('st-err').textContent = '';
  $('dlg-stocks').showModal();
});
$('f-stocks').addEventListener('submit', e => {
  e.preventDefault();
  const pinned = $('st-pinned').value.split(',').map(s => s.trim().toUpperCase()).filter(Boolean), picks = +$('st-picks').value;
  $('dlg-stocks').close();
  confirmWith(`Bot watches ${pinned.length} pinned stock(s) plus ${picks} scanner pick(s)`, async pw => {
    const r = await api('live/stocks', {pinned, picks, password: pw}); toast(`Stocks saved. ${r.note}`);
  });
});
$('btn-pause').addEventListener('click', () => {
  if (!needAdmin()) return;
  const action = ctl.paused ? 'resume' : 'pause';
  confirmWith(action === 'pause' ? 'Pause new bot entries (open positions keep their exits)' : 'Resume bot entries', async pw => {
    await api('live/bot', {action, password: pw}); toast(action === 'pause' ? 'Bot entries paused' : 'Bot entries resumed');
  });
});
$('btn-shorts').addEventListener('click', () => {
  if (!needAdmin()) return;
  const action = ctl.shorts ? 'shorts_off' : 'shorts_on';
  confirmWith(action === 'shorts_on' ? 'Let the bots open SHORT paper positions (sell first, intraday only, MIS-eligible stocks)' : 'Stop the bots opening new short positions (open shorts keep their exits)', async pw => {
    await api('live/bot', {action, password: pw}); toast(action === 'shorts_on' ? 'Bot shorts ON' : 'Bot shorts OFF');
  });
});
$('btn-lev').addEventListener('click', () => {
  if (!needAdmin()) return;
  const action = ctl.leverage === false ? 'leverage_on' : 'leverage_off';
  confirmWith(action === 'leverage_on' ? "Use Zerodha's intraday (MIS) margin for new paper trades: a company's ₹1,50,000 of shares blocks only ₹30,000 at 5x, so the free money can buy more companies"
    : 'Pay the full price for new paper trades (no leverage); open positions keep theirs', async pw => {
    await api('live/bot', {action, password: pw}); toast(action === 'leverage_on' ? 'Intraday leverage ON' : 'Intraday leverage OFF');
  });
});
$('btn-guard').addEventListener('click', () => {
  if (!needAdmin()) return;
  const action = ctl.stop_guard === false ? 'guard_on' : 'guard_off';
  confirmWith(action === 'guard_on' ? 'Turn the stop guard on: after 3 stop-outs in 4 hours a book takes no new entries until they age out'
    : 'Turn the stop guard off: stop-outs no longer pause new entries (the day-loss and drawdown limits still apply)', async pw => {
    await api('live/bot', {action, password: pw}); toast(action === 'guard_on' ? 'Stop guard ON' : 'Stop guard OFF');
  });
});
$('f-edit').addEventListener('submit', e => {
  e.preventDefault();
  const sym = $('ed-sym').textContent, stop = +$('ed-stop').value, target = +$('ed-target').value;
  $('dlg-edit').close();
  confirmWith(`${sym}: stop ${money(stop)}, target ${money(target)}`, async pw => {
    await api('live/position', {action: 'modify', symbol: sym, stop, target, password: pw}); toast(`${sym} updated`);
  });
});

function paintPositions() {
  const d = window.__live() || {}, held = (d.tiles || []).filter(t => t.position);
  $('positions-ctl').innerHTML = held.length ? '<div class="tbl-wrap"><table class="tbl"><thead><tr><th>Stock</th><th>Direction</th><th class="num">Qty</th><th class="num">Entry</th>' +
    '<th class="num">Leverage</th><th class="num">Margin</th><th class="num">Last</th><th class="num">Stop</th><th class="num">Loss at stop</th><th class="num">Target</th><th></th></tr></thead><tbody>' + held.map(t =>
      `<tr><td>${esc(t.symbol)}</td><td><b class="${t.position.direction === 'SHORT' ? 'dn' : 'up'}">${esc(t.position.direction || 'LONG')}</b></td><td class="num">${t.position.qty}</td><td class="num">${money(t.position.entry)}</td>` +
      `<td class="num">${(t.position.leverage || 1) > 1 ? esc(+(+t.position.leverage).toFixed(2)) + 'x' : '—'}</td><td class="num">${money(t.position.margin != null ? t.position.margin : t.position.qty * t.position.entry)}</td><td class="num">${money(t.price)}</td>` +
      `<td class="num">${money(t.position.stop)}</td><td class="num dn">${money((t.position.direction === 'SHORT' ? t.position.entry - t.position.stop : t.position.stop - t.position.entry) * t.position.qty)}</td><td class="num">${t.position.tier === 'LONGTERM' ? '<span class="muted">the rules sell</span>' : money(t.position.target)}</td>` +
      `<td><button class="btn sm" data-edit="${esc(t.symbol)}" data-stop="${t.position.stop}" data-target="${t.position.target}" data-dir="${esc(t.position.direction || 'LONG')}">EDIT</button> ` +
      `<button class="btn sm danger" data-close-pos="${esc(t.symbol)}" data-dir="${esc(t.position.direction || 'LONG')}">${t.position.direction === 'SHORT' ? 'COVER' : 'CLOSE'}</button></td></tr>`).join('') + '</tbody></table></div>'
    : `<p class="muted">${d.signed_in ? 'No open paper positions.' : 'Sign in to see and manage positions.'}</p>`;
}
$('positions-ctl').addEventListener('click', e => {
  const ed = e.target.closest('[data-edit]'), cl = e.target.closest('[data-close-pos]');
  if (!needAdmin()) return;
  if (ed) { $('ed-sym').textContent = ed.dataset.edit; $('ed-hint').textContent = ed.dataset.dir === 'SHORT' ? 'Short: target below the last price, stop above it.' : 'Long: stop below the last price, target above it.'; $('ed-stop').value = ed.dataset.stop; $('ed-target').value = ed.dataset.target; $('ed-err').textContent = ''; $('dlg-edit').showModal(); }
  if (cl) confirmWith(cl.dataset.dir === 'SHORT' ? `Buy to cover the paper short in ${cl.dataset.closePos} at the live ask` : `Close the paper position in ${cl.dataset.closePos} at the live bid`, async pw => {
    const r = await api('live/position', {action: 'close', symbol: cl.dataset.closePos, password: pw}); track(r.command_id, `Close ${cl.dataset.closePos}`);
  });
});

async function loadCtl() {
  try {
    ctl = await api('live/controls');
    $('ctl-state').innerHTML = `${ctl.running ? '<b class="up">FLEET RUNNING</b>' : '<b>FLEET STOPPED</b>'}${ctl.halted ? ' · <b class="dn">HALTED</b>' : ''}` +
      `${ctl.paused ? ' · <b class="warn">ENTRIES PAUSED</b>' : ''}${ctl.shorts ? ' · <b class="warn">BOT SHORTS ON</b>' : ''}${ctl.stop_guard === false ? ' · <b class="warn">STOP GUARD OFF</b>' : ''} · ${ctl.pinned.length} pinned + ${ctl.picks} picks`;
    $('btn-pause').textContent = ctl.paused ? 'RESUME BOT ENTRIES' : 'PAUSE BOT ENTRIES';
    $('btn-shorts').textContent = ctl.shorts ? 'BOT SHORTS: ON' : 'BOT SHORTS: OFF';
    $('btn-lev').textContent = ctl.leverage === false ? 'LEVERAGE: OFF' : 'LEVERAGE: ON (MIS)';
    $('btn-guard').textContent = ctl.stop_guard === false ? 'STOP GUARD: OFF' : 'STOP GUARD: ON';
  } catch { /* offline */ }
}
document.addEventListener('live:data', paintPositions);
Z.on(() => loadCtl());
loadCtl(); setInterval(() => { if (!document.hidden) loadCtl(); }, 10000);
})();
