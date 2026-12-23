//! `potential.py`: the universe ranked by five factors from closed daily bars.
use serde_json::{Map, Value, json};
use std::cmp::Ordering;
use std::collections::HashMap;

use crate::bars::{Archive, actions_for, readonly};
use crate::clock::parse_day;
use crate::indicators::{Bars, highest};
use crate::listing::state;
use crate::rules_india::{Returns, align, log_returns, momentum_score};
use crate::series::{mean, quantile, std};
use crate::stats::{py_round, py_sum};
use crate::{Request, Result, parallel};

pub const NIFTY: &str = "NSE:NIFTY50-INDEX";

/// Name and weight of each factor, in the order of `Factors::values`.
const WEIGHTS: [(&str, f64); 5] =
    [("resid_mom", 0.30), ("mom_score", 0.25), ("high52", 0.15), ("low_vol", 0.15), ("delivery", 0.15)];

struct Factors {
    /// NaN when a factor cannot be computed.
    values: [f64; 5],
    above_average: bool,
    month: f64,
}

/// `None` with fewer than 260 bars.
fn factors(b: &Bars, nifty: &HashMap<i64, f64>, delivery: Option<&HashMap<i64, f64>>) -> Option<Factors> {
    let (n, c) = (b.len(), &b.c);
    if n < 260 {
        return None;
    }
    let last = n - 1;
    let logs = log_returns(c);
    let residual = Returns::new(c, &align(&b.day, nifty)).residual_momentum(last);
    let known: Vec<f64> =
        delivery.map_or_else(Vec::new, |d| b.day[n - 20..].iter().filter_map(|day| d.get(day).copied()).collect());
    let shift = if known.len() >= 10 { mean(&known[known.len() - 5..]) - mean(&known) } else { f64::NAN };
    Some(Factors {
        values: [
            residual,
            momentum_score(c, &logs, last),
            c[last] / highest(&b.h[n - 252..]),
            -(std(&logs[n - 252..], 1) * 252f64.sqrt()),
            shift,
        ],
        above_average: c[last] > mean(&c[n - 200..]),
        month: c[last] / c[n - 22] - 1.0,
    })
}

/// Distance from the average in standard deviations, with both tails cut at 2%. NaN for all when there is nothing to compare.
fn scores(values: &[f64]) -> Vec<f64> {
    let known: Vec<f64> = values.iter().copied().filter(|v| !v.is_nan()).collect();
    let mut out = vec![f64::NAN; values.len()];
    if known.len() < 10 {
        return out;
    }
    let (low, high) = (quantile(&known, 2.0 / 100.0), quantile(&known, 98.0 / 100.0));
    let clipped: Vec<f64> = known.iter().map(|v| v.max(low).min(high)).collect();
    let (average, sd) = (mean(&clipped), std(&clipped, 0));
    if sd > 0.0 {
        for (z, v) in out.iter_mut().zip(values) {
            *z = (v.max(low).min(high) - average) / sd;
            if v.is_nan() {
                *z = f64::NAN;
            }
        }
    }
    out
}

/// Delivery % by stock and day, from the exchange's daily reports.
fn deliveries(request: &Request) -> Result<HashMap<String, HashMap<i64, f64>>> {
    let path = request.runtime.join("nse_daily.db");
    let mut out: HashMap<String, HashMap<i64, f64>> = HashMap::new();
    if !path.exists() {
        return Ok(out);
    }
    let db = readonly(&path)?;
    let mut query = db.prepare("SELECT day, symbol, delivery_pct FROM daily WHERE delivery_pct IS NOT NULL")?;
    let mut rows = query.query([])?;
    let mut day = (String::new(), 0);
    while let Some(r) = rows.next()? {
        let (text, symbol) = (r.get_ref(0)?.as_str()?, r.get_ref(1)?.as_str()?);
        if day.0 != text {
            day = (text.into(), parse_day(text)?);
        }
        let value: f64 = r.get(2)?;
        match out.get_mut(symbol) {
            Some(days) => {
                days.insert(day.1, value);
            }
            None => {
                out.insert(symbol.into(), HashMap::from([(day.1, value)]));
            }
        }
    }
    Ok(out)
}

pub fn rank(request: &Request) -> Result<Value> {
    let universe = state(&request.runtime, "universe.json")?;
    let listed = universe.get("symbols").and_then(Value::as_array).into_iter().flatten();
    let members: Vec<&str> = listed.filter_map(|r| r["symbol"].as_str()).collect();
    let path = request.candles();
    if !path.exists() {
        return Ok(json!({"count": 0, "universe": members.len(), "nifty_bars": 0, "rows": []}));
    }
    let actions = state(&request.runtime, "corporate_actions.json")?;
    let open = || Ok(Archive { db: readonly(&path)?, now: request.now, calendar: &request.calendar });
    let nifty = Bars::from(&open()?.candles(NIFTY, "1d", &[], 4000)?[..]);
    let index: HashMap<i64, f64> = nifty.day.iter().copied().zip(nifty.c.iter().copied()).collect();
    let delivery = deliveries(request)?;
    let found = parallel(&members, open, |archive, symbol| {
        let bars = archive.candles(symbol, "1d", &actions_for(&actions, symbol)?, 800)?;
        Ok(factors(&Bars::from(&bars[..]), &index, delivery.get(*symbol)))
    })?;
    let found: Vec<(&str, Factors)> = members.iter().zip(found).filter_map(|(s, f)| Some((*s, f?))).collect();
    let z: Vec<Vec<f64>> = (0..5).map(|k| scores(&found.iter().map(|(_, f)| f.values[k]).collect::<Vec<_>>())).collect();
    let mut rows: Vec<(f64, Map<String, Value>)> = Vec::with_capacity(found.len());
    for (i, (symbol, f)) in found.iter().enumerate() {
        let parts: Vec<(&str, f64, f64)> =
            WEIGHTS.iter().zip(&z).filter(|(_, z)| !z[i].is_nan()).map(|((name, w), z)| (*name, *w, z[i])).collect();
        if parts.is_empty() {
            continue;
        }
        let weight = py_sum(parts.iter().map(|p| p.1));
        let score = py_round(py_sum(parts.iter().map(|p| p.1 * p.2)) / weight, 3);
        let shown: Map<String, Value> = parts.iter().map(|p| (p.0.into(), py_round(p.2, 2).into())).collect();
        let [residual, momentum, high, calm, shift] = f.values;
        let row = json!({"symbol": symbol, "score": score, "z": shown, "resid_mom": residual, "mom_score": momentum, "high52": high,
                         "vol": -calm, "delivery_shift": shift, "ret_1m": f.month, "above200": f.above_average});
        let Value::Object(row) = row else { unreachable!() };
        rows.push((score, row));
    }
    rows.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(Ordering::Equal));
    let rows: Vec<Value> = rows
        .into_iter()
        .enumerate()
        .map(|(i, (_, mut row))| {
            row.insert("rank".into(), (i + 1).into());
            row.into()
        })
        .collect();
    Ok(json!({"count": rows.len(), "universe": members.len(), "nifty_bars": nifty.len(), "rows": rows}))
}
