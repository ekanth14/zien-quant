//! What the paper fleet decides from prices alone (`fleet.py`): two entry signals, the bracket, expiry and order-flow risk
//! of a proposal, and how closely a stock moves with those already held.
use serde_json::{Value, json};
use std::collections::BTreeMap;

use crate::clock::{day_of, ist};
use crate::execution::brackets;
use crate::indicators::{Bars, atr, ema};
use crate::ledger::{get, num, object, text};
use crate::money::Product;
use crate::python::Moment;
use crate::stats::{mean, median, pstdev, py_sum};
use crate::validation::normal_cdf;
use crate::{Error, Request, Result, bars};

fn last(v: &[f64], n: usize) -> &[f64] {
    &v[v.len().saturating_sub(n)..]
}

/// Population standard deviation, exactly 0 when nothing varies.
fn spread(v: &[f64]) -> f64 {
    if v.windows(2).all(|w| w[0] == w[1]) { 0.0 } else { pstdev(v) }
}

fn log_returns(closes: &[f64]) -> Vec<f64> {
    closes.windows(2).map(|w| (w[1] / w[0]).ln()).collect()
}

/// The EMA 9 is above the EMA 21 and the price holds above it; surer when they have just crossed.
fn trend(b: &Bars) -> Option<f64> {
    let n = b.len();
    if n < 22 {
        return None;
    }
    let (fast, slow) = (ema(&b.c, 9), ema(&b.c, 21));
    let crossed = fast[n - 2] <= slow[n - 2];
    (fast[n - 1] > slow[n - 1] && b.c[n - 1] >= fast[n - 1]).then_some(if crossed { 0.75 } else { 0.65 })
}

/// A close above the last 20 highs after ten quiet bars, with more buyers than sellers in the order book.
fn breakout(b: &Bars, imbalance: f64) -> Option<f64> {
    let n = b.len();
    if n < 50 {
        return None;
    }
    let garman_klass = |i: usize| {
        let (range, body) = ((b.h[i] / b.l[i]).ln(), (b.c[i] / b.o[i]).ln());
        (0.5 * (range * range) - (2.0 * 2f64.ln() - 1.0) * (body * body)).max(0.0)
    };
    let before: Vec<f64> = (n - 50..n - 1).map(garman_klass).collect();
    let (usual, recent) = (py_sum(before.iter().copied()), py_sum(last(&before, 10).iter().copied()));
    let quiet = usual > 0.0 && recent / 10.0 < 0.7 * 0.7 * usual / before.len() as f64;
    let highest = b.h[n - 21..n - 1].iter().copied().fold(f64::MIN, f64::max);
    (quiet && b.c[n - 1] > highest && imbalance > 0.0).then_some(0.8)
}

/// The confidence of one signal, or null.
pub fn signal(request: &Request) -> Result<Value> {
    let body = object(&request.body)?;
    let bars = Bars::parse(get(body, "bars")?)?;
    Ok(match text(body, "rule")? {
        "EMA 9/21" => trend(&bars),
        "Volatility breakout" => breakout(&bars, body.get("imbalance").and_then(Value::as_f64).unwrap_or(0.0)),
        other => return Err(Error(format!("Unknown signal {other}"))),
    }
    .into())
}

/// `scanner.flow`: one-sided volume (VPIN) and rising volatility shrink the position.
fn flow(b: &Bars) -> Value {
    let deltas: Vec<f64> = b.c.windows(2).map(|w| w[1] - w[0]).collect();
    let (mut volumes, mut imbalance, mut series) = (Vec::new(), Vec::new(), Vec::new());
    for i in 19..deltas.len() {
        let sigma = spread(&deltas[i - 19..=i]);
        let bought = if sigma > 0.0 { normal_cdf(deltas[i] / sigma) } else { 0.5 };
        volumes.push(b.v[i + 1]);
        imbalance.push((2.0 * bought - 1.0).abs() * b.v[i + 1]);
        let volume = py_sum(last(&volumes, 20).iter().copied());
        if volumes.len() >= 20 && volume != 0.0 {
            series.push(py_sum(last(&imbalance, 20).iter().copied()) / volume);
        }
    }
    let logs = log_returns(&b.c);
    let usual = if logs.len() >= 30 { spread(last(&logs, 252)) } else { 0.0 };
    let ratio = (usual > 0.0).then(|| spread(last(&logs, 20)) / usual);
    let vpin = series.last().copied();
    let percentile = vpin.map(|now| series.iter().filter(|x| **x <= now).count() as f64 / series.len() as f64);
    let toxic = series.len() >= 10
        && vpin.is_some_and(|now| now > 0.0 && now >= 1.5 * median(&series))
        && percentile.is_some_and(|p| p >= 0.9);
    let multiplier = match ratio {
        Some(r) if r >= 2.5 => 0.25,
        Some(r) if r >= 1.5 => 0.5,
        _ if toxic => 0.5,
        _ => 1.0,
    };
    json!({"vpin": vpin, "percentile": percentile, "toxic": toxic, "vol_ratio": ratio, "multiplier": multiplier})
}

/// Stop, target, expiry and flow risk of a proposal. Delivery trades last five sessions; intraday ones end at square-off.
/// `sized` holds the bars whose range sets the bracket when they are not the signal's own.
pub fn proposal(request: &Request) -> Result<Value> {
    let body = object(&request.body)?;
    let (code, price, now) = (text(body, "product")?, num(body, "price")?.f(), Moment::parse(text(body, "at")?)?);
    let bars = Bars::parse(get(body, "bars")?)?;
    let other = body.get("sized").filter(|v| !v.is_null()).map(Bars::parse).transpose()?;
    let sized = other.as_ref().unwrap_or(&bars);
    let too_short = || Error("Too few bars for a bracket".into());
    let (close, range) = (*sized.c.last().ok_or_else(too_short)?, *atr(sized, 14).last().ok_or_else(too_short)?);
    if !range.is_finite() {
        return Err(too_short());
    }
    let product = Product::parse(code)?;
    let (stop, target) = brackets(num(body, "stop_floor")?.f(), close, range, product);
    let expires = if product == Product::Delivery {
        let (mut expires, mut sessions, mut days) = (now, 0, 0);
        while sessions < 5 && days < 30 {
            (expires, days) = (expires.plus_days(1), days + 1);
            sessions += i64::from(request.calendar.trades(ist(expires.unix()).0));
        }
        expires
    } else {
        now.at_minute(request.calendar.mis_flat)
    };
    Ok(json!({"stop": price * (1.0 - stop), "target": price * (1.0 + target), "expires": expires.iso(), "features": flow(&bars)}))
}

fn pearson(x: &[f64], y: &[f64]) -> Option<f64> {
    let (mx, my) = (mean(x), mean(y));
    let dot = |a: &[f64], ma: f64, b: &[f64], mb: f64| py_sum(a.iter().zip(b).map(|(a, b)| (a - ma) * (b - mb)));
    let (xx, yy) = (dot(x, mx, x, mx), dot(y, my, y, my));
    (spread(x) > 0.0 && spread(y) > 0.0).then(|| dot(x, mx, y, my) / (xx * yy).sqrt())
}

/// The highest correlation of daily returns between a stock and those held, over their last 63 common sessions. Null when
/// one of them has fewer than 40 of them: not known, so not allowed.
pub fn correlation(request: &Request) -> Result<Value> {
    let body = object(&request.body)?;
    let held = get(body, "held")?.as_array().ok_or_else(|| Error("Request has no list of holdings".into()))?;
    let path = request.candles();
    if held.is_empty() {
        return Ok(json!(0.0));
    }
    if !path.exists() {
        return Ok(Value::Null);
    }
    let archive = bars::Archive { db: bars::readonly(&path)?, now: request.now, calendar: &request.calendar };
    let returns = |symbol: &str| -> Result<BTreeMap<i64, f64>> {
        let bars = archive.candles(symbol, "1d", &[], 4000)?;
        let recent = &bars[bars.len().saturating_sub(100)..];
        Ok(recent.windows(2).map(|w| (day_of(w[1].t), (w[1].c / w[0].c).ln())).collect())
    };
    let base = returns(text(body, "symbol")?)?;
    let mut highest = f64::MIN;
    for symbol in held {
        let other = returns(symbol.as_str().ok_or_else(|| Error("A holding has no symbol".into()))?)?;
        let common: Vec<(f64, f64)> = base.iter().filter_map(|(day, x)| Some((*x, *other.get(day)?))).collect();
        let (x, y): (Vec<f64>, Vec<f64>) = common[common.len().saturating_sub(63)..].iter().copied().unzip();
        match pearson(&x, &y) {
            Some(score) if x.len() >= 40 => highest = highest.max(score),
            _ => return Ok(Value::Null),
        }
    }
    Ok(json!(highest))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn bars(closes: &[f64], range: impl Fn(usize) -> f64) -> Bars {
        let row = |(i, c): (usize, &f64)| json!({"t": 1_796_097_600 + 900 * i as i64, "o": c, "h": c + range(i), "l": c - range(i), "c": c, "v": 1000});
        Bars::parse(&closes.iter().enumerate().map(row).collect()).unwrap()
    }

    #[test]
    fn signals() {
        let rising: Vec<f64> = (0..60).map(|i| 100.0 + i as f64).collect();
        let falling: Vec<f64> = rising.iter().rev().copied().collect();
        assert_eq!((trend(&bars(&rising, |_| 1.0)), trend(&bars(&falling, |_| 1.0))), (Some(0.65), None));
        assert_eq!(trend(&bars(&rising[..21], |_| 1.0)), None);
        // Wide bars, then ten quiet ones, then a close above every recent high.
        let mut closes = vec![100.0; 60];
        closes[59] = 105.0;
        let calm = bars(&closes, |i| if i < 40 { 2.0 } else { 0.5 });
        assert_eq!((breakout(&calm, 0.1), breakout(&calm, 0.0)), (Some(0.8), None));
        assert_eq!(breakout(&bars(&closes, |_| 2.0), 0.1), None); // not quiet before
    }

    #[test]
    fn a_price_that_never_moves_has_no_flow_risk() {
        let still = flow(&bars(&[100.0; 60], |_| 0.0));
        assert_eq!(still, json!({"vpin": 0.0, "percentile": 1.0, "toxic": false, "vol_ratio": null, "multiplier": 1.0}));
    }

    #[test]
    fn correlations() {
        let x: Vec<f64> = (0..50).map(|i| f64::from(i % 7)).collect();
        let y: Vec<f64> = x.iter().map(|v| 3.0 - 2.0 * v).collect();
        assert!((pearson(&x, &x).unwrap() - 1.0).abs() < 1e-12 && (pearson(&x, &y).unwrap() + 1.0).abs() < 1e-12);
        assert_eq!(pearson(&x, &[0.1; 50]), None);
    }
}
