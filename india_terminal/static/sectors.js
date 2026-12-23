/* ZILLERS India · Sectors: board sectors against NIFTY 50 over four ranges, one sector's breadth and members, and one
   stock against its sector. Reads /api/sectors* (local archive only). Ported from market-lab's Sector Map. */
(() => {
'use strict';
const {$, pct, num, money, esc, api, table, when, toast} = Z;
Z.header('SECTORS');
const q = new URLSearchParams(location.search);
const st = {range: q.get('range') || 'today', sector: q.get('sector'), symbol: q.get('symbol'), map: null, detail: null, stock: null};
const cls = n => n == null ? '' : n >= 0 ? 'up' : 'dn';
const RANGES = {today: 'Today', w1: '1 week', m1: '1 month', m3: '3 months'};

function save() {
  const p = new URLSearchParams({range: st.range});
  if (st.sector) p.set('sector', st.sector);
  if (st.symbol) p.set('symbol', st.symbol);
  history.replaceState(null, '', '/sectors?' + p);
}

// ------------------------------------------------------------------------------------------------------ the map
async function loadMap() {
  document.querySelectorAll('#range button').forEach(b => b.classList.toggle('on', b.dataset.r === st.range));
  try {
    st.map = await api('sectors?range=' + st.range);
    paintMap();
  } catch (e) { $('map').innerHTML = `<p class="err">${esc(e.message)}</p>`; }
}

function paintMap() {
  const m = st.map, term = $('find').value.trim().toLowerCase();
  const rows = m.sectors.filter(r => !term || r.name.toLowerCase().includes(term));
  const nifty = m.nifty.move;
  const scale = Math.max(0.005, ...m.sectors.map(r => Math.abs(r.move || 0)), Math.abs(nifty || 0));
  const at = v => 50 + (v / scale) * 48;
  $('map-meta').textContent = `${RANGES[m.range]} · NIFTY 50 ${pct(nifty)} (${m.nifty.basis}) · ${m.beating} of ${m.count} sectors beating it · ` +
    `session ${m.session || '—'}` + (m.range === 'today' && m.quotes_at ? ` · quotes to ${when(m.quotes_at)}` : '');
  $('climbers').innerHTML = m.climbers.length ? '<span class="muted" style="font-size:11px">Rank moves:</span>' + m.climbers.map(c =>
    `<span class="chip" title="rank ${c.from} → ${c.to}"><b class="${c.to < c.from ? 'up' : 'dn'}">${c.to < c.from ? '▲' : '▼'}${Math.abs(c.from - c.to)}</b> ${esc(c.name)}</span>`).join('') : '';
  const head = `<div class="srow head"><span class="rk">#</span><span>Δ</span><span>Sector</span><span>Move (bar) vs NIFTY</span>` +
    `<span class="mv">Move</span><span class="mv hide-s">vs NIFTY</span><span class="muted hide-s">&gt;50DMA</span><span class="muted hide-s">trail</span></div>`;
  $('map').innerHTML = head + rows.map(r => {
    const v = r.move || 0, d = r.rank_before && r.rank ? r.rank_before - r.rank : null;
    const left = Math.min(at(0), at(v)), width = Math.abs(at(v) - at(0));
    return `<div class="srow${r.name === st.sector ? ' sel' : ''}" data-s="${esc(r.name)}" role="button" tabindex="0" aria-label="${esc(r.name)} ${pct(r.move)}">` +
      `<span class="rk">${r.rank ?? '—'}</span>` +
      `<span class="ch ${d > 0 ? 'up' : d < 0 ? 'dn' : 'muted'}">${d == null ? '' : d > 0 ? '▲' + d : d < 0 ? '▼' + (-d) : '·'}</span>` +
      `<span class="nm" title="${r.members} stocks · ${money(r.turnover)} daily turnover (members' medians added up)">${esc(r.name)} <span class="muted" style="font-size:10px">${r.members}</span></span>` +
      `<span class="bar"><span class="zero" style="left:${at(0)}%"></span>${nifty != null ? `<span class="nifty" style="left:${at(nifty)}%" title="NIFTY 50 ${pct(nifty)}"></span>` : ''}` +
      `<i style="left:${left}%;width:${width}%;background:${(r.vs_nifty ?? 0) >= 0 ? 'var(--green)' : 'var(--red)'};opacity:.85"></i></span>` +
      `<span class="mv ${cls(r.move)}">${pct(r.move)}</span><span class="mv hide-s ${cls(r.vs_nifty)}">${pct(r.vs_nifty)}</span>` +
      `<span class="muted hide-s">${r.above50 == null ? '—' : Math.round(r.above50 * 100) + '%'}</span>` +
      `<span class="hide-s" title="weekly rank, oldest first: ${esc(r.rank_hist.join(' · '))}">${ZP.spark(r.rank_hist, {color: '#9aa0ab', invert: true})}</span></div>`;
  }).join('');
}

$('map').addEventListener('click', e => { const r = e.target.closest('.srow[data-s]'); if (r) openSector(r.dataset.s); });
$('map').addEventListener('keydown', e => { const r = e.target.closest('.srow[data-s]'); if (r && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); openSector(r.dataset.s); } });
$('range').addEventListener('click', e => { const b = e.target.closest('button'); if (b) { st.range = b.dataset.r; save(); loadMap(); } });
$('find').addEventListener('input', () => st.map && paintMap());
$('find').addEventListener('keydown', async e => {
  if (e.key !== 'Enter') return;
  const v = $('find').value.trim().toUpperCase();
  if (/^[A-Z0-9&-]{1,24}$/.test(v) && !(st.map && st.map.sectors.some(r => r.name.toUpperCase().includes(v)))) {
    try { await openStock(v, true); $('find').value = ''; paintMap(); } catch (err) { toast(err.message, false); }
  }
});

// ------------------------------------------------------------------------------------------------------ a sector
async function openSector(name, keepStock = false) {
  st.sector = name; if (!keepStock) st.symbol = null; save();
  if (st.map) paintMap();
  $('sec-title').textContent = name.toUpperCase();
  $('sec-body').innerHTML = '<p class="muted wait">Loading…</p>';
  try { st.detail = await api('sectors/detail?name=' + encodeURIComponent(name)); paintSector(); }
  catch (e) { $('sec-body').innerHTML = `<p class="err">${esc(e.message)}</p>`; }
}

function paintSector() {
  const d = st.detail, b = d.breadth, n = b.n || 1;
  $('sec-meta').textContent = `${d.members} stocks · equal-weight · closed bars to ${when(d.as_of)}`;
  const moves = Object.entries(d.moves).map(([k, v]) =>
    `<tr><td>${esc(RANGES[k])}</td><td class="num ${cls(v.sector)}">${pct(v.sector)}</td><td class="num ${cls(v.nifty)}">${pct(v.nifty)}</td><td class="num ${cls(v.gap)}">${pct(v.gap)}</td></tr>`);
  const tile = (k, v, tip) => `<div title="${esc(tip)}"><span>${esc(k)}</span><b>${v}</b></div>`;
  const share = x => `${x} <span class="muted" style="font-size:11px">${Math.round(x / n * 100)}%</span>`;
  const mini = rows => table(['Stock', '#1W', '#1M', '#Price'], rows.map(r =>
    `<tr data-sym="${esc(r.symbol)}"><td><b>${esc(r.symbol)}</b></td><td class="num ${cls(r.w1)}">${pct(r.w1)}</td><td class="num ${cls(r.m1)}">${pct(r.m1)}</td><td class="num">${num(r.price)}</td></tr>`), '—');
  $('sec-body').innerHTML =
    table(['Range', '#Sector', '#NIFTY 50', '#Gap'], moves) +
    `<div class="bt3">${tile('Above 50-DMA', share(b.above50), 'close above its 50-day average')}${tile('A week ago', share(b.above50_wk), 'above its 50-day average 5 sessions ago')}` +
    `${tile('Rose this week', share(b.rose_week), '5-session return above zero')}${tile('Near 52w high', share(b.near_high), 'within 5% of the 52-week high')}` +
    `${tile('Busy volume', share(b.busy), "last session's volume over 1.5x the 50-day average")}</div>` +
    `<div class="legend"><span><i style="background:var(--blue)"></i>${esc(d.name)} (equal-weight)</span><span><i style="background:var(--amber)"></i>NIFTY 50</span><span>rebased to 100, last 60 sessions</span></div>` +
    `<svg class="ch" id="sec-chart" role="img" aria-label="${esc(d.name)} against NIFTY 50"></svg>` +
    `<p class="note">Weekly rank by 1-month move (oldest → latest): <b style="font-family:var(--mono)">${esc(d.rank_hist.map(x => x ?? '—').join(' · '))}</b></p>` +
    `<div class="lists clickable"><div><h4>LEADING THIS WEEK</h4>${mini(d.movers)}</div><div><h4>LAGGING THIS WEEK</h4>${mini(d.laggards)}</div></div>` +
    `<h4 style="margin:10px 0 4px;font-size:11px;letter-spacing:.08em;color:var(--muted)">ALL MEMBERS · by liquidity rank</h4>` +
    `<div class="clickable">${table(['#Rank', 'Stock', '#Price', '#Today', '#1W', '#1M', '#3M', '#From high', '#Vol ×', '>50DMA'], d.stocks.map(r =>
      `<tr data-sym="${esc(r.symbol)}"${r.symbol === st.symbol ? ' class="sel"' : ''}><td class="num">${r.rank ?? '—'}</td><td><b>${esc(r.symbol)}</b>${r.live ? ' <span class="muted" title="live quote">●</span>' : ''}</td>` +
      `<td class="num">${num(r.price)}</td><td class="num ${cls(r.today)}">${pct(r.today)}</td><td class="num ${cls(r.w1)}">${pct(r.w1)}</td>` +
      `<td class="num ${cls(r.m1)}">${pct(r.m1)}</td><td class="num ${cls(r.m3)}">${pct(r.m3)}</td><td class="num">${pct(r.from_high, 1)}</td>` +
      `<td class="num">${r.vol_ratio == null ? '—' : num(r.vol_ratio, 1)}</td><td>${r.above50 == null ? '—' : r.above50 ? '<span class="up">yes</span>' : '<span class="dn">no</span>'}</td></tr>`), 'No members.', true)}</div>`;
  drawSector();
}
function drawSector() {
  const d = st.detail, svg = $('sec-chart');
  if (!d || !svg) return;
  const labels = d.chart.dates.map(s => new Date(s + 'T00:00:00+05:30').toLocaleDateString('en-IN', {day: '2-digit', month: 'short'}));
  ZP.lines(svg, [{values: d.chart.nifty, color: ZP.C.amber, width: 1.3}, {values: d.chart.sector, color: ZP.C.blue, width: 1.8}],
           {h: 190, base: 100, labels, fmt: v => v.toFixed(0)});
}
$('sec-body').addEventListener('click', e => { const r = e.target.closest('tr[data-sym]'); if (r) openStock(r.dataset.sym); });

// ------------------------------------------------------------------------------------------------------ a stock
async function openStock(sym, follow = false) {
  $('stk-body').innerHTML = '<p class="muted wait">Loading…</p>';
  try {
    const s = await api('sectors/stock?symbol=' + encodeURIComponent(sym));
    st.stock = s; st.symbol = s.symbol; save();
    if (follow || st.sector !== s.sector) await openSector(s.sector, true);
    paintStock();
  } catch (e) { $('stk-body').innerHTML = `<p class="err">${esc(e.message)}</p>`; if (follow) throw e; }
}
function paintStock() {
  const s = st.stock, r = s.row;
  $('stk-title').textContent = `${s.symbol} VS ${s.sector.toUpperCase()}`;
  $('stk-meta').textContent = `rank ${s.rank.pos ?? '—'} of ${s.rank.of} in the sector by 1-week move · liquidity rank ${r.rank ?? '—'}`;
  $('stk-desk').href = '/?symbol=' + encodeURIComponent(s.symbol);
  const vr = s.volume.ratio;
  $('stk-body').innerHTML =
    `<div class="bt3"><div><span>Price</span><b>${num(r.price)}</b></div><div><span>Today</span><b class="${cls(r.today)}">${pct(r.today)}</b></div>` +
    `<div><span>From 52w high</span><b>${pct(r.from_high, 1)}</b></div><div><span>50-DMA</span><b>${num(r.dma50)}</b></div>` +
    `<div title="last session's volume against the 50-day average"><span>Volume vs normal</span><b>${vr == null ? '—' : num(vr, 2) + '×'}</b></div></div>` +
    table(['Range', '#Stock', '#Sector', '#NIFTY 50', '#Stock − sector'], s.against.map(a =>
      `<tr><td>${esc(a.label)}</td><td class="num ${cls(a.stock)}">${pct(a.stock)}</td><td class="num ${cls(a.sector)}">${pct(a.sector)}</td>` +
      `<td class="num ${cls(a.nifty)}">${pct(a.nifty)}</td><td class="num ${cls(a.gap)}">${pct(a.gap)}</td></tr>`)) +
    `<div class="legend" style="margin-top:8px"><span><i style="background:#fff"></i>${esc(s.symbol)}</span><span><i style="background:var(--blue)"></i>${esc(s.sector)}</span><span><i style="background:var(--amber)"></i>NIFTY 50</span><span>rebased to 100 · 63 sessions</span></div>` +
    `<svg class="ch" id="stk-chart" role="img" aria-label="${esc(s.symbol)} against its sector and NIFTY 50"></svg>` +
    `<h4 style="margin:10px 0 4px;font-size:11px;letter-spacing:.08em;color:var(--muted)">PEERS · most liquid first</h4>` +
    `<div class="clickable">${table(['Stock', '#Price', '#Today', '#1W', '#1M', '#3M'], s.peers.map(p =>
      `<tr data-sym="${esc(p.symbol)}"><td><b>${esc(p.symbol)}</b></td><td class="num">${num(p.price)}</td><td class="num ${cls(p.today)}">${pct(p.today)}</td>` +
      `<td class="num ${cls(p.w1)}">${pct(p.w1)}</td><td class="num ${cls(p.m1)}">${pct(p.m1)}</td><td class="num ${cls(p.m3)}">${pct(p.m3)}</td></tr>`), 'No peers.')}</div>`;
  drawStock();
}
function drawStock() {
  const s = st.stock, svg = $('stk-chart');
  if (!s || !svg) return;
  const labels = s.lines.dates.map(x => new Date(x + 'T00:00:00+05:30').toLocaleDateString('en-IN', {day: '2-digit', month: 'short'}));
  ZP.lines(svg, [{values: s.lines.nifty, color: ZP.C.amber, width: 1.2}, {values: s.lines.sector, color: ZP.C.blue, width: 1.4},
                 {values: s.lines.stock, color: '#ffffff', width: 1.8}], {h: 180, base: 100, labels, fmt: v => v.toFixed(0)});
}
$('stk-body').addEventListener('click', e => { const r = e.target.closest('tr[data-sym]'); if (r) openStock(r.dataset.sym); });

ZP.onResize(() => { drawSector(); drawStock(); });
(async () => {
  await loadMap();
  const first = st.sector || (st.map && st.map.sectors[0] && st.map.sectors[0].name);
  if (st.symbol) await openStock(st.symbol, true);
  else if (first) await openSector(first);
})();
setInterval(() => { if (!document.hidden) loadMap(); }, 120000);
})();
