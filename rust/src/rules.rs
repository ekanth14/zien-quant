//! `rules.py` and `extra_rules.py`: the classic strategies of the Strategy Lab, long or flat at each bar's close.
use crate::indicators::{Bars, atr, atr_wilder, ema, highest, hold, lowest, macd, rsi, sma, stdev, true_range};
use crate::rules_india::Position;
use crate::series::{ewm_wilder, mean, rolling_max, rolling_mean, rolling_min, rolling_sum, shift};
use crate::stats::py_sum;

fn each(n: usize, long: impl Fn(usize) -> bool) -> Vec<bool> {
    (0..n).map(long).collect()
}

/// Highest value of the `n` bars before `i`; NaN when there are fewer.
fn prior_high(v: &[f64], n: usize, i: usize) -> f64 {
    if i >= n { highest(&v[i - n..i]) } else { f64::NAN }
}

fn prior_low(v: &[f64], n: usize, i: usize) -> f64 {
    if i >= n { lowest(&v[i - n..i]) } else { f64::NAN }
}

fn supertrend(b: &Bars) -> Vec<bool> {
    let (a, c) = (atr_wilder(b, 10), &b.c);
    let mut out = vec![false; b.len()];
    let mut bands: Option<(f64, f64, bool)> = None;
    for i in (0..b.len()).filter(|i| !a[*i].is_nan()) {
        let mid = (b.h[i] + b.l[i]) / 2.0;
        let (up, down) = (mid + 3.0 * a[i], mid - 3.0 * a[i]);
        let (upper, lower, long) = match bands {
            None => (up, down, c[i] > mid),
            Some((upper, lower, long)) => {
                let upper = if up < upper || c[i - 1] > upper { up } else { upper };
                let lower = if down > lower || c[i - 1] < lower { down } else { lower };
                (upper, lower, if long { c[i] >= lower } else { c[i] > upper })
            }
        };
        bands = Some((upper, lower, long));
        out[i] = long;
    }
    out
}

fn ichimoku(b: &Bars) -> Vec<bool> {
    let n = b.len();
    let middle = |p: usize| -> Vec<f64> {
        let at = |i: usize| (highest(&b.h[i + 1 - p..=i]) + lowest(&b.l[i + 1 - p..=i])) / 2.0;
        (0..n).map(|i| if i + 1 >= p { at(i) } else { f64::NAN }).collect()
    };
    let (tenkan, kijun, slow) = (middle(9), middle(26), middle(52));
    each(n, |i| {
        if i < 26 {
            return false;
        }
        let (fast, slow) = ((tenkan[i - 26] + kijun[i - 26]) / 2.0, slow[i - 26]);
        !fast.is_nan() && !slow.is_nan() && b.c[i] > fast.max(slow) && tenkan[i] > kijun[i]
    })
}

fn heikin_ashi(b: &Bars) -> Vec<bool> {
    let n = b.len();
    let close: Vec<f64> = (0..n).map(|i| (b.o[i] + b.h[i] + b.l[i] + b.c[i]) / 4.0).collect();
    let mut open = Vec::with_capacity(n);
    for i in 0..n {
        open.push(if i == 0 { (b.o[0] + b.c[0]) / 2.0 } else { (open[i - 1] + close[i - 1]) / 2.0 });
    }
    let green = |i: usize| close[i] > open[i];
    hold(n, 0, |i| i >= 1 && green(i) && green(i - 1), |i, _| !green(i))
}

fn parabolic_sar(b: &Bars) -> Vec<bool> {
    const STEP: f64 = 0.02;
    let (n, h, l) = (b.len(), &b.h, &b.l);
    let mut out = vec![false; n];
    if n < 3 {
        return out;
    }
    let mut up = b.c[1] >= b.c[0];
    let (mut sar, mut extreme) = if up { (l[0], h[1]) } else { (h[0], l[1]) };
    let mut speed = STEP;
    for i in 2..n {
        sar += speed * (extreme - sar);
        if up {
            sar = sar.min(l[i - 1]).min(l[i - 2]);
            if l[i] < sar {
                (up, sar, extreme, speed) = (false, extreme, l[i], STEP);
            } else if h[i] > extreme {
                (extreme, speed) = (h[i], (speed + STEP).min(0.2));
            }
        } else {
            sar = sar.max(h[i - 1]).max(h[i - 2]);
            if h[i] > sar {
                (up, sar, extreme, speed) = (true, extreme, h[i], STEP);
            } else if l[i] < extreme {
                (extreme, speed) = (l[i], (speed + STEP).min(0.2));
            }
        }
        out[i] = up;
    }
    out
}

/// Wilder's ADX(14) above 25 with +DI over -DI.
fn adx_trend(b: &Bars) -> Vec<bool> {
    const N: usize = 14;
    let (n, size) = (b.len(), N as f64);
    let mut out = vec![false; n];
    if n < 2 * N + 2 {
        return out;
    }
    let tr = true_range(b);
    let (mut plus, mut minus) = (vec![0.0; n], vec![0.0; n]);
    for i in 1..n {
        let (up, down) = (b.h[i] - b.h[i - 1], b.l[i - 1] - b.l[i]);
        plus[i] = if up > down && up > 0.0 { up } else { 0.0 };
        minus[i] = if down > up && down > 0.0 { down } else { 0.0 };
    }
    let seed = |v: &[f64]| py_sum(v[1..=N].iter().copied());
    let (mut a, mut p, mut m) = (seed(&tr), seed(&plus), seed(&minus));
    let (mut first, mut adx) = (Vec::with_capacity(N), f64::NAN);
    for i in N + 1..n {
        a = a - a / size + tr[i];
        p = p - p / size + plus[i];
        m = m - m / size + minus[i];
        let (pdi, mdi) = if a == 0.0 { (0.0, 0.0) } else { (100.0 * p / a, 100.0 * m / a) };
        let dx = if pdi + mdi == 0.0 { 0.0 } else { 100.0 * (pdi - mdi).abs() / (pdi + mdi) };
        if first.len() < N {
            first.push(dx);
            if first.len() == N {
                adx = py_sum(first.iter().copied()) / size;
            }
        } else {
            adx = (adx * (size - 1.0) + dx) / size;
        }
        out[i] = adx > 25.0 && pdi > mdi;
    }
    out
}

fn squeeze(b: &Bars) -> Vec<bool> {
    let c = &b.c;
    let (m, sd, e, a) = (sma(c, 20), stdev(c, 20), ema(c, 20), atr(b, 20));
    let tight = |i: usize| m[i] + 2.0 * sd[i] < e[i] + 1.5 * a[i] && m[i] - 2.0 * sd[i] > e[i] - 1.5 * a[i];
    hold(b.len(), 0, |i| i >= 5 && (i - 5..i).any(tight) && !tight(i) && c[i] > m[i] + 2.0 * sd[i], |i, _| c[i] < m[i])
}

fn stochastic(b: &Bars) -> Vec<bool> {
    let c = &b.c;
    let k: Vec<f64> = (0..b.len())
        .map(|i| {
            if i < 13 {
                return f64::NAN;
            }
            let (high, low) = (highest(&b.h[i - 13..=i]), lowest(&b.l[i - 13..=i]));
            if high > low { 100.0 * (c[i] - low) / (high - low) } else { 50.0 }
        })
        .collect();
    let d = |i: usize| if i < 15 { f64::NAN } else { (k[i] + k[i - 1] + k[i - 2]) / 3.0 };
    let s200 = sma(c, 200);
    hold(b.len(), 0, |i| i >= 16 && k[i - 1] <= d(i - 1) && k[i] > d(i) && k[i] < 20.0 && c[i] > s200[i], |i, _| k[i] > 80.0)
}

pub fn classic(b: &Bars) -> Vec<Position> {
    let n = b.len();
    let (o, h, l, c) = (&b.o, &b.h, &b.l, &b.c);
    let (s5, s10, s20, s50, s100, s200) = (sma(c, 5), sma(c, 10), sma(c, 20), sma(c, 50), sma(c, 100), sma(c, 200));
    let (e10, e12, e20, e26, e50, e100) = (ema(c, 10), ema(c, 12), ema(c, 20), ema(c, 26), ema(c, 50), ema(c, 100));
    let (sd, a20, a22, r2) = (stdev(c, 20), atr(b, 20), atr_wilder(b, 22), rsi(c, 2));
    let (line, signal, _) = macd(c);
    let range: Vec<f64> = h.iter().zip(l).map(|(x, y)| x - y).collect();
    let z = |i: usize| if sd[i] == 0.0 { f64::NAN } else { (c[i] - s20[i]) / sd[i] };
    let strength = |i: usize| if h[i] > l[i] { (c[i] - l[i]) / (h[i] - l[i]) } else { 0.5 };
    vec![
        ("ema_cross", "EMA cross", each(n, |i| e12[i] > e26[i])),
        ("macd_trend", "MACD + trend", each(n, |i| line[i] > signal[i] && c[i] > e100[i])),
        ("supertrend", "Supertrend", supertrend(b)),
        ("ichimoku", "Ichimoku", ichimoku(b)),
        ("heikin_ashi", "Heikin-Ashi", heikin_ashi(b)),
        ("psar", "Parabolic SAR", parabolic_sar(b)),
        ("golden_cross", "Golden cross", each(n, |i| s50[i] > s200[i])),
        ("donchian", "Donchian / Turtle", hold(n, 0, |i| c[i] > prior_high(h, 20, i), |i, _| c[i] < prior_low(l, 10, i))),
        ("keltner", "Keltner", hold(n, 0, |i| c[i] > e20[i] + 2.0 * a20[i], |i, _| c[i] < e20[i])),
        (
            "williams",
            "Williams volatility breakout",
            hold(n, 0, |i| i >= 1 && c[i] > o[i] + 0.5 * (h[i - 1] - l[i - 1]), |i, held| held >= 3 || c[i] < s10[i]),
        ),
        ("bollinger", "Bollinger reversion", hold(n, 0, |i| c[i] < s20[i] - 2.0 * sd[i], |i, _| c[i] >= s20[i])),
        ("rsi2", "RSI-2 (Connors)", hold(n, 0, |i| r2[i] < 10.0 && c[i] > s100[i], |i, _| r2[i] > 70.0 || c[i] > s5[i])),
        ("tsmom", "Time-series momentum", each(n, |i| i >= 30 && c[i] / c[i - 30] - 1.0 > 0.0 && c[i] > s50[i])),
        ("high52", "52-week-high momentum", each(n, |i| c[i] >= 0.9 * prior_high(h, 252, i) && c[i] > s50[i])),
        (
            "dual_momentum",
            "Absolute 12-1 momentum",
            each(n, |i| i >= 252 && c[i - 21] / c[i - 252] - 1.0 > 0.0 && c[i] > s200[i]),
        ),
        ("adx_trend", "ADX trend", adx_trend(b)),
        ("triple_ema", "Triple EMA stack", each(n, |i| e10[i] > e20[i] && e20[i] > e50[i])),
        (
            "chandelier",
            "Chandelier trend",
            hold(n, 0, |i| c[i] > prior_high(h, 22, i), |i, _| c[i] < highest(&h[i - 21..=i]) - 3.0 * a22[i]),
        ),
        ("turtle55", "Turtle 55/20", hold(n, 0, |i| c[i] > prior_high(h, 55, i), |i, _| c[i] < prior_low(l, 20, i))),
        (
            "nr7",
            "NR7 breakout",
            hold(n, 0, |i| i >= 8 && range[i - 1] == lowest(&range[i - 7..i]) && c[i] > h[i - 1], |_, held| held >= 5),
        ),
        (
            "inside_bar",
            "Inside-bar breakout",
            hold(
                n,
                0,
                |i| i >= 2 && h[i - 1] < h[i - 2] && l[i - 1] > l[i - 2] && c[i] > h[i - 1],
                |i, held| held >= 5 || c[i] < s20[i],
            ),
        ),
        ("squeeze", "Bollinger-Keltner squeeze", squeeze(b)),
        ("zscore", "Z-score reversion", hold(n, 0, |i| z(i) < -2.0 && c[i] > s200[i], |i, _| z(i) > 0.0)),
        ("stochastic", "Stochastic oversold cross", stochastic(b)),
        (
            "ibs",
            "Internal bar strength",
            hold(n, 0, |i| strength(i) < 0.2 && c[i] > s200[i], |i, held| strength(i) > 0.8 || held >= 5),
        ),
    ]
}

/// The exponential average of `extra_rules.py`, which starts from the first value.
fn ema_from_start(v: &[f64], n: usize) -> Vec<f64> {
    let k = 2.0 / (n as f64 + 1.0);
    let mut prev = f64::NAN;
    v.iter()
        .map(|x| {
            prev = if prev.is_nan() { *x } else { k * x + (1.0 - k) * prev };
            prev
        })
        .collect()
}

fn scaled_momentum(b: &Bars) -> Vec<bool> {
    let c = &b.c;
    let steps: Vec<f64> = (0..b.len()).map(|i| if i == 0 { 0.0 } else { (c[i] / c[i - 1]).ln() }).collect();
    let sd = stdev(&steps, 30);
    let z = |i: usize| if sd[i] > 0.0 { (c[i] / c[i - 30]).ln() / (sd[i] * 30f64.sqrt()) } else { 0.0 };
    hold(b.len(), 31, |i| z(i) > 1.0, |i, _| z(i) < 0.0)
}

fn keltner_squeeze(b: &Bars) -> Vec<bool> {
    let c = &b.c;
    let (m, sd, e, a) = (sma(c, 20), stdev(c, 20), ema_from_start(c, 20), atr_wilder(b, 20));
    let tight = |i: usize| m[i] + 2.0 * sd[i] < e[i] + 1.5 * a[i] && m[i] - 2.0 * sd[i] > e[i] - 1.5 * a[i];
    hold(b.len(), 21, |i| tight(i - 1) && !tight(i) && c[i] > m[i] && c[i] > c[i - 1], |i, _| c[i] < e[i])
}

fn vwap_reversion(b: &Bars) -> Vec<bool> {
    const N: usize = 20;
    let c = &b.c;
    let value: Vec<f64> = (0..b.len()).map(|i| (b.h[i] + b.l[i] + c[i]) / 3.0 * b.v[i]).collect();
    let vwap: Vec<f64> = (0..b.len())
        .map(|i| {
            if i + 1 < N {
                return f64::NAN;
            }
            let window = i + 1 - N..=i;
            let volume = py_sum(b.v[window.clone()].iter().copied());
            if volume > 0.0 { py_sum(value[window].iter().copied()) / volume } else { c[i] }
        })
        .collect();
    let gap: Vec<f64> = c.iter().zip(&vwap).map(|(x, w)| if w.is_nan() { 0.0 } else { x - w }).collect();
    let sd = stdev(&gap, N);
    hold(b.len(), 2 * N, |i| sd[i] > 0.0 && gap[i] < -2.0 * sd[i], |i, _| c[i] >= vwap[i])
}

/// Aroon(14) up above 70 and above Aroon down.
fn aroon(b: &Bars) -> Vec<bool> {
    const N: usize = 14;
    let since = |v: &[f64], i: usize, beats: fn(f64, f64) -> bool| {
        (1..=N).fold(0, |best, back| if beats(v[i - back], v[i - best]) { back } else { best }) as f64
    };
    let level = |bars: f64| 100.0 * (1.0 - bars / N as f64);
    each(b.len(), |i| {
        if i < N {
            return false;
        }
        let (up, down) = (level(since(&b.h, i, |a, b| a > b)), level(since(&b.l, i, |a, b| a < b)));
        up > 70.0 && up > down
    })
}

/// Wilder's average, started from the plain average of the first `n` values after the missing ones.
fn wilder_from_average(v: &[f64], n: usize) -> Vec<f64> {
    let first = v.iter().position(|x| !x.is_nan()).unwrap_or(v.len());
    let Some(seed) = v.get(first..first + n) else { return vec![f64::NAN; v.len()] };
    let mut started = v.to_vec();
    started[..first + n - 1].fill(f64::NAN);
    started[first + n - 1] = mean(seed);
    ewm_wilder(&started, n as f64)
}

fn stochastic_rsi(b: &Bars) -> Vec<bool> {
    const N: usize = 14;
    let before = shift(&b.c, 1);
    let step: Vec<f64> = b.c.iter().zip(&before).map(|(x, y)| x - y).collect();
    let keep = |wanted: fn(f64) -> bool| -> Vec<f64> { step.iter().map(|d| if wanted(*d) { 0.0 } else { *d }).collect() };
    let (up, down) = (wilder_from_average(&keep(|d| d < 0.0), N), wilder_from_average(&keep(|d| d > 0.0), N));
    let rsi: Vec<f64> = up
        .iter()
        .zip(&down)
        .map(|(u, d)| {
            let total = u + d.abs();
            if total == 0.0 { 0.0 } else { 100.0 * u / total }
        })
        .collect();
    let (low, high) = (rolling_min(&rsi, N), rolling_max(&rsi, N));
    let raw: Vec<f64> = (0..rsi.len())
        .map(|i| {
            let range = high[i] - low[i];
            if range.abs() <= 1e-12 { 0.0 } else { 100.0 * (rsi[i] - low[i]) / range }
        })
        .collect();
    let k = rolling_mean(&raw, 3);
    let d = rolling_mean(&k, 3);
    hold(b.len(), 1, |i| k[i - 1] <= d[i - 1] && k[i] > d[i] && k[i] < 20.0, |i, _| k[i] > 80.0)
}

fn typical_price(b: &Bars) -> Vec<f64> {
    (0..b.len()).map(|i| (b.h[i] + b.l[i] + b.c[i]) / 3.0).collect()
}

fn commodity_channel(b: &Bars) -> Vec<bool> {
    const N: usize = 14;
    let price = typical_price(b);
    let average = rolling_mean(&price, N);
    let deviation = |i: usize| {
        let window = &price[i + 1 - N..=i];
        let m = mean(window);
        mean(&window.iter().map(|x| (x - m).abs()).collect::<Vec<_>>())
    };
    let cci: Vec<f64> = (0..b.len())
        .map(|i| {
            if i + 1 < N {
                return f64::NAN;
            }
            let scale = 0.015 * deviation(i);
            if scale == 0.0 { 0.0 } else { (price[i] - average[i]) / scale }
        })
        .collect();
    hold(b.len(), 1, |i| cci[i - 1] < -100.0 && -100.0 <= cci[i], |i, _| cci[i] > 0.0)
}

fn money_flow(b: &Bars) -> Vec<bool> {
    let price = typical_price(b);
    let flow = |wanted: fn(f64) -> bool| -> Vec<f64> {
        let at = |i: usize| if wanted(price[i] - price[i - 1]) { price[i] * b.v[i] } else { 0.0 };
        rolling_sum(&(0..b.len()).map(|i| if i == 0 { f64::NAN } else { at(i) }).collect::<Vec<_>>(), 14)
    };
    let (up, down) = (flow(|d| d > 0.0), flow(|d| d < 0.0));
    let index = |i: usize| if up[i] + down[i] == 0.0 { 0.0 } else { 100.0 * up[i] / (up[i] + down[i]) };
    hold(b.len(), 1, |i| index(i) < 20.0, |i, _| index(i) > 50.0)
}

/// Long while the close is above an average that rises.
fn above_rising(c: &[f64], average: &[f64]) -> Vec<bool> {
    each(c.len(), |i| i > 0 && c[i] > average[i] && average[i] > average[i - 1])
}

fn weighted_average(v: &[f64], n: usize) -> Vec<f64> {
    let mut out = vec![f64::NAN; v.len()];
    for (i, w) in v.windows(n).enumerate() {
        let total: f64 = w.iter().enumerate().map(|(k, x)| (k + 1) as f64 * x).sum();
        out[i + n - 1] = total / (0.5 * n as f64 * (n as f64 + 1.0));
    }
    out
}

fn hull_trend(b: &Bars) -> Vec<bool> {
    let (fast, slow) = (weighted_average(&b.c, 27), weighted_average(&b.c, 55));
    let gap: Vec<f64> = fast.iter().zip(&slow).map(|(f, s)| 2.0 * f - s).collect();
    above_rising(&b.c, &weighted_average(&gap, 7))
}

fn adaptive_trend(b: &Bars) -> Vec<bool> {
    const N: usize = 10;
    let (n, c) = (b.len(), &b.c);
    let mut average = vec![f64::NAN; n];
    if n < 30 {
        return vec![false; n];
    }
    let steps: Vec<f64> = (0..n).map(|i| if i == 0 { f64::NAN } else { (c[i] - c[i - 1]).abs() }).collect();
    let path = rolling_sum(&steps, N);
    let (fast, slow) = (2.0 / 3.0, 2.0 / 31.0);
    average[N - 1] = c[N - 1];
    for i in N..n {
        let efficiency = if path[i] == 0.0 { 1.0 } else { (c[i] - c[i - N]).abs() / path[i] };
        let x = efficiency * (fast - slow) + slow;
        average[i] = x * x * c[i] + (1.0 - x * x) * average[i - 1];
    }
    above_rising(c, &average)
}

fn vortex(b: &Bars) -> Vec<bool> {
    const N: usize = 14;
    let total = |step: &dyn Fn(usize) -> f64| {
        rolling_sum(&(0..b.len()).map(|i| if i == 0 { f64::NAN } else { step(i) }).collect::<Vec<_>>(), N)
    };
    let range = true_range(b);
    let range = total(&|i| range[i]);
    let up = total(&|i| (b.h[i] - b.l[i - 1]).abs());
    let down = total(&|i| (b.l[i] - b.h[i - 1]).abs());
    let part = |v: &[f64], i: usize| if range[i] == 0.0 && v[i] == 0.0 { 0.0 } else { v[i] / range[i] };
    each(b.len(), |i| part(&up, i) > part(&down, i))
}

pub fn extra(b: &Bars) -> Vec<Position> {
    vec![
        ("vol_tsmom", "Vol Tsmom", scaled_momentum(b)),
        ("keltner_squeeze", "Keltner Squeeze", keltner_squeeze(b)),
        ("vwap_revert", "Vwap Revert", vwap_reversion(b)),
        ("aroon", "Aroon", aroon(b)),
        ("stochrsi", "Stochrsi", stochastic_rsi(b)),
        ("cci_revert", "Cci Revert", commodity_channel(b)),
        ("mfi_revert", "Mfi Revert", money_flow(b)),
        ("hma_trend", "Hma Trend", hull_trend(b)),
        ("kama_trend", "Kama Trend", adaptive_trend(b)),
        ("vortex", "Vortex", vortex(b)),
    ]
}
