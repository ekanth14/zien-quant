/* ZILLERS India · small SVG plots shared by the Sectors, Swing and Desk structure / research panels (no library).
   Charts are drawn at the element's own pixel width so text stays crisp; call again on resize. */
'use strict';
const ZP = (() => {
  const NS = 'http://www.w3.org/2000/svg';
  const C = {green: '#2ee6a6', red: '#ff5d7d', amber: '#ffc56b', muted: '#8b919e', blue: '#6aa8ff', violet: '#b18cff',
             grid: 'rgba(220,225,235,.08)', axis: 'rgba(220,225,235,.25)', txt: '#c9ced8'};
  function el(tag, attrs, parent) {
    const e = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) if (v !== undefined && v !== null) e.setAttribute(k, v);
    if (parent) parent.append(e);
    return e;
  }
  const finite = v => v != null && Number.isFinite(Number(v));
  function frame(svg, h) {
    svg.replaceChildren();
    const w = Math.max(280, Math.round(svg.getBoundingClientRect().width || svg.parentElement.clientWidth || 640));
    svg.setAttribute('viewBox', `0 0 ${w} ${h}`);
    svg.setAttribute('width', w); svg.setAttribute('height', h);
    return w;
  }
  function yAxis(svg, lo, hi, Y, x0, x1, fmt, n = 4) {
    for (let i = 0; i <= n; i++) {
      const v = lo + (hi - lo) * i / n;
      el('line', {x1: x0, x2: x1, y1: Y(v), y2: Y(v), stroke: C.grid}, svg);
      const t = el('text', {x: x1 + 4, y: Y(v) + 3, fill: C.muted, 'font-size': 10, 'font-family': 'var(--mono)'}, svg);
      t.textContent = fmt(v);
    }
  }
  function xLabels(svg, labels, X, y) {
    if (!labels || !labels.length) return;
    const idx = [0, Math.floor((labels.length - 1) / 2), labels.length - 1];
    idx.forEach((i, k) => {
      const t = el('text', {x: X(i), y, fill: C.muted, 'font-size': 10, 'font-family': 'var(--mono)',
                            'text-anchor': k === 0 ? 'start' : k === 2 ? 'end' : 'middle'}, svg);
      t.textContent = labels[i] || '';
    });
  }
  /** Lines on a shared index axis. series: [{values: [..], color, width, dash, label}]. */
  function lines(svg, series, {h = 200, fmt = v => v.toFixed(1), labels = null, base = null} = {}) {
    const w = frame(svg, h), pad = [8, 52, 18, 6];
    const all = series.flatMap(s => s.values.filter(finite).map(Number));
    if (all.length < 2) { el('text', {x: 8, y: h / 2, fill: C.muted, 'font-size': 11}, svg).textContent = 'Not enough data'; return; }
    let lo = Math.min(...all), hi = Math.max(...all);
    if (base != null) { lo = Math.min(lo, base); hi = Math.max(hi, base); }
    if (hi === lo) { hi += 1; lo -= 1; }
    const span = hi - lo; lo -= span * .05; hi += span * .05;
    const n = Math.max(...series.map(s => s.values.length));
    const X = i => pad[3] + i / Math.max(1, n - 1) * (w - pad[1] - pad[3]);
    const Y = v => pad[0] + (hi - v) / (hi - lo) * (h - pad[0] - pad[2]);
    yAxis(svg, lo, hi, Y, pad[3], w - pad[1], fmt);
    if (base != null) el('line', {x1: pad[3], x2: w - pad[1], y1: Y(base), y2: Y(base), stroke: C.axis, 'stroke-dasharray': '3 3'}, svg);
    for (const s of series) {
      let d = '', pen = false;
      s.values.forEach((v, i) => {
        if (!finite(v)) { pen = false; return; }
        d += `${pen ? 'L' : 'M'}${X(i).toFixed(1)},${Y(v).toFixed(1)}`; pen = true;
      });
      el('path', {d, fill: 'none', stroke: s.color, 'stroke-width': s.width || 1.5, 'stroke-dasharray': s.dash || ''}, svg);
    }
    xLabels(svg, labels, X, h - 4);
    return {X, Y, w, h};
  }
  /** Candles of bars [{t,o,h,l,c}]; `extra` prices widen the y range. Returns scales for overlays. */
  function candles(svg, bars, {h = 320, extra = [], fmt = v => v.toFixed(v >= 1000 ? 0 : 2), labels = null} = {}) {
    const w = frame(svg, h), pad = [8, 62, 18, 6];
    if (!bars.length) { el('text', {x: 8, y: h / 2, fill: C.muted, 'font-size': 11}, svg).textContent = 'No bars'; return null; }
    const ys = bars.flatMap(b => [b.h, b.l]).concat(extra.filter(finite).map(Number));
    let lo = Math.min(...ys), hi = Math.max(...ys);
    if (hi === lo) { hi += 1; lo -= 1; }
    const span = hi - lo; lo -= span * .04; hi += span * .04;
    const n = bars.length, plot = w - pad[1] - pad[3], step = plot / n;
    const X = i => pad[3] + (i + .5) * step;
    const Y = v => pad[0] + (hi - v) / (hi - lo) * (h - pad[0] - pad[2]);
    yAxis(svg, lo, hi, Y, pad[3], w - pad[1], fmt);
    const bw = Math.max(1, step * .68);
    const g = el('g', {}, svg);
    bars.forEach((b, i) => {
      const up = b.c >= b.o, col = up ? C.green : C.red, x = X(i);
      el('line', {x1: x, x2: x, y1: Y(b.h), y2: Y(b.l), stroke: col, 'stroke-width': 1}, g);
      el('rect', {x: x - bw / 2, y: Y(Math.max(b.o, b.c)), width: bw, height: Math.max(1, Math.abs(Y(b.o) - Y(b.c))),
                  fill: up ? col : col, 'fill-opacity': up ? .85 : .9}, g);
    });
    xLabels(svg, labels || bars.map(b => new Date(b.t * 1000).toLocaleDateString('en-IN', {timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short', year: '2-digit'})), X, h - 4);
    return {X, Y, w, h, step, pad, lo, hi, n, right: w - pad[1]};
  }
  /** Horizontal tagged level line across the plot. */
  function level(svg, s, price, color, tag, dash = '4 3') {
    if (!finite(price) || price < s.lo || price > s.hi) return;
    el('line', {x1: s.pad[3], x2: s.right, y1: s.Y(price), y2: s.Y(price), stroke: color, 'stroke-dasharray': dash, 'stroke-width': 1, opacity: .8}, svg);
    const t = el('text', {x: s.right - 4, y: s.Y(price) - 3, fill: color, 'font-size': 9.5, 'text-anchor': 'end', 'font-family': 'var(--mono)'}, svg);
    t.textContent = tag;
  }
  function spark(values, {w = 70, h = 18, color = C.muted, invert = false} = {}) {
    const v = values.filter(finite);
    if (v.length < 2) return '';
    const lo = Math.min(...v), hi = Math.max(...v) === lo ? lo + 1 : Math.max(...v);
    const pts = values.map((x, i) => finite(x) ? `${(i / (values.length - 1) * w).toFixed(1)},${(invert ? (x - lo) / (hi - lo) * h : h - (x - lo) / (hi - lo) * h).toFixed(1)}` : null).filter(Boolean);
    return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-hidden="true"><polyline points="${pts.join(' ')}" fill="none" stroke="${color}" stroke-width="1.3"/></svg>`;
  }
  function onResize(fn) {
    let t = null;
    addEventListener('resize', () => { clearTimeout(t); t = setTimeout(fn, 150); });
  }
  return {el, C, lines, candles, level, spark, onResize, finite};
})();
