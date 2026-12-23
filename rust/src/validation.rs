//! `validation.py`: probability of backtest overfitting over purged splits, and the Deflated Sharpe Ratio.
use std::f64::consts::{E, EULER_GAMMA, PI, SQRT_2};

use crate::series::{mean, std};
use crate::{Result, parallel};

const GROUPS: usize = 8;
const EMBARGO: usize = 1;

/// Probability that the best in-sample column is at or below the out-of-sample median, over every choice of 4 test
/// groups out of 8, and the number of those choices. `label_end[i]` is the last row that row `i` depends on.
pub fn overfitting(columns: &[Vec<f64>], label_end: &[usize]) -> Result<(Option<f64>, usize)> {
    let n = label_end.len();
    let edge = |g: usize| (g as f64 * (n as f64 / GROUPS as f64)).round_ties_even() as usize;
    let bounds: Vec<(usize, usize)> = (0..GROUPS).map(|g| (edge(g), edge(g + 1))).collect();
    let choices: Vec<u32> = (0..1u32 << GROUPS).filter(|c| c.count_ones() as usize == GROUPS / 2).collect();
    let found = parallel(
        &choices,
        || Ok(()),
        |(), choice| {
            let (mut test, mut train) = (vec![false; n], vec![true; n]);
            for (_, (a, b)) in bounds.iter().enumerate().filter(|(g, _)| choice >> g & 1 == 1) {
                test[*a..*b].fill(true);
                for (i, keep) in train.iter_mut().enumerate() {
                    *keep &= i >= *b || label_end[i].max(i) < *a;
                }
                train[*b..n.min(b + EMBARGO)].fill(false);
            }
            let rows = |mask: &[bool]| (0..n).filter(|i| mask[*i]).collect::<Vec<_>>();
            let (train, test) = (rows(&train), rows(&test));
            Ok((train.len() >= 2 && test.len() >= 2).then(|| winner_is_below_median(columns, &train, &test)))
        },
    )?;
    let decided: Vec<bool> = found.into_iter().flatten().collect();
    let share = decided.iter().filter(|below| **below).count() as f64 / decided.len() as f64;
    Ok(((!decided.is_empty()).then_some(share), choices.len()))
}

fn winner_is_below_median(columns: &[Vec<f64>], train: &[usize], test: &[usize]) -> bool {
    // Rules with a single trade all have the same Sharpe ratio, so the rounding decides between them. Adding row by
    // row, as numpy does here, rounds the same way.
    let sharpe = |rows: &[usize]| -> Vec<f64> {
        let n = rows.len() as f64;
        let one = |column: &Vec<f64>| {
            let mean = rows.iter().fold(0.0, |total, i| total + column[*i]) / n;
            let squares = rows.iter().fold(0.0, |total, i| total + (column[*i] - mean) * (column[*i] - mean));
            let sd = (squares / (n - 1.0)).sqrt();
            if sd > 1e-12 { mean / sd } else { 0.0 }
        };
        columns.iter().map(one).collect()
    };
    let (inside, outside) = (sharpe(train), sharpe(test));
    let best = (0..inside.len()).fold(0, |best, k| if inside[k] > inside[best] { k } else { best });
    let count = |hit: &dyn Fn(f64) -> bool| outside.iter().filter(|x| hit(**x)).count() as f64;
    let rank = count(&|x| x < outside[best]) + 0.5 * (count(&|x| x == outside[best]) - 1.0) + 1.0;
    let omega = rank / (columns.len() as f64 + 1.0);
    (omega / (1.0 - omega)).ln() <= 0.0
}

/// Probability that the best of `trials` rules reaches this per-trade Sharpe by luck.
pub fn deflated_sharpe_p(returns: &[f64], trials: usize, variance: Option<f64>) -> f64 {
    let n = returns.len() as f64;
    if returns.len() < 4 || std(returns, 1) < 1e-12 {
        return 1.0;
    }
    let average = mean(returns);
    let sharpe = Some(average / std(returns, 1)).filter(|s| *s != 0.0).unwrap_or(1e-12);
    let variance = variance.filter(|v| *v > 0.0).unwrap_or(1.0 / n);
    let moment = |power: &dyn Fn(f64) -> f64| mean(&returns.iter().map(|r| power(r - average)).collect::<Vec<_>>());
    let second = moment(&|d| d * d);
    let skew = moment(&|d| d * d * d) / second.powf(1.5);
    let kurtosis = moment(&|d| (d * d) * (d * d)) / (second * second);
    let luck = if trials > 1 {
        let count = trials as f64;
        let (first, second) = (normal_quantile(1.0 - 1.0 / count), normal_quantile(1.0 - 1.0 / (count * E)));
        variance.sqrt() * ((1.0 - EULER_GAMMA) * first + EULER_GAMMA * second)
    } else {
        0.0
    };
    let spread = (1.0 - skew * sharpe + ((kurtosis - 1.0) / 4.0) * (sharpe * sharpe)).max(1e-12);
    let error = (spread / (n - 1.0)).sqrt();
    if error <= 1e-12 {
        return 1.0;
    }
    1.0 - normal_cdf((sharpe - luck) / error).clamp(0.0, 1.0)
}

/// Chance of a standard normal value above `x` >= 0.
fn upper_tail(x: f64) -> f64 {
    let density = (-x * x / 2.0).exp() / (2.0 * PI).sqrt();
    if x < 2.5 {
        // Every term is positive, so nothing cancels until the subtraction from 1/2.
        let (mut term, mut total, mut k) = (x, x, 1.0);
        while term > total * 1e-17 {
            k += 2.0;
            term *= x * x / k;
            total += term;
        }
        return 0.5 - density * total;
    }
    // Laplace's continued fraction x + 1/(x + 2/(x + 3/...)), from the inside out.
    density / (1..=200).rev().fold(x, |rest, k| x + k as f64 / rest)
}

pub fn normal_cdf(x: f64) -> f64 {
    if x < 0.0 { upper_tail(-x) } else { 1.0 - upper_tail(x) }
}

/// Inverse of `normal_cdf` for 0 < p < 1.
fn normal_quantile(p: f64) -> f64 {
    let tail = p.min(1.0 - p);
    if tail <= 0.0 {
        return if p <= 0.0 { f64::NEG_INFINITY } else { f64::INFINITY };
    }
    // Newton's method on ln(tail), which is concave: from the right-hand side it cannot overshoot.
    let mut x = (-2.0 * tail.ln()).sqrt();
    for _ in 0..60 {
        let above = upper_tail(x);
        let step = (above / tail).ln() * above * (2.0 * PI).sqrt() * (x * x / 2.0).exp();
        x += step;
        if step.abs() <= 1e-16 * x.abs().max(SQRT_2) {
            break;
        }
    }
    if p < 0.5 { -x } else { x }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normal_distribution() {
        // scipy.stats.norm: cdf(1), cdf(-3), cdf(-10), ppf(0.975), ppf(0.02), ppf(1 - 1e-9)
        let close = |a: f64, b: f64| assert!((a / b - 1.0).abs() < 2e-13, "{a} {b}");
        close(normal_cdf(1.0), 0.841_344_746_068_542_9);
        close(normal_cdf(-3.0), 0.001_349_898_031_630_094_5);
        close(normal_cdf(-10.0), 7.619_853_024_160_527e-24);
        close(normal_quantile(0.975), 1.959_963_984_540_054);
        close(normal_quantile(0.02), -2.053_748_910_631_823);
        assert!(normal_quantile(0.5).abs() < 1e-15);
        assert_eq!(normal_quantile(1.0), f64::INFINITY);
    }

    #[test]
    fn a_rule_that_always_wins_is_not_overfitted() {
        let noise = |i: usize, k: usize| ((i * 7919 + k * 104_729) % 1000) as f64 / 1e5 - 0.005;
        let mut columns: Vec<Vec<f64>> = (0..6).map(|k| (0..200).map(|i| noise(i, k)).collect()).collect();
        columns[3].iter_mut().for_each(|r| *r += 0.01);
        let ends: Vec<usize> = (0..200).collect();
        assert_eq!(overfitting(&columns, &ends).unwrap(), (Some(0.0), 70));
        assert!(deflated_sharpe_p(&columns[3], 6, None) < 1e-6);
        assert_eq!(deflated_sharpe_p(&[0.01; 20], 6, None), 1.0);
    }
}
