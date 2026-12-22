/* Avyakta chart measurement tool for the Desk candlestick chart (TradingView Lightweight Charts 4.2).
 *
 * Gesture: right-click and drag from one candle or price point to another (Ctrl+drag on a Mac trackpad).
 * Touch screens and anyone who prefers the left button: switch on the MEASURE button, then drag with one finger
 * or the left button; switch it off to pan the chart again. Esc or the x on the label dismisses the measurement.
 *
 * It only reads the chart: the measurement is stored as (bar time, price), so it follows zoom, pan and live
 * refreshes. It never touches market data, orders or trading logic.
 */
(() => {
'use strict';
const NS = 'http://www.w3.org/2000/svg';
const SNAP_PX = 10;   // snap to a candle's open/high/low/close when the pointer is this close
const MIN_PX = 5;     // a plain click is not a measurement
const COLORS = {gain: '#2ee6a6', loss: '#ff5d7d', flat: '#8b919e'};
const isMac = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent || '');
const money = n => '₹' + Math.abs(n).toLocaleString('en-IN', {minimumFractionDigits: 2, maximumFractionDigits: 2});
const signedMoney = n => (n > 0 ? '+' : n < 0 ? '-' : '') + money(n);
const signedPct = p => p == null ? '—' : (p > 0 ? '+' : p < 0 ? '-' : '') + Math.abs(p).toFixed(2) + '%';
const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), hi);
const svg = (tag, attrs = {}) => { const e = document.createElementNS(NS, tag); for (const k in attrs) e.setAttribute(k, attrs[k]); return e; };

function create(container) {
  let chart = null, series = null, bars = [], index = new Map(), key = null;
  let kept = null, drag = null, mode = false, raf = 0, signature = '';

  if (getComputedStyle(container).position === 'static') container.style.position = 'relative';
  const layer = document.createElement('div');
  layer.className = 'zm-layer';
  const canvas = svg('svg', {class: 'zm-svg', width: '100%', height: '100%'});
  const box = svg('rect', {class: 'zm-box', rx: 2});
  const line = svg('line', {class: 'zm-line'});
  const dotA = svg('circle', {class: 'zm-dot', r: 4}), dotB = svg('circle', {class: 'zm-dot', r: 4});
  canvas.append(box, line, dotA, dotB);
  const label = document.createElement('div');
  label.className = 'zm-label zm-ui';
  label.setAttribute('role', 'group');
  label.hidden = true;
  const text = document.createElement('div'), verdict = document.createElement('div'), close = document.createElement('button');
  text.className = 'zm-text'; verdict.className = 'zm-verdict';
  close.type = 'button'; close.className = 'zm-close'; close.textContent = '×';
  close.setAttribute('aria-label', 'Dismiss measurement'); close.title = 'Dismiss (Esc)';
  label.append(text, verdict, close);
  const toggle = document.createElement('button');
  toggle.type = 'button'; toggle.className = 'zm-toggle zm-ui'; toggle.textContent = 'MEASURE';
  toggle.setAttribute('aria-pressed', 'false');
  toggle.title = 'Measure: right-click and drag between two points (Ctrl+drag on a Mac trackpad). ' +
    'Turn this on to measure with one finger or the left button.';
  const hint = document.createElement('div');
  hint.className = 'zm-hint'; hint.hidden = true; hint.textContent = 'Drag from one point to another to measure · Esc to dismiss';
  layer.append(canvas, toggle, hint, label);
  container.appendChild(layer);

  const paneSize = () => {
    let w = container.clientWidth, h = container.clientHeight;
    try { w -= chart.priceScale('right').width(); } catch (e) { w -= 70; }
    try { h -= chart.timeScale().height(); } catch (e) { h -= 26; }
    return {w: Math.max(w, 1), h: Math.max(h, 1)};
  };

  // Pixel position inside the chart -> {time, price}, snapped to the nearest candle and, when close, to its O/H/L/C.
  function anchorAt(x, y) {
    if (!chart || !series || !bars.length) return null;
    const {w, h} = paneSize();
    x = clamp(x, 0, w); y = clamp(y, 0, h);
    const logical = chart.timeScale().coordinateToLogical(x);
    if (logical == null) return null;
    const bar = bars[clamp(Math.round(logical), 0, bars.length - 1)];
    let price = series.coordinateToPrice(y);
    if (price == null) return null;
    let best = SNAP_PX + 1;
    for (const p of [bar.open, bar.high, bar.low, bar.close]) {
      const py = series.priceToCoordinate(p);
      if (py != null && Math.abs(py - y) < best) { best = Math.abs(py - y); price = p; }
    }
    return {time: bar.time, price};
  }
  const pointOf = a => {
    if (!chart || !series) return null;
    const x = chart.timeScale().timeToCoordinate(a.time), y = series.priceToCoordinate(a.price);
    return x == null || y == null ? null : {x, y};
  };

  function render() {
    const m = drag ? drag.shape : kept;
    let ok = false;
    try {
      const p1 = m && pointOf(m.a), p2 = m && pointOf(m.b);
      if (p1 && p2) {
        const raw = m.b.price - m.a.price, change = Math.round(raw * 100) / 100;
        const kind = change > 0 ? 'gain' : change < 0 ? 'loss' : 'flat';
        const pct = m.a.price ? raw / m.a.price * 100 : null;
        const span = Math.abs((index.get(m.b.time) ?? 0) - (index.get(m.a.time) ?? 0));
        const msg = `${money(m.a.price)} → ${money(m.b.price)} | ${signedMoney(change)} | ${signedPct(pct)}`;
        const note = `${kind === 'gain' ? 'GAIN' : kind === 'loss' ? 'LOSS' : 'NO CHANGE'} · ${span} ${span === 1 ? 'bar' : 'bars'}`;
        const sig = [p1.x, p1.y, p2.x, p2.y, msg, note, drag ? 1 : 0, container.clientWidth, container.clientHeight].join('|');
        if (sig !== signature) {
          signature = sig;
          const color = COLORS[kind];
          layer.style.setProperty('--zm', color);
          line.setAttribute('x1', p1.x); line.setAttribute('y1', p1.y); line.setAttribute('x2', p2.x); line.setAttribute('y2', p2.y);
          box.setAttribute('x', Math.min(p1.x, p2.x)); box.setAttribute('y', Math.min(p1.y, p2.y));
          box.setAttribute('width', Math.abs(p2.x - p1.x)); box.setAttribute('height', Math.abs(p2.y - p1.y));
          dotA.setAttribute('cx', p1.x); dotA.setAttribute('cy', p1.y); dotB.setAttribute('cx', p2.x); dotB.setAttribute('cy', p2.y);
          text.textContent = msg; verdict.textContent = note;
          label.className = `zm-label zm-ui zm-${kind}`;
          label.hidden = false;
          label.setAttribute('aria-label', `Measurement: ${msg}. ${note}`);
          const {w} = paneSize(), lw = label.offsetWidth, lh = label.offsetHeight;
          let left = p2.x + 14, top = p2.y - lh - 12;
          if (left + lw > w - 4) left = p2.x - lw - 14;
          if (top < 4) top = p2.y + 14;
          label.style.left = clamp(left, 4, Math.max(4, w - lw - 4)) + 'px';
          label.style.top = clamp(top, 4, Math.max(4, container.clientHeight - lh - 30)) + 'px';
        }
        ok = true;
      }
    } catch (e) { ok = false; }   // the series is replaced on every refresh; try again on the next frame
    canvas.style.visibility = ok ? 'visible' : 'hidden';
    if (!ok) { label.hidden = true; signature = ''; }
    if (!m) label.hidden = true;
  }
  function loop() { raf = 0; render(); if (kept || drag) raf = requestAnimationFrame(loop); }
  const wake = () => { if (!raf) raf = requestAnimationFrame(loop); };

  function clear() { kept = null; drag = null; signature = ''; label.hidden = true; canvas.style.visibility = 'hidden'; }
  function setMode(on) {
    mode = !!on;
    toggle.classList.toggle('on', mode);
    toggle.setAttribute('aria-pressed', String(mode));
    hint.hidden = !mode;
    container.classList.toggle('zm-measuring', mode);
  }

  const local = (cx, cy) => { const r = container.getBoundingClientRect(); return {x: cx - r.left, y: cy - r.top}; };
  const inPane = pt => { const {w, h} = paneSize(); return pt.x >= 0 && pt.y >= 0 && pt.x <= w && pt.y <= h; };
  function begin(pt, kind, id) {
    const a = anchorAt(pt.x, pt.y);
    if (!a) return false;
    drag = {a, kind, id, from: pt, moved: false, shape: {a, b: a}};
    wake();
    return true;
  }
  function move(pt) {
    if (!drag) return;
    if (Math.hypot(pt.x - drag.from.x, pt.y - drag.from.y) >= MIN_PX) drag.moved = true;
    const b = anchorAt(pt.x, pt.y);
    if (b) drag.shape = {a: drag.a, b};
    render();
  }
  function end(commit) {
    if (!drag) return;
    const d = drag; drag = null;
    if (commit && d.moved && (d.shape.b.time !== d.a.time || d.shape.b.price !== d.a.price)) kept = d.shape;
    signature = ''; render(); wake();
  }

  // The chart's own handlers must not also pan or zoom while a measurement gesture is in progress.
  const swallow = e => { e.preventDefault(); e.stopPropagation(); };
  const wants = e => !e.target.closest('.zm-ui') &&
    (e.button === 2 || (e.button === 0 && ((isMac && e.ctrlKey) || mode)));
  container.addEventListener('contextmenu', e => { e.preventDefault(); }, true);
  container.addEventListener('pointerdown', e => {
    if (e.pointerType === 'touch' ? mode && !e.target.closest('.zm-ui') : wants(e)) {
      if (inPane(local(e.clientX, e.clientY))) e.stopPropagation();
    }
  }, true);
  container.addEventListener('mousedown', e => {
    if (!wants(e) || drag) return;
    const pt = local(e.clientX, e.clientY);
    if (!inPane(pt)) return;
    swallow(e);
    begin(pt, 'mouse');
  }, true);
  window.addEventListener('mousemove', e => {
    if (!drag || drag.kind !== 'mouse') return;
    swallow(e); move(local(e.clientX, e.clientY));
  }, true);
  window.addEventListener('mouseup', e => { if (drag && drag.kind === 'mouse') { swallow(e); end(true); } }, true);

  container.addEventListener('touchstart', e => {
    if (e.target.closest('.zm-ui')) return;
    if (drag) { end(false); return; }                        // a second finger: let the chart pinch instead
    if (!mode || e.touches.length !== 1) return;
    const t = e.touches[0], pt = local(t.clientX, t.clientY);
    if (!inPane(pt)) return;
    swallow(e);
    begin(pt, 'touch', t.identifier);
  }, {capture: true, passive: false});
  window.addEventListener('touchmove', e => {
    if (!drag || drag.kind !== 'touch') return;
    const t = [...e.touches].find(x => x.identifier === drag.id);
    if (!t) return;
    if (e.cancelable) e.preventDefault();
    move(local(t.clientX, t.clientY));
  }, {capture: true, passive: false});
  const touchEnd = commit => e => { if (drag && drag.kind === 'touch') { if (e.cancelable) e.preventDefault(); end(commit && e.touches.length === 0); } };
  window.addEventListener('touchend', touchEnd(true), {capture: true, passive: false});
  window.addEventListener('touchcancel', touchEnd(false), {capture: true, passive: false});

  toggle.addEventListener('click', () => setMode(!mode));
  close.addEventListener('click', () => clear());
  window.addEventListener('keydown', e => {
    if (e.key !== 'Escape' || (!kept && !drag)) return;
    if (drag) end(false); else clear();
  });
  window.addEventListener('blur', () => end(false));

  return {
    // Called after every redraw of the candlestick series; `candles` is the array given to series.setData().
    bind(newChart, newSeries, candles, newKey) {
      chart = newChart; series = newSeries; bars = candles;
      index = new Map(candles.map((c, i) => [c.time, i]));
      if (key !== null && key !== newKey) clear();           // a different stock or interval: the old points mean nothing
      key = newKey;
      signature = ''; wake();
    },
    clear,
  };
}

window.ZMeasure = {create};
})();
