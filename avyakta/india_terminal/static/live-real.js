/* Avyakta Live: REAL MONEY (FYERS) panel. Off by default. When armed, new paper positions are copied to your
   FYERS account within the limits set here, each protected by a stop order at the exchange. Every action needs
   the administrator password; arming also needs the word LIVE typed. The server re-checks everything. */
(() => {
'use strict';
const {$, money, esc, api, toast} = Z;
const panel = document.createElement('section');
panel.className = 'panel real'; panel.id = 'real-panel';
$('controls-panel').after(panel);
let st = null, pending = null;

panel.innerHTML = `<div class="ph"><span><b>REAL MONEY · FYERS</b> <em>copies the paper fleet's new trades to your broker account when armed</em></span>
  <span class="tools"><button class="btn" id="rl-set">MONEY &amp; LIMITS</button><button class="btn" id="rl-pre">PREFLIGHT</button><button class="btn primary" id="rl-arm">ARM</button>
  <button class="btn" id="rl-disarm">DISARM</button><button class="btn danger" id="rl-flat">FLATTEN ALL</button></span></div>
  <div class="tiles" id="rl-tiles"></div><div id="rl-split"></div><div id="rl-pre-out"></div><div id="rl-pos"></div>
  <details class="how" open id="rl-check"><summary>Checklist for a trading day</summary><ol class="steps">
    <li>Before 9:15: run <code>~/ZillersIndia/mac/zillers.sh login</code> and sign in to FYERS (needed every day).</li>
    <li>Make sure Ollama is running (it approves or rejects every trade).</li>
    <li>System page: <b>START ALL</b> (runs every check, then starts the paper fleet; the header then shows PAPER RUNNING).</li>
    <li>Here: <b>MONEY &amp; LIMITS</b> once (e.g. ₹500, 2 companies, stop after a ₹50 loss), then <b>PREFLIGHT</b>.</li>
    <li>When every preflight line is green: <b>ARM</b>. It stays armed on later days; just log in each morning.</li>
    <li>Leave the Mac awake and online. Everything is closed by the 15:00 square-off.</li></ol></details>
  <details class="how"><summary>How real trading works</summary><p><b>ARM</b> starts copying: each <i>new</i> paper entry is sent to FYERS as a limit IOC order 0.2% beyond the paper price (never chased if the price has already moved 0.4% or the paper entry is over 2 minutes old), sized by your real limits below, and the moment it fills an <b>SL-M stop order</b> is placed at the exchange at the paper stop, so it stays protected even if this Mac goes offline. When the paper position closes (target, stop, square-off, manual close) the stop is cancelled and the real position closes at market. <b>DISARM</b> stops new entries; open real positions keep being managed. <b>FLATTEN ALL</b> disarms and closes every real position now. It disarms by itself on: the real daily loss limit (and flattens), three rejected orders in a row, a mismatch between FYERS positions and this mirror, or a position it cannot close. The paper HALT and loss breaker block new real entries. Shorts and delivery (CNC) are off unless you tick them. <b>Intraday leverage</b> (on unless you untick it) treats each company's share of the money as margin, using Zerodha's MIS leverage for the stock (at 5x, ₹20,000 buys ₹1,00,000 of shares); FYERS's own margin calculator is asked before each entry and the order is made smaller if needed. Profit and loss grow with the position, so the daily loss limit is reached sooner.</p>
  <p><b>Before arming:</b> SEBI's rules need a <b>static IP</b> registered on your FYERS API app (myapi.fyers.in) and orders sent from that IP, and a FYERS login with 2FA every trading day (<code>zillers.sh login</code>); arming stays on across days, and real orders simply wait until each day's login. Keep enough funds in FYERS. Real trading loses real money; paper results do not include slippage.</p></details>`;

document.body.insertAdjacentHTML('beforeend', `
<dialog id="dlg-real"><form method="dialog" id="f-real"><h3>Real money and limits</h3>
  <label>Investment amount the bot may use (₹) <input id="rl-cap" type="number" min="0" step="any" required></label>
  <label>Split between how many companies at a time <input id="rl-slots" type="number" min="1" max="10" step="1" required></label>
  <p class="note" id="rl-hint"></p>
  <label>Cap per company (₹, optional) <input id="rl-per" type="number" min="0" step="any" placeholder="no extra cap"></label>
  <label>Also watch this many affordable stocks <input id="rl-aff" type="number" min="0" max="10" step="1"></label>
  <label>Static IP registered on your FYERS API app <input id="rl-ip" placeholder="four numbers, e.g. 203.0.113.x" autocomplete="off"></label>
  <label>Stop for the day after a real loss of (₹) <input id="rl-loss" type="number" min="0" step="any" required></label>
  <label>Real trades per day, at most <input id="rl-max" type="number" min="0" max="50" step="1" required></label>
  <label class="chk"><input id="rl-lev" type="checkbox"> Use intraday leverage (Zerodha's MIS margin: at 5x, ₹20,000 buys ₹1,00,000 of shares)</label>
  <label>Highest leverage to use (1 to 5) <input id="rl-maxlev" type="number" min="1" max="5" step="0.5"></label>
  <p class="note">With leverage each company's share of the money is its margin, so it buys more shares and profit and loss are bigger in the same proportion. Before every leveraged entry FYERS's own margin calculator is asked, and the order is made smaller if FYERS needs more margin; if FYERS does not answer, that entry pays the full price. Delivery (CNC) is never leveraged.</p>
  <label class="chk"><input id="rl-short" type="checkbox"> Allow real SHORTS (sell first, intraday)</label>
  <label class="chk"><input id="rl-cnc" type="checkbox"> Allow real DELIVERY (CNC) trades</label>
  <p class="note">Delivery sells pay a FYERS DP charge of about ₹15 per stock per day, which is a big share of a small trade: keep it off for small amounts.</p>
  <p class="err" id="rl-err"></p><div class="row"><button type="button" class="btn" data-close>Cancel</button><button class="btn primary">Continue</button></div></form></dialog>
<dialog id="dlg-rpass"><form method="dialog" id="f-rpass"><h3 id="rp-title">Confirm</h3><p class="note" id="rp-what"></p>
  <label id="rp-live-l">Type LIVE to trade with real money <input id="rp-live" autocomplete="off"></label>
  <label>Administrator password <input id="rp-pw" type="password" autocomplete="current-password" required></label>
  <p class="err" id="rp-err"></p><div class="row"><button type="button" class="btn" data-close>Cancel</button><button class="btn danger">Confirm</button></div></form></dialog>`);
document.querySelectorAll('#dlg-real [data-close], #dlg-rpass [data-close]').forEach(b => b.addEventListener('click', () => b.closest('dialog').close()));

const need = () => Z.signedIn() || (Z.signIn(), false);
function hint() {
  const cap = +$('rl-cap').value || 0, n = Math.max(1, +$('rl-slots').value || 1);
  const lev = $('rl-lev').checked ? Math.min(5, Math.max(1, +$('rl-maxlev').value || 5)) : 1;
  $('rl-hint').textContent = cap ? `Each company starts with ${money(cap / n)}` + (lev > 1 ? ` of margin, which buys up to ${money(cap / n * lev)} of shares at ${lev}x` : '') +
    `. Money a purchase leaves unused rolls over to the next company; only stocks whose share price fits are bought.` : '';
}
['rl-cap', 'rl-slots', 'rl-maxlev', 'rl-lev'].forEach(id => $(id).addEventListener('input', hint));
function ask(title, what, needLive, run) {
  pending = run; $('rp-title').textContent = title; $('rp-what').textContent = what;
  $('rp-live-l').hidden = !needLive; $('rp-live').value = ''; $('rp-pw').value = ''; $('rp-err').textContent = '';
  $('dlg-rpass').showModal();
}
$('f-rpass').addEventListener('submit', async e => {
  e.preventDefault();
  try { await pending($('rp-pw').value, $('rp-live').value); $('dlg-rpass').close(); await load(); }
  catch (err) { $('rp-err').textContent = err.message; }
});
$('rl-set').addEventListener('click', () => {
  if (!need() || !st) return;
  const s = st.settings;
  $('rl-cap').value = s.capital_inr || ''; $('rl-slots').value = s.slots || 2; $('rl-per').value = s.per_trade_inr || '';
  $('rl-aff').value = s.affordable_picks ?? 5; $('rl-ip').value = s.static_ip || ''; $('rl-loss').value = s.daily_loss_inr || ''; hint();
  $('rl-max').value = s.max_trades_day ?? 3; $('rl-short').checked = !!s.allow_short; $('rl-cnc').checked = !!s.allow_cnc;
  $('rl-lev').checked = s.leverage !== false; $('rl-maxlev').value = s.max_leverage ?? 5; hint();
  $('rl-err').textContent = ''; $('dlg-real').showModal();
});
$('f-real').addEventListener('submit', e => {
  e.preventDefault();
  const body = {action: 'save', capital_inr: +$('rl-cap').value, slots: +$('rl-slots').value, per_trade_inr: +$('rl-per').value || 0,
                affordable_picks: +$('rl-aff').value, static_ip: $('rl-ip').value.trim(), daily_loss_inr: +$('rl-loss').value,
                max_trades_day: +$('rl-max').value, allow_short: $('rl-short').checked, allow_cnc: $('rl-cnc').checked,
                leverage: $('rl-lev').checked, max_leverage: +$('rl-maxlev').value || 5};
  if (!(body.max_leverage >= 1 && body.max_leverage <= 5)) { $('rl-err').textContent = 'Leverage must be between 1 and 5'; return; }
  if (body.per_trade_inr > body.capital_inr) { $('rl-err').textContent = 'The per-company cap cannot exceed the amount'; return; }
  if (body.daily_loss_inr > body.capital_inr) { $('rl-err').textContent = 'The daily loss limit cannot exceed the amount'; return; }
  $('dlg-real').close();
  ask('Save real-money limits', `${money(body.capital_inr)} split across ${body.slots} companies at a time` +
      `${body.per_trade_inr ? `, at most ${money(body.per_trade_inr)} each` : ''}, daily loss stop ${money(body.daily_loss_inr)}, ` +
      `${body.max_trades_day} trades/day, intraday leverage ${body.leverage ? `up to ${body.max_leverage}x` : 'off'}, ` +
      `shorts ${body.allow_short ? 'ON' : 'off'}, delivery ${body.allow_cnc ? 'ON' : 'off'}`, false,
      async pw => { await api('live/real', {...body, password: pw}); toast('Real-money limits saved'); });
});
$('rl-arm').addEventListener('click', () => {
  if (!need() || !st) return;
  const s = st.settings;
  ask('ARM real-money trading', `From now, new paper trades are copied to your FYERS account with REAL money: ${money(s.capital_inr)} ` +
      `split across ${s.slots} companies at a time` + (s.leverage !== false ? ` with intraday leverage up to ${s.max_leverage || 5}x (bigger positions, bigger profit and loss)` : '') +
      `, stopping for the day after a ${money(s.daily_loss_inr)} loss.`, true,
      async (pw, live) => { await api('live/real', {action: 'arm', confirm: live, password: pw}); toast('REAL TRADING ARMED', false); });
});
$('rl-pre').addEventListener('click', () => {
  if (!need()) return;
  ask('Preflight checks', 'Checks the FYERS login, funds, this Mac\'s internet address, Ollama and your limits. Places no order.', false, async pw => {
    const r = await api('live/real', {action: 'preflight', password: pw});
    toast('Preflight running…');
    for (let i = 0; i < 30; i++) {
      await new Promise(res => setTimeout(res, 1500));
      try { const c = await api('live/commands/' + r.command_id); if (c.status !== 'PENDING' && c.status !== 'RUNNING') { toast(c.result || c.status, c.status === 'DONE' && !/fix/.test(c.result || '')); break; } } catch { /* wait */ }
    }
    await load();
  });
});
$('rl-disarm').addEventListener('click', () => {
  if (!need()) return;
  ask('Disarm', 'Stop copying new trades. Open real positions keep their stops and exits.', false,
      async pw => { await api('live/real', {action: 'disarm', password: pw}); toast('Real trading disarmed'); });
});
$('rl-flat').addEventListener('click', () => {
  if (!need()) return;
  ask('FLATTEN ALL real positions', 'Disarm and close every real position the bot opened, at market, during market hours.', false,
      async pw => { await api('live/real', {action: 'flatten', password: pw}); toast('Flatten requested: the fleet closes them within seconds'); });
});

// FYERS Standard plan: 5,000 data requests a day, shared by the fleet, Desk charts and backfills (this app stops at 4,500).
function dataTile(d) {
  if (!d) return ['FYERS DATA TODAY', '—'];
  const n = x => Number(x || 0).toLocaleString('en-IN');
  return ['FYERS DATA TODAY', `${n(d.used)} / ${n(d.cap)} used` + (d.strikes ? ` · rate-limited ${d.strikes}×` : ''),
          d.remaining < 1500 || d.strikes >= 2 ? 'warn' : ''];
}

const STATE_CLS = {OPEN: 'up', ENTERING: 'warn', EXITING: 'warn', CLOSED: '', SKIPPED: 'muted', FAILED: 'dn', STUCK: 'dn'};
function paint() {
  const s = st.settings, armed = s.armed;
  panel.classList.toggle('armed', !!armed);
  $('rl-arm').disabled = !!armed; $('rl-disarm').disabled = !armed;
  const open = st.positions.filter(p => ['ENTERING', 'OPEN', 'EXITING', 'STUCK'].includes(p.state));
  $('rl-tiles').innerHTML = [
    ['STATUS', armed ? 'ARMED · REAL ORDERS' : (s.flatten ? 'FLATTENING' : 'OFF · paper only'), armed ? 'dn' : ''],
    ['FYERS LOGIN', st.token_valid ? 'OK today' : 'needed (zillers.sh login)', st.token_valid ? 'up' : 'warn'],
    ['OPEN REAL', String(open.length)], ['REAL TRADES TODAY', `${st.trades_today} / ${s.max_trades_day}`],
    ['REALISED TODAY', money(st.realised_today), st.realised_today >= 0 ? 'up' : 'dn'],
    ['MONEY', s.capital_inr ? `${money(s.capital_inr)} · ${s.slots} companies · stop at −${money(s.daily_loss_inr)}` : 'not set'],
    ['LEVERAGE', s.leverage !== false ? `intraday up to ${s.max_leverage || 5}x` : 'off (full price)'],
    dataTile(st.data_allowance),
  ].map(([k, v, c = '']) => `<div><span>${esc(k)}</span><b class="${c}">${esc(v)}</b></div>`).join('') +
    (s.disarm_reason && !armed ? `<p class="note">Last disarm: ${esc(s.disarm_reason)}</p>` : '');
  const b = st.budget || {};
  const lev = s.leverage !== false ? Math.min(5, s.max_leverage || 5) : 1;
  $('rl-split').innerHTML = s.capital_inr ? `<p class="note">Money now: ${money(b.pot)} in the pot · ${money(b.in_use)} ${lev > 1 ? 'blocked as margin' : 'in shares'} · ${money(b.free)} free · ` +
    `${b.free_slots} of ${s.slots} company slots free · next company gets up to <b>${money(b.next_trade)}</b>` +
    (lev > 1 ? `, which buys up to <b>${money(b.next_trade * lev)}</b> of an intraday stock at ${lev}x (FYERS's own margin decides the final size)` : '') + '.</p>' : '';
  const pf = st.preflight;
  $('rl-pre-out').innerHTML = pf ? `<p class="note">Preflight ${esc(new Date(pf.time * 1000).toLocaleString('en-GB', {timeZone: 'Asia/Kolkata'}))} IST</p>` +
    Z.table(['Check', 'Result', 'Detail'], pf.checks.map(c => `<tr><td>${esc(c.name)}</td><td class="${c.ok === true ? 'up' : c.ok === false ? 'dn' : 'warn'}">` +
      `${c.ok === true ? 'OK' : c.ok === false ? 'FIX' : 'CHECK'}</td><td class="muted wrap">${esc(c.detail)}</td></tr>`)) : '';
  $('rl-pos').innerHTML = Z.table(['Stock', 'Direction', 'State', '#Real qty', '#Leverage', '#Paper qty', '#Entry', '#Stop', '#Exit', '#Gross', 'Note'],
    st.positions.slice().reverse().map(p => {
      const g = p.exit_px != null && p.entry_px != null ? (p.direction === 'SHORT' ? -1 : 1) * (p.exit_px - p.entry_px) * p.qty : null;
      return `<tr><td>${esc(p.symbol)}</td><td><b class="${p.direction === 'SHORT' ? 'dn' : 'up'}">${esc(p.direction)}</b></td>` +
        `<td class="${STATE_CLS[p.state] || ''}">${esc(p.state)}</td><td class="num">${p.qty || '—'}</td><td class="num">${(p.leverage || 1) > 1 ? esc(+(+p.leverage).toFixed(2)) + 'x' : '—'}</td><td class="num">${p.paper_qty ?? '—'}</td>` +
        `<td class="num">${p.entry_px != null ? money(p.entry_px) : '—'}</td><td class="num">${money(p.stop)}</td><td class="num">${p.exit_px != null ? money(p.exit_px) : '—'}</td>` +
        `<td class="num ${g == null ? '' : g >= 0 ? 'up' : 'dn'}">${g == null ? '—' : money(g)}</td><td class="muted">${esc(p.reason || '')}</td></tr>`;
    }), 'No real trades today.') +
    '<details class="how"><summary>Real-order log</summary>' + Z.table(['Time', 'Event', 'Stock', 'Detail'], st.events.slice(0, 40).map(e =>
      `<tr><td class="muted">${esc((e.time || '').slice(11, 19))}</td><td>${esc(e.kind)}</td><td>${esc(e.symbol || '')}</td><td class="muted">${esc(e.detail)}</td></tr>`),
      'No real-order events yet.') + '</details>';
}

async function load() {
  if (!Z.status) await Z.refresh();                       // the page has only just opened: who is signed in is still on its way
  if (!Z.signedIn()) {
    st = null;
    $('rl-tiles').innerHTML = '<p class="muted">Sign in as administrator to see real-money trading.</p>';
    for (const id of ['rl-split', 'rl-pre-out', 'rl-pos']) $(id).innerHTML = '';
    return;
  }
  try { st = await api('live/real'); paint(); } catch (e) { $('rl-tiles').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
}
Z.on(() => load());
load(); setInterval(() => { if (!document.hidden) load(); }, 8000);
})();
