//! numpy's and pandas' arithmetic on whole series, step for step, so that comparisons fall the same way as in Python.
//! A missing value is NaN.
use std::collections::VecDeque;

/// numpy's pairwise sum of a contiguous array.
pub fn sum(v: &[f64]) -> f64 {
    let n = v.len();
    if n < 8 {
        return v.iter().fold(0.0, |s, x| s + x);
    }
    if n <= 128 {
        let mut r = [0.0; 8];
        r.copy_from_slice(&v[..8]);
        let (blocks, rest) = v[8..].as_chunks::<8>();
        for block in blocks {
            for (total, x) in r.iter_mut().zip(block) {
                *total += x;
            }
        }
        let total = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
        return rest.iter().fold(total, |s, x| s + x);
    }
    let half = n / 2 - (n / 2) % 8;
    sum(&v[..half]) + sum(&v[half..])
}

pub fn mean(v: &[f64]) -> f64 {
    sum(v) / v.len() as f64
}

/// Variance with `ddof` degrees of freedom removed.
pub fn var(v: &[f64], ddof: usize) -> f64 {
    let m = mean(v);
    let squares: Vec<f64> = v.iter().map(|x| (x - m) * (x - m)).collect();
    sum(&squares) / v.len().saturating_sub(ddof) as f64
}

pub fn std(v: &[f64], ddof: usize) -> f64 {
    var(v, ddof).sqrt()
}

/// `np.quantile` with linear interpolation; `q` from 0 to 1.
pub fn quantile(v: &[f64], q: f64) -> f64 {
    let mut s = v.to_vec();
    s.sort_unstable_by(f64::total_cmp);
    let at = (s.len() - 1) as f64 * q;
    let low = at.floor();
    let (a, b, t) = (s[low as usize], s[(low as usize + 1).min(s.len() - 1)], at - low);
    if t >= 0.5 { b - (b - a) * (1.0 - t) } else { a + (b - a) * t }
}

pub fn shift(v: &[f64], k: usize) -> Vec<f64> {
    let gap = k.min(v.len());
    let mut out = vec![f64::NAN; gap];
    out.extend_from_slice(&v[..v.len() - gap]);
    out
}

/// Kahan-compensated running total, as pandas keeps one for values entering a window and one for values leaving it.
struct Window {
    total: f64,
    lost_in: f64,
    lost_out: f64,
    count: usize,
    negative: usize,
    same: usize,
    last: f64,
}

impl Window {
    fn new(first: f64) -> Self {
        Self { total: 0.0, lost_in: 0.0, lost_out: 0.0, count: 0, negative: 0, same: 0, last: first }
    }

    fn step(total: &mut f64, lost: &mut f64, x: f64) {
        let y = x - *lost;
        let t = *total + y;
        *lost = t - *total - y;
        *total = t;
    }

    fn enter(&mut self, x: f64) {
        if x.is_nan() {
            return;
        }
        Self::step(&mut self.total, &mut self.lost_in, x);
        self.count += 1;
        self.negative += usize::from(x.is_sign_negative());
        self.same = if x == self.last { self.same + 1 } else { 1 };
        self.last = x;
    }

    fn leave(&mut self, x: f64) {
        if x.is_nan() {
            return;
        }
        Self::step(&mut self.total, &mut self.lost_out, -x);
        self.count -= 1;
        self.negative -= usize::from(x.is_sign_negative());
    }

    fn sum(&self) -> f64 {
        if self.same >= self.count { self.last * self.count as f64 } else { self.total }
    }

    fn mean(&self) -> f64 {
        let result = self.total / self.count as f64;
        if self.same >= self.count {
            self.last
        } else if (self.negative == 0 && result < 0.0) || (self.negative == self.count && result > 0.0) {
            0.0
        } else {
            result
        }
    }
}

fn rolling(v: &[f64], n: usize, result: impl Fn(&Window) -> f64) -> Vec<f64> {
    let mut w = Window::new(v.first().copied().unwrap_or(f64::NAN));
    (0..v.len())
        .map(|i| {
            if i >= n && n == 1 {
                w = Window::new(v[i]); // windows do not overlap
            } else if i >= n {
                w.leave(v[i - n]);
            }
            w.enter(v[i]);
            if w.count >= n { result(&w) } else { f64::NAN }
        })
        .collect()
}

pub fn rolling_mean(v: &[f64], n: usize) -> Vec<f64> {
    rolling(v, n, Window::mean)
}

pub fn rolling_sum(v: &[f64], n: usize) -> Vec<f64> {
    rolling(v, n, Window::sum)
}

#[derive(Default)]
struct Spread {
    count: f64,
    mean: f64,
    squares: f64,
    lost_in: f64,
    lost_out: f64,
    unstable: bool,
}

impl Spread {
    const TOLERANCE: f64 = f64::EPSILON * 1e3;

    fn enter(&mut self, x: f64) {
        if x.is_nan() {
            return;
        }
        self.count += 1.0;
        let (before, squares) = (self.mean - self.lost_in, self.squares);
        let y = x - self.lost_in;
        let t = y - self.mean;
        self.lost_in = t + self.mean - y;
        self.mean += t / self.count;
        self.squares += (x - before) * (x - self.mean);
        self.unstable |= squares * Self::TOLERANCE > self.squares;
    }

    fn leave(&mut self, x: f64) {
        if x.is_nan() {
            return;
        }
        self.count -= 1.0;
        if self.count == 0.0 {
            (self.mean, self.squares, self.unstable) = (0.0, 0.0, false);
            return;
        }
        let (before, squares) = (self.mean - self.lost_out, self.squares);
        let y = x - self.lost_out;
        let t = y - self.mean;
        self.lost_out = t + self.mean - y;
        self.mean -= t / self.count;
        self.squares -= (x - before) * (x - self.mean);
        self.unstable |= squares * Self::TOLERANCE > self.squares;
    }
}

/// Sample standard deviation of each full window of `n` values.
pub fn rolling_std(v: &[f64], n: usize) -> Vec<f64> {
    let mut w = Spread::default();
    (0..v.len())
        .map(|i| {
            if i >= n {
                w.leave(v[i - n]);
            }
            if i > 0 {
                w.enter(v[i]);
            }
            if i == 0 || w.unstable {
                w = Spread::default();
                v[(i + 1).saturating_sub(n)..=i].iter().for_each(|x| w.enter(*x));
                w.unstable = false;
            }
            if w.count >= n as f64 { (w.squares / (w.count - 1.0)).max(0.0).sqrt() } else { f64::NAN }
        })
        .collect()
}

fn rolling_extreme(v: &[f64], n: usize, beats: impl Fn(f64, f64) -> bool) -> Vec<f64> {
    let (mut best, mut valid): (VecDeque<usize>, usize) = (VecDeque::new(), 0);
    (0..v.len())
        .map(|i| {
            if i >= n && !v[i - n].is_nan() {
                valid -= 1;
            }
            while best.front().is_some_and(|k| k + n <= i) {
                best.pop_front();
            }
            if !v[i].is_nan() {
                valid += 1;
                while best.back().is_some_and(|k| !beats(v[*k], v[i])) {
                    best.pop_back();
                }
                best.push_back(i);
            }
            if valid >= n { v[best[0]] } else { f64::NAN }
        })
        .collect()
}

pub fn rolling_max(v: &[f64], n: usize) -> Vec<f64> {
    rolling_extreme(v, n, |a, b| a > b)
}

pub fn rolling_min(v: &[f64], n: usize) -> Vec<f64> {
    rolling_extreme(v, n, |a, b| a < b)
}

/// `Series.ewm(com, adjust=False).mean()`.
fn ewm(v: &[f64], com: f64) -> Vec<f64> {
    let new = 1.0 / (1.0 + com);
    let keep = 1.0 - new;
    let (mut average, mut old) = (f64::NAN, 1.0);
    v.iter()
        .map(|&x| {
            if average.is_nan() {
                average = x;
            } else {
                old *= keep;
                if !x.is_nan() {
                    if average != x {
                        average = (old * average + new * x) / (old + new);
                    }
                    old = 1.0;
                }
            }
            average
        })
        .collect()
}

pub fn ewm_span(v: &[f64], span: f64) -> Vec<f64> {
    ewm(v, (span - 1.0) / 2.0)
}

/// Wilder's average: `ewm(alpha=1/n)`.
pub fn ewm_wilder(v: &[f64], n: f64) -> Vec<f64> {
    let alpha = 1.0 / n;
    ewm(v, (1.0 - alpha) / alpha)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pairwise_sum() {
        let v: Vec<f64> = (0..1000).map(|i| 0.1 + f64::from(i) * 1e-3).collect();
        assert!((sum(&v) - 599.5).abs() < 1e-10);
        assert_eq!((sum(&[]), sum(&[1.0; 9]), sum(&[0.5; 300])), (0.0, 9.0, 150.0));
    }

    #[test]
    fn quantiles() {
        let v = [4.0, 1.0, 3.0, 2.0];
        assert_eq!((quantile(&v, 0.0), quantile(&v, 0.5), quantile(&v, 1.0)), (1.0, 2.5, 4.0));
        assert_eq!((std(&v, 1), var(&v, 0)), ((5.0f64 / 3.0).sqrt(), 1.25));
    }

    #[test]
    fn flat_windows_leave_no_residue() {
        let mut v = vec![0.1, 0.7, 12.3];
        v.extend([0.3; 6]);
        assert_eq!(rolling_mean(&v, 5)[8], 0.3);
        assert_eq!(rolling_std(&v, 5)[8], 0.0);
        assert!(rolling_mean(&v, 5)[3].is_nan());
        assert_eq!(rolling_sum(&[1.0, 2.0, 3.0], 2)[1..], [3.0, 5.0]);
    }

    #[test]
    fn extremes_skip_windows_with_a_gap() {
        let v = [1.0, 5.0, 2.0, f64::NAN, 3.0, 4.0, 0.5];
        let high = rolling_max(&v, 3);
        assert_eq!((high[2], high[6]), (5.0, 4.0));
        assert!(high[3].is_nan() && high[5].is_nan());
        assert_eq!(rolling_min(&v, 3)[6], 0.5);
    }

    #[test]
    fn exponential_average_starts_at_the_first_value() {
        let v = ewm_span(&[f64::NAN, 2.0, 4.0], 3.0);
        assert!(v[0].is_nan());
        assert_eq!(v[1..], [2.0, 3.0]);
        assert_eq!(ewm_wilder(&[5.0; 4], 14.0), [5.0; 4]);
        assert_eq!(shift(&[1.0, 2.0], 1)[1], 1.0);
    }
}
