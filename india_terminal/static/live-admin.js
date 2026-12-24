/* ZILLERS India Live: admin controls. Manual paper trades, close / edit a position, pause bot entries and the
   stocks the bot trades. Each action needs the administrator signed in AND the password typed again; the
   server re-checks both. Manual orders still pass every risk limit in the paper ledger. */
(() => {
'use strict';
const {$, num, money, esc, api, toast} = Z;
const panel = $('controls-panel');
let ctl = {}, pendingAction = null;

panel.innerHTML = `<div class="ph"><span><b>ADMIN CONTROLS</b> <em>paper only · password on every action</em></span>
  <span class="tools"><button class="btn primary" id="btn-manual">+ MANUAL TRADE</button><button class="btn" id="btn-stocks">STOCKS</button>
  <button class="btn" id="btn-pause">PAUSE BOT ENTRIES</button><span class="chip" id="ctl-state">…</span></span></div>
  <div id="positions-ctl"></div>
  <details class="how"><summary>What these controls do</summary><p><b>Manual trade</b> buys through the running paper fleet at the live ask, with your stop and target. It skips the AI debate, because you decided, but must pass every ledger limit: NSE session, exchange controls (surveillance, circuit band, spread, depth), the cash you have, a known sector, correlation with what you hold, cooldowns, and a target worth at least 3× the round-trip charges. Your amount can only make the order smaller than the risk caps allow. The two <b>Intraday book</b> choices use that book's own money and limits; close them on the Bots page. <b>Close</b> sells at the live bid. <b>Edit</b> moves the stop and target (stop &lt; last price &lt; target). <b>Pause</b> stops new bot entries while exits keep working. <b>Stocks</b> pins stocks the bot always watches, plus N scanner picks.</p></details>`;
document.body.insertAdjacentHTML('beforeend', `
<dialog id="dlg-manual"><form method="dialog" id="f-manual"><h3>Manual paper trade <em>long only</em></h3>
  <label>Stock <input id="mt-sym" list="mt-syms" required autocomplete="off" placeholder="e.g. RELIANCE"></label><datalist id="mt-syms"></datalist>
  <label>Amount (₹) <input id="mt-inr" type="number" min="1000" max="10000000" step="any" value="50000" required></label>
  <label>Product <select id="mt-prod"><option value="CNC">CNC (delivery)</option><option value="MIS">MIS (intraday, flat by 15:00)</option><option value="LONG">Intraday book: buy first</option><option value="SHORT">Intraday book: sell short first</option></select></label>
  <label>Stop-loss % <input id="mt-stop" type="number" min="0.5" max="20" step="0.1" value="2" required></label>
  <label>Take-profit % <input id="mt-target" type="number" min="0.2" max="100" step="0.1" value="4" required></label>
  <p class="err" id="mt-err"></p><div class="row"><button type="button" class="btn" data-close>Cancel</button><button class="btn primary">Continue</button></div></form></dialog>
<dialog id="dlg-stocks"><form method="dialog" id="f-stocks"><h3>Stocks the bot trades</h3>
  <label>Pinned stocks (comma separated, max 25) <input id="st-pinned" placeholder="RELIANCE, TCS"></label>
  <label>Plus scanner picks (0-20) <input id="st-picks" type="number" min="0" max="20" value="20"></label>
  <p class="note">Pinned stocks are always watched; every trade still has to pass the exchange controls and risk limits.</p>
  <p class="err" id="st-err"></p><div class="row"><button type="button" class="btn" data-close>Cancel</button><button class="btn primary">Continue</button></div></form></dialog>
<dialog id="dlg-edit"><form method="dialog" id="f-edit"><h3>Edit <span id="ed-sym"></span></h3>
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
  $('mt-err').textContent = ''; $('dlg-manual').showModal();
});
$('f-manual').addEventListener('submit', e => {
  e.preventDefault();
  const body = {symbol: $('mt-sym').value.trim().toUpperCase(), inr: +$('mt-inr').value, product: $('mt-prod').value,
                stop_pct: +$('mt-stop').value, target_pct: +$('mt-target').value};
  $('dlg-manual').close();
  const short = body.product === 'SHORT', where = body.product.length > 3 ? 'intraday book' : body.product;
  confirmWith(`Paper ${short ? 'SHORT SALE' : 'BUY'} of up to ${money(body.inr)} of ${body.symbol} (${where}), stop ${short ? '+' : '−'}${body.stop_pct}%, target ${short ? '−' : '+'}${body.target_pct}%`, async pw => {
    const r = await api('live/manual', {...body, password: pw}); track(r.command_id, `${short ? 'Short' : 'Buy'} ${body.symbol}`);
  });
});
$('btn-stocks').addEventListener('click', () => {
  if (!needAdmin()) return;
  $('st-pinned').value = (ctl.pinned || []).join(', '); $('st-picks').value = ctl.picks ?? 20; $('st-err').textContent = '';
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
  $('positions-ctl').innerHTML = held.length ? '<div class="tbl-wrap"><table class="tbl"><thead><tr><th>Stock</th><th class="num">Qty</th><th class="num">Entry</th>' +
    '<th class="num">Last</th><th class="num">Stop</th><th class="num">Target</th><th></th></tr></thead><tbody>' + held.map(t =>
      `<tr><td>${esc(t.symbol)}</td><td class="num">${t.position.qty}</td><td class="num">${money(t.position.entry)}</td><td class="num">${money(t.price)}</td>` +
      `<td class="num">${money(t.position.stop)}</td><td class="num">${money(t.position.target)}</td>` +
      `<td><button class="btn sm" data-edit="${esc(t.symbol)}" data-stop="${t.position.stop}" data-target="${t.position.target}">EDIT</button> ` +
      `<button class="btn sm danger" data-close-pos="${esc(t.symbol)}">CLOSE</button></td></tr>`).join('') + '</tbody></table></div>'
    : `<p class="muted">${d.signed_in ? 'No open paper positions.' : 'Sign in to see and manage positions.'}</p>`;
}
$('positions-ctl').addEventListener('click', e => {
  const ed = e.target.closest('[data-edit]'), cl = e.target.closest('[data-close-pos]');
  if (!needAdmin()) return;
  if (ed) { $('ed-sym').textContent = ed.dataset.edit; $('ed-stop').value = ed.dataset.stop; $('ed-target').value = ed.dataset.target; $('ed-err').textContent = ''; $('dlg-edit').showModal(); }
  if (cl) confirmWith(`Close the paper position in ${cl.dataset.closePos} at the live bid`, async pw => {
    const r = await api('live/position', {action: 'close', symbol: cl.dataset.closePos, password: pw}); track(r.command_id, `Close ${cl.dataset.closePos}`);
  });
});

async function loadCtl() {
  try {
    ctl = await api('live/controls');
    $('ctl-state').innerHTML = `${ctl.running ? '<b class="up">FLEET RUNNING</b>' : '<b>FLEET STOPPED</b>'}${ctl.halted ? ' · <b class="dn">HALTED</b>' : ''}` +
      `${ctl.paused ? ' · <b class="warn">ENTRIES PAUSED</b>' : ''} · ${ctl.pinned.length} pinned + ${ctl.picks} picks`;
    $('btn-pause').textContent = ctl.paused ? 'RESUME BOT ENTRIES' : 'PAUSE BOT ENTRIES';
  } catch { /* offline */ }
}
document.addEventListener('live:data', paintPositions);
Z.on(() => loadCtl());
loadCtl(); setInterval(() => { if (!document.hidden) loadCtl(); }, 10000);
})();
