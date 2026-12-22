import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  formatDuration,
  measureMove,
  nearestCandleIndex,
  signedPercent,
} from '../marketscope/static/chart-measure.js';

test('upward measurement matches the documented 1,000 to 1,150 example', () => {
  const m = measureMove({ price: 1000, time: 1_700_000_000 }, { price: 1150, time: 1_700_003_900 }, 13);
  assert.equal(m.absoluteChange, 150);
  assert.equal(m.percentChange, 15);
  assert.equal(m.direction, 'up');
  assert.equal(m.candlesBetween, 12);
  assert.equal(m.durationSeconds, 3900);
});

test('downward measurement matches the documented 1,000 to 900 example', () => {
  const m = measureMove({ price: 1000, time: 100 }, { price: 900, time: 400 }, -3);
  assert.equal(m.absoluteChange, -100);
  assert.equal(m.percentChange, -10);
  assert.equal(m.direction, 'down');
  assert.equal(m.candlesBetween, 2);
  assert.equal(m.durationSeconds, 300);
});

test('adjacent and identical candles report zero candles between and a flat move', () => {
  const adjacent = measureMove({ price: 500, time: 0 }, { price: 510, time: 300 }, 1);
  assert.equal(adjacent.candlesBetween, 0);
  const same = measureMove({ price: 500, time: 0 }, { price: 500, time: 0 }, 0);
  assert.equal(same.direction, 'flat');
  assert.equal(same.percentChange, 0);
});

test('invalid prices yield no measurement rather than NaN or Infinity', () => {
  assert.equal(measureMove({ price: 0, time: 0 }, { price: 10, time: 1 }, 1), null);
  assert.equal(measureMove({ price: NaN, time: 0 }, { price: 10, time: 1 }, 1), null);
  assert.equal(measureMove({ price: 10, time: 0 }, { price: undefined, time: 1 }, 1), null);
});

test('anchors survive a candle reload by mapping each timestamp to the nearest candle', () => {
  const candles = [{ t: 1000 }, { t: 1300 }, { t: 1600 }, { t: 1900 }];
  assert.equal(nearestCandleIndex(candles, 1310), 1);
  assert.equal(nearestCandleIndex(candles, 1900), 3);
  assert.equal(nearestCandleIndex(candles, 99999), 3);
  assert.equal(nearestCandleIndex([], 1000), -1);
});

test('formatting helpers use signs and readable durations', () => {
  assert.equal(signedPercent(15), '+15.00%');
  assert.equal(signedPercent(-10), '−10.00%');
  assert.equal(signedPercent(0), '0.00%');
  assert.equal(signedPercent(NaN), '—');
  assert.equal(formatDuration(45), '45s');
  assert.equal(formatDuration(3900), '1h 5m');
  assert.equal(formatDuration(2 * 86400 + 3600), '2d 1h 0m');
});
