/* Avyakta System: viewer access (personal invite links for the public tunnel; administrator only). */
(() => {
'use strict';
const {$, esc, api, toast, table} = Z;
const day = t => t ? new Date(t * 1000).toLocaleString('en-IN', {timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false}) : '—';
let lastLink = null;

function form(hosts) {
  return `<form id="inv-form" class="tools" style="flex-wrap:wrap;gap:8px;margin:6px 0">` +
    `<label class="muted">For <input id="inv-name" maxlength="40" placeholder="name" required style="width:160px"></label>` +
    `<label class="muted">Valid <select id="inv-days"><option value="1">1 day</option><option value="7">7 days</option><option value="30" selected>30 days</option><option value="90">90 days</option><option value="365">1 year</option></select></label>` +
    `<label class="muted">Devices <select id="inv-devices"><option>1</option><option selected>2</option><option>3</option><option>5</option></select></label>` +
    `<button class="btn primary">CREATE INVITE</button></form>` +
    (hosts.length ? '' : `<p class="note warn">No public host is configured yet, so invites only produce a path. Start the terminal with <code>--public-port 8911 --public-host your.domain</code> (see docs/ZILLERS_INDIA_PUBLIC_LINK.md).</p>`) +
    `<div id="inv-new"></div>`;
}

/** The personalised message sent with each invite: greeting with the person's name, what they get, their link,
 *  how to open it, and its limits. */
function inviteMessage(inv) {
  const first = String(inv.name).trim().split(/\s+/)[0];
  const until = new Date(inv.expires * 1000).toLocaleDateString('en-IN', {day: 'numeric', month: 'long', year: 'numeric', timeZone: 'Asia/Kolkata'});
  const n = inv.devices || 1;
  return `Hi ${first} 👋\n\n` +
    `You're invited to Avyakta, my private NSE trading research terminal: live prices, the stock scanner, ` +
    `the strategy Lab, the paper-trading bots and their P&L.\n\n` +
    `Your personal access link:\n${inv.link || location.origin + inv.path}\n\n` +
    `1. Open the link on your phone or laptop.\n` +
    `2. Tap "Open Avyakta on this device".\n\n` +
    `It works on ${n} device${n > 1 ? 's' : ''} until ${until}. It's made just for you, so please don't forward it.\n\n` +
    `Paper trading research only · not investment advice.`;
}

function paintNew() {
  if (!lastLink) { $('inv-new').innerHTML = ''; return; }
  const text = inviteMessage(lastLink), link = lastLink.link || lastLink.path;
  const wa = 'https://wa.me/?text=' + encodeURIComponent(text);
  const tg = 'https://t.me/share/url?url=' + encodeURIComponent(link) + '&text=' + encodeURIComponent(text.replace(link, '').replace(/\n{3,}/g, '\n\n'));
  $('inv-new').innerHTML = `<p class="note">Invite for <b>${esc(lastLink.name)}</b>. The link is shown <b>only now</b>: send this message privately. ` +
    `Anyone holding the link can open the terminal on up to ${lastLink.devices || 1} device(s) until it expires or you revoke it.</p>` +
    `<textarea id="inv-msg" rows="13" style="width:100%;font:13px/1.5 inherit;padding:10px;resize:vertical" aria-label="Invite message">${esc(text)}</textarea>` +
    `<div class="tools" style="gap:8px;flex-wrap:wrap;margin-top:6px">` +
    `<button class="btn primary" id="inv-copy-msg" type="button">COPY MESSAGE</button>` +
    `<a class="btn" href="${esc(wa)}" target="_blank" rel="noopener noreferrer">SEND ON WHATSAPP</a>` +
    `<a class="btn" href="${esc(tg)}" target="_blank" rel="noopener noreferrer">SEND ON TELEGRAM</a>` +
    (navigator.share ? `<button class="btn" id="inv-share" type="button">SHARE…</button>` : '') +
    `<button class="btn" id="inv-copy" type="button">COPY LINK ONLY</button></div>` +
    `<input id="inv-link" readonly value="${esc(link)}" style="position:absolute;left:-9999px" aria-hidden="true" tabindex="-1">`;
  const copy = async (value, what) => {
    try { await navigator.clipboard.writeText(value); toast(`${what} copied`); }
    catch { $('inv-msg').select(); toast('Select the message and copy it', false); }
  };
  $('inv-copy-msg').addEventListener('click', () => copy($('inv-msg').value, 'Invite message'));
  $('inv-copy').addEventListener('click', () => copy(link, 'Invite link'));
  if ($('inv-share')) $('inv-share').addEventListener('click', () => navigator.share({title: 'Avyakta invite', text: $('inv-msg').value}).catch(() => {}));
}

async function load() {
  const box = $('access');
  if (!Z.signedIn()) { box.innerHTML = '<p class="muted">Sign in as administrator to manage invites.</p>'; return; }
  let d;
  try { d = await api('access'); } catch (e) { box.innerHTML = `<p class="muted">${esc(e.message)}</p>`; return; }
  const hosts = d.public_hosts || [];
  $('access-meta').textContent = hosts.length ? `public link https://${hosts[0]} · invite only · read-only` : 'public link not configured';
  const active = (d.invites || []).filter(i => i.status === 'ACTIVE').length;
  box.innerHTML = form(hosts) + table(['Status', 'For', 'Created', 'Expires', 'Devices used', 'Last seen', ''], (d.invites || []).map(i =>
    `<tr><td><span class="st ${i.status === 'ACTIVE' ? 'ok' : 'skipped'}">${esc(i.status)}</span></td><td>${esc(i.name)}</td>` +
    `<td class="muted">${day(i.created)}</td><td class="muted">${day(i.expires)}</td><td class="num">${i.used} / ${i.devices}</td>` +
    `<td class="muted">${day(i.last_seen)}</td>` +
    `<td>${i.status === 'ACTIVE' ? (i.used ? `<button class="btn sm" data-reset="${i.id}" title="Sign out its devices so the same link works again">RESET DEVICES</button> ` : '') +
      `<button class="btn sm" data-revoke="${i.id}">REVOKE</button>` : ''}</td></tr>`),
    'No invites yet. Create one per person you want to let in.') +
    `<p class="note">${active} active invite${active === 1 ? '' : 's'}. Viewers see every page (prices, scanner, Lab, bots, paper P&amp;L) but cannot use any control: ` +
    `START, HALT, manual trades and settings still need the administrator password. Strangers who find the address only see a locked page.</p>`;
  paintNew();
  $('inv-form').addEventListener('submit', async e => {
    e.preventDefault();
    try {
      lastLink = await api('access/invite', {name: $('inv-name').value, days: +$('inv-days').value, devices: +$('inv-devices').value});
      toast(`Invite created for ${lastLink.name}`); load();
    } catch (err) { toast(err.message, false); }
  });
}

$('access').addEventListener('click', async e => {
  const r = e.target.closest('[data-reset]');
  if (r) {
    if (!confirm('Sign out every device on this invite? The same link then works again on its device limit.')) return;
    try { await api('access/reset', {id: +r.dataset.reset}); toast('Devices reset: the link works again'); load(); } catch (err) { toast(err.message, false); }
    return;
  }
  const b = e.target.closest('[data-revoke]'); if (!b) return;
  if (!confirm('Revoke this invite? Everyone using it loses access immediately.')) return;
  try { await api('access/revoke', {id: +b.dataset.revoke}); toast('Invite revoked'); load(); } catch (err) { toast(err.message, false); }
});
Z.on(what => { if (what === 'auth') { lastLink = null; load(); } });
// The header's first status refresh decides whether we are signed in; wait for it.
(function first(n) { if (Z.status || n > 40) load(); else setTimeout(() => first(n + 1), 150); })(0);
})();
