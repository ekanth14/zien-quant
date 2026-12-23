/* Measuring on a candle chart: drag with the right mouse button, or press MEASURE and drag with the left one or a finger.
   It shows the change in price, in per cent, and the bars and time between. It only reads the chart. */
'use strict';
Z.measure = (el, button, get) => {        // get() gives {chart, series, times: [seconds of every bar]}
  const layer = document.createElement('div');
  layer.className = 'measure'; layer.innerHTML = '<i></i><b></b>';
  el.style.position = 'relative'; el.append(layer);
  const [box, label] = layer.children;
  let from = null, to = null, on = false, dragging = false;
  const spot = e => {
    const r = el.getBoundingClientRect(), g = get(), at = g.chart.timeScale().coordinateToLogical(e.clientX - r.left), price = g.series.coordinateToPrice(e.clientY - r.top);
    return at == null || price == null ? null : {bar: Math.max(0, Math.min(g.times.length - 1, Math.round(at))), price};
  };
  const clear = () => { from = to = null; layer.hidden = true; };
  function draw() {
    if (!from || !to) return;
    const g = get(), x = p => g.chart.timeScale().logicalToCoordinate(p.bar), y = p => g.series.priceToCoordinate(p.price);
    const [x1, x2, y1, y2] = [x(from), x(to), y(from), y(to)];
    if ([x1, x2, y1, y2].some(v => v == null) || Math.max(from.bar, to.bar) >= g.times.length) { layer.hidden = true; return; }
    const change = to.price - from.price, minutes = Math.abs(g.times[to.bar] - g.times[from.bar]) / 60, bars = Math.abs(to.bar - from.bar);
    layer.hidden = false; layer.className = 'measure ' + Z.cls(change);
    Object.assign(box.style, {left: Math.min(x1, x2) + 'px', top: Math.min(y1, y2) + 'px', width: Math.abs(x2 - x1) + 'px', height: Math.abs(y2 - y1) + 'px'});
    label.textContent = `${change > 0 ? '+' : ''}${Z.num(change, 2)} · ${Z.pct(change / from.price)} · ${bars} bar${bars === 1 ? '' : 's'} · ` +
      (minutes < 60 ? `${minutes} min` : minutes < 1440 ? `${Z.num(minutes / 60, 1)} h` : Math.round(minutes / 1440) === 1 ? '1 day' : `${Z.num(minutes / 1440, 0)} days`);
    label.style.left = Math.min(Math.max(0, Math.min(x1, x2)), Math.max(0, el.clientWidth - label.offsetWidth - 74)) + 'px';
    label.style.top = Math.max(0, Math.min(y1, y2) - 22) + 'px';
  }
  el.addEventListener('pointerdown', e => {
    if (!(e.button === 2 || (on && e.button === 0))) { return; }
    from = spot(e); to = null; dragging = !!from; layer.hidden = true;
    if (dragging) { e.preventDefault(); e.stopPropagation(); el.setPointerCapture(e.pointerId); }
  }, true);
  el.addEventListener('pointermove', e => { if (dragging) { e.stopPropagation(); to = spot(e) || to; draw(); } }, true);
  el.addEventListener('pointerup', () => { dragging = false; });
  el.addEventListener('contextmenu', e => { if (from) e.preventDefault(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') clear(); });
  button.addEventListener('click', () => {
    on = !on; button.classList.toggle('on', on); button.setAttribute('aria-pressed', on); el.style.touchAction = on ? 'none' : '';
    get().chart.applyOptions({handleScroll: !on, handleScale: !on});
    if (!on) clear();
  });
  layer.hidden = true;
  return {draw, clear};
};
