// Pure measurement maths for the candle chart's right-drag measurement tool.
// No DOM access: historical-chart.js renders the overlay; tests exercise these functions directly.

export const MEASURE_PRECISION = 2;

// start/end: { price: number, time: unix seconds } for the anchored candles' closes.
// candleSteps: number of candle positions between the two anchors (index difference).
export function measureMove(start, end, candleSteps) {
  const startPrice = Number(start?.price);
  const endPrice = Number(end?.price);
  if (!Number.isFinite(startPrice) || !Number.isFinite(endPrice) || startPrice <= 0) {
    return null;
  }
  const absoluteChange = endPrice - startPrice;
  const percentChange = (absoluteChange / startPrice) * 100;
  const durationSeconds = Math.abs(Number(end.time) - Number(start.time));
  const steps = Math.abs(Math.trunc(Number(candleSteps) || 0));
  return {
    startPrice,
    endPrice,
    absoluteChange,
    percentChange,
    direction: absoluteChange > 0 ? 'up' : absoluteChange < 0 ? 'down' : 'flat',
    candlesBetween: Math.max(0, steps - 1),
    durationSeconds,
  };
}

// Nearest candle index for a timestamp, used to keep a measurement anchored to the same
// instants when the timeframe or range changes and the candle array is rebuilt.
export function nearestCandleIndex(candles, time) {
  if (!Array.isArray(candles) || !candles.length || !Number.isFinite(Number(time))) return -1;
  let best = 0;
  let bestDistance = Infinity;
  candles.forEach((candle, index) => {
    const distance = Math.abs(candle.t - time);
    if (distance < bestDistance) {
      best = index;
      bestDistance = distance;
    }
  });
  return best;
}

export function formatDuration(seconds) {
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (days) return `${days}d ${hours}h ${minutes}m`;
  if (hours) return `${hours}h ${minutes}m`;
  if (minutes) return `${minutes}m ${secs}s`;
  return `${secs}s`;
}

export function signedPercent(value) {
  if (!Number.isFinite(value)) return '—';
  const sign = value > 0 ? '+' : value < 0 ? '−' : '';
  return `${sign}${Math.abs(value).toFixed(MEASURE_PRECISION)}%`;
}
