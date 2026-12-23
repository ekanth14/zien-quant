//! `indicators.py` over whole series. Bars without a value are NaN, which every comparison treats as "no".
use crate::bars::Bar;
use crate::clock;
use crate::stats::py_sum;
use crate::{Error, Result};
use serde_json::Value;

/// The bars of one stock as columns, with each bar's IST day and minute of the day.
pub struct Bars {
    pub t: Vec<i64>,
    pub day: Vec<i64>,
    pub minute: Vec<i64>,
    /// The bar starts exactly on its minute.
    pub on_minute: Vec<bool>,
    pub o: Vec<f64>,
    pub h: Vec<f64>,
    pub l: Vec<f64>,
    pub c: Vec<f64>,
    pub v: Vec<f64>,
}

impl Bars {
    pub fn len(&self) -> usize {
        self.t.len()
    }

    fn with_capacity(n: usize) -> Self {
        let f = || Vec::with_capacity(n);
        let i = || Vec::with_capacity(n);
        Self { t: i(), day: i(), minute: i(), on_minute: Vec::with_capacity(n), o: f(), h: f(), l: f(), c: f(), v: f() }
    }

    fn push(&mut self, t: f64, [o, h, l, c, v]: [f64; 5]) {
        let (day, second) = clock::ist(t);
        self.t.push(t as i64);
        self.day.push(day);
        self.minute.push((second / 60.0) as i64);
        self.on_minute.push(second % 60.0 == 0.0);
        self.o.push(o);
        self.h.push(h);
        self.l.push(l);
        self.c.push(c);
        self.v.push(v);
    }

    /// Bars as `data.candles` returns them.
    pub fn parse(rows: &Value) -> Result<Self> {
        let rows = rows.as_array().map(Vec::as_slice).unwrap_or_default();
        let mut out = Self::with_capacity(rows.len());
        for row in rows {
            let field = |key: &str| row[key].as_f64().ok_or_else(|| Error(format!("A bar has no {key}")));
            out.push(field("t")?, [field("o")?, field("h")?, field("l")?, field("c")?, field("v")?]);
        }
        Ok(out)
    }
}

impl From<&[Bar]> for Bars {
    fn from(bars: &[Bar]) -> Self {
        let mut out = Self::with_capacity(bars.len());
        for b in bars {
            out.push(b.t as f64, [b.o, b.h, b.l, b.c, b.v]);
        }
        out
    }
}

pub fn highest(v: &[f64]) -> f64 {
    v.iter().copied().fold(f64::MIN, f64::max)
}

pub fn lowest(v: &[f64]) -> f64 {
    v.iter().copied().fold(f64::MAX, f64::min)
}

/// `a < b`, or either is missing: how the rules end a position.
pub fn below(a: f64, b: f64) -> bool {
    a.is_nan() || b.is_nan() || a < b
}

/// Follows a position bar by bar: `enter(i)` opens it, `exit(i, bars held)` closes it.
pub fn hold(n: usize, start: usize, enter: impl Fn(usize) -> bool, exit: impl Fn(usize, usize) -> bool) -> Vec<bool> {
    let (mut inside, mut held) = (false, 0);
    let mut out = vec![false; n];
    for (i, position) in out.iter_mut().enumerate().skip(start) {
        if inside {
            held += 1;
            inside = !exit(i, held);
        } else if enter(i) {
            (inside, held) = (true, 0);
        }
        *position = inside;
    }
    out
}

pub fn sma(v: &[f64], n: usize) -> Vec<f64> {
    let mut s = 0.0;
    (0..v.len())
        .map(|i| {
            s += v[i];
            if i >= n {
                s -= v[i - n];
            }
            if i + 1 >= n { s / n as f64 } else { f64::NAN }
        })
        .collect()
}

/// `sma` of a series that starts late: the average begins with the first value.
pub fn sma_from_first(v: &[f64], n: usize) -> Vec<f64> {
    let first = v.iter().position(|x| !x.is_nan()).unwrap_or(v.len());
    let mut out = vec![f64::NAN; first];
    out.extend(sma(&v[first..], n));
    out
}

/// Exponential average, started from the plain average of the first `n` values. Only leading values may be missing.
pub fn ema(v: &[f64], n: usize) -> Vec<f64> {
    let mut out = vec![f64::NAN; v.len()];
    let first = v.iter().position(|x| !x.is_nan()).unwrap_or(v.len());
    let Some(seed) = v.get(first..first + n) else { return out };
    let k = 2.0 / (n as f64 + 1.0);
    let mut prev = py_sum(seed.iter().copied()) / n as f64;
    out[first + n - 1] = prev;
    for i in first + n..v.len() {
        prev = k * v[i] + (1.0 - k) * prev;
        out[i] = prev;
    }
    out
}

/// Population standard deviation of each window.
pub fn stdev(v: &[f64], n: usize) -> Vec<f64> {
    let mut out = vec![f64::NAN; v.len()];
    for (i, w) in v.windows(n).enumerate() {
        let m = py_sum(w.iter().copied()) / n as f64;
        out[i + n - 1] = (py_sum(w.iter().map(|x| (x - m) * (x - m))) / n as f64).sqrt();
    }
    out
}

pub fn rsi(c: &[f64], n: usize) -> Vec<f64> {
    let mut out = vec![f64::NAN; c.len()];
    if c.len() <= n {
        return out;
    }
    let size = n as f64;
    let step = |i: usize| (f64::max(c[i] - c[i - 1], 0.0), f64::max(c[i - 1] - c[i], 0.0));
    let level = |gain: f64, loss: f64| if loss == 0.0 { 100.0 } else { 100.0 - 100.0 / (1.0 + gain / loss) };
    let (mut gain, mut loss) = (1..=n).map(step).fold((0.0, 0.0), |(a, b), (x, y)| (a + x, b + y));
    (gain, loss) = (gain / size, loss / size);
    out[n] = level(gain, loss);
    for (i, out) in out.iter_mut().enumerate().skip(n + 1) {
        let (up, down) = step(i);
        gain = (gain * (size - 1.0) + up) / size;
        loss = (loss * (size - 1.0) + down) / size;
        *out = level(gain, loss);
    }
    out
}

pub fn true_range(b: &Bars) -> Vec<f64> {
    (0..b.len())
        .map(|i| {
            let range = b.h[i] - b.l[i];
            if i == 0 { range } else { range.max((b.h[i] - b.c[i - 1]).abs()).max((b.l[i] - b.c[i - 1]).abs()) }
        })
        .collect()
}

pub fn atr(b: &Bars, n: usize) -> Vec<f64> {
    sma(&true_range(b), n)
}

pub fn atr_wilder(b: &Bars, n: usize) -> Vec<f64> {
    let tr = true_range(b);
    let mut out = vec![f64::NAN; tr.len()];
    let Some(seed) = tr.get(..n) else { return out };
    let (size, mut prev) = (n as f64, py_sum(seed.iter().copied()) / n as f64);
    out[n - 1] = prev;
    for i in n..tr.len() {
        prev = (prev * (size - 1.0) + tr[i]) / size;
        out[i] = prev;
    }
    out
}

/// MACD line (12, 26), its signal (9) and their difference.
pub fn macd(c: &[f64]) -> (Vec<f64>, Vec<f64>, Vec<f64>) {
    let minus = |a: &[f64], b: &[f64]| a.iter().zip(b).map(|(x, y)| x - y).collect::<Vec<_>>();
    let line = minus(&ema(c, 12), &ema(c, 26));
    let signal = ema(&line, 9);
    let difference = minus(&line, &signal);
    (line, signal, difference)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn averages_start_when_the_window_is_full() {
        let v = [1.0, 2.0, 3.0, 4.0];
        assert!(sma(&v, 3)[1].is_nan() && ema(&v, 3)[1].is_nan());
        assert_eq!((sma(&v, 3)[3], ema(&v, 3)[3]), (3.0, 3.0));
        assert_eq!(stdev(&v, 4)[3], 1.25f64.sqrt());
        let late = [f64::NAN, 1.0, 3.0, 5.0];
        assert_eq!((sma_from_first(&late, 2)[2], ema(&late, 2)[2]), (2.0, 2.0));
        assert!(ema(&v, 9).iter().all(|x| x.is_nan()));
    }

    #[test]
    fn a_position_closes_after_the_bars_it_was_held() {
        assert_eq!(hold(6, 0, |i| i == 1, |_, held| held >= 2), [false, true, true, false, false, false]);
        assert_eq!(hold(4, 2, |_| true, |_, _| false), [false, false, true, true]);
    }
}
