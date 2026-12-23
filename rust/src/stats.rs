//! The arithmetic of `indicators.py` and of the Python functions it uses, in the same order, so results agree.

/// Python 3.12's `sum` of floats, which carries the rounding error along (Neumaier).
pub fn py_sum(values: impl IntoIterator<Item = f64>) -> f64 {
    let (mut total, mut lost) = (0.0f64, 0.0f64);
    for x in values {
        let next = total + x;
        lost += if total.abs() >= x.abs() { (total - next) + x } else { (x - next) + total };
        total = next;
    }
    if lost != 0.0 && lost.is_finite() { total + lost } else { total }
}

/// Python's `round(x, digits)`: the nearest decimal, judged on the exact value.
pub fn py_round(x: f64, digits: usize) -> f64 {
    format!("{x:.digits$}").parse().unwrap_or(x)
}

/// Python's `a // b` for a >= 0 and b > 0: exact, where `(a / b).floor()` can round up to the next whole number.
pub fn py_floor_div(a: f64, b: f64) -> f64 {
    let quotient = (a - a % b) / b;
    let floor = quotient.floor();
    if quotient - floor > 0.5 { floor + 1.0 } else { floor }
}

pub fn mean(v: &[f64]) -> f64 {
    py_sum(v.iter().copied()) / v.len() as f64
}

/// Population standard deviation.
pub fn pstdev(v: &[f64]) -> f64 {
    let (n, m) = (v.len() as f64, mean(v));
    let drift = py_sum(v.iter().map(|x| x - m));
    ((py_sum(v.iter().map(|x| (x - m) * (x - m))) - drift * drift / n).max(0.0) / n).sqrt()
}

pub fn median(v: &[f64]) -> f64 {
    let mut s = v.to_vec();
    s.sort_by(f64::total_cmp);
    let half = s.len() / 2;
    if s.len() % 2 == 1 { s[half] } else { (s[half - 1] + s[half]) / 2.0 }
}

/// Last value of the simple average; `None` with fewer than `n` values.
pub fn sma(v: &[f64], n: usize) -> Option<f64> {
    let mut s = 0.0;
    for (i, x) in v.iter().enumerate() {
        s += x;
        if i >= n {
            s -= v[i - n];
        }
    }
    (v.len() >= n).then(|| s / n as f64)
}

/// Last value of the exponential average, started from the plain average of the first `n` values.
pub fn ema(v: &[f64], n: usize) -> Option<f64> {
    let start = v.get(..n)?;
    let k = 2.0 / (n as f64 + 1.0);
    Some(v[n..].iter().fold(mean(start), |prev, x| k * x + (1.0 - k) * prev))
}

/// Last value of Wilder's RSI.
pub fn rsi(closes: &[f64], n: usize) -> Option<f64> {
    if closes.len() <= n {
        return None;
    }
    let steps: Vec<f64> = closes.windows(2).map(|w| w[1] - w[0]).collect();
    let (size, mut gain, mut loss) = (n as f64, 0.0, 0.0);
    for d in &steps[..n] {
        gain += d.max(0.0);
        loss += (-d).max(0.0);
    }
    gain /= size;
    loss /= size;
    for d in &steps[n..] {
        gain = (gain * (size - 1.0) + d.max(0.0)) / size;
        loss = (loss * (size - 1.0) + (-d).max(0.0)) / size;
    }
    Some(if loss == 0.0 { 100.0 } else { 100.0 - 100.0 / (1.0 + gain / loss) })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sum_keeps_small_parts() {
        assert_eq!(py_sum([1e16, 1.0, -1e16]), 1.0);
        assert_eq!(py_sum([0.1; 10]), 1.0);
        assert_eq!(py_sum([]), 0.0);
    }

    #[test]
    fn rounding_follows_python() {
        assert_eq!((py_round(2.675, 2), py_round(0.125, 2), py_round(0.375, 2), py_round(-1.0005, 3)), (2.67, 0.12, 0.38, -1.0));
        assert!(py_round(f64::NAN, 2).is_nan());
    }

    #[test]
    fn floor_division_follows_python() {
        assert_eq!(
            (py_floor_div(1.0, 0.1), py_floor_div(0.6, 0.2), py_floor_div(7.5, 2.5), py_floor_div(99.0, 100.0)),
            (9.0, 2.0, 3.0, 0.0)
        );
    }

    #[test]
    fn averages() {
        let v = [1.0, 2.0, 3.0, 4.0];
        assert_eq!((mean(&v), median(&v), median(&v[..3])), (2.5, 2.5, 2.0));
        assert_eq!(pstdev(&v), 1.25f64.sqrt());
        assert_eq!(pstdev(&[7.0; 5]), 0.0);
        assert_eq!((sma(&v, 2), sma(&v, 5)), (Some(3.5), None));
        assert_eq!((ema(&v, 3), ema(&v, 5)), (Some(3.0), None));
    }

    #[test]
    fn rsi_limits() {
        let up: Vec<f64> = (1..=20).map(f64::from).collect();
        let down: Vec<f64> = up.iter().rev().copied().collect();
        assert_eq!((rsi(&up, 14), rsi(&down, 14), rsi(&up[..14], 14)), (Some(100.0), Some(0.0), None));
    }
}
