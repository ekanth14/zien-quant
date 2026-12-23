//! The Strategy Lab (`lab.py`): every rule's positions, its bracket trades after charges, and the promotion gate.
use serde_json::{Value, json};
use std::cmp::Ordering;
use std::thread;

use crate::clock::Calendar;
use crate::execution::{DAY, Execution, Market, Outcome, taken};
use crate::indicators::{Bars, ema, highest};
use crate::money::Product;
use crate::rules_india::Context;
use crate::series::{mean, std, sum, var};
use crate::stats::{mean as py_mean, py_sum};
use crate::{Error, Request, Result, parallel, rules, rules_india, rules_popular, validation};

const WARM_UP: usize = 252;
const BUDGET: f64 = 100_000.0;

struct Rule {
    key: String,
    name: String,
    long: Vec<bool>,
}

/// Long while the close is above a level: the high of the first `opening` minutes, or without them the previous
/// session's high. Only complete ranges count.
fn above_range(b: &Bars, step: i64, opening: Option<i64>, confirmed_volume: bool, calendar: &Calendar) -> Vec<bool> {
    let mut out = vec![false; b.len()];
    let (mut start, mut previous) = (0, None);
    // High and volume of each bar slot of the current session.
    let mut slots: Vec<Option<(f64, f64)>> = Vec::new();
    let peak = |slots: &[Option<(f64, f64)>]| {
        let highs: Option<Vec<f64>> = slots.iter().map(|s| s.map(|(high, _)| high)).collect();
        highs.filter(|h| !h.is_empty()).map(|h| highest(&h))
    };
    let first = opening.map_or(0, |minutes| ((minutes + step - 1) / step) as usize);
    for i in 0..b.len() {
        if i == 0 || b.day[i] != b.day[i - 1] {
            previous = None;
            if i > 0 {
                let mut day = b.day[i] - 1;
                while day > b.day[i - 1] && calendar.knows(day) && !calendar.trades(day) {
                    day -= 1;
                }
                previous = peak(&slots).filter(|_| day == b.day[i - 1]);
            }
            let hours = calendar.hours(b.day[i]);
            let length = if calendar.trades(b.day[i]) { (hours.end - hours.start + step - 1) / step } else { 0 };
            start = hours.start;
            slots = vec![None; length.max(0) as usize];
        }
        let slot = (b.minute[i] - start) / step;
        let on_grid = b.on_minute[i] && b.minute[i] >= start && slot < slots.len() as i64 && (b.minute[i] - start) % step == 0;
        let range = slots.get(..first);
        let trigger = if opening.is_some() { range.and_then(peak) } else { previous };
        let volume_ok = !confirmed_volume
            || range
                .and_then(|r| r.iter().map(|s| s.map(|(_, v)| v)).collect::<Option<Vec<_>>>())
                .is_some_and(|v| b.v[i] > 1.5 * py_mean(&v));
        out[i] = on_grid && calendar.session(b.t[i] as f64).open && trigger.is_some_and(|level| b.c[i] > level) && volume_ok;
        if on_grid {
            slots[slot as usize] = Some((b.h[i], b.v[i]));
        }
    }
    out
}

/// The close clears 20 sessions of highs on 1.5 times their volume, in a liquid stock above its 50-session average.
fn volume_breakout(b: &Bars, min_turnover: f64) -> Vec<bool> {
    let trend = ema(&b.c, 50);
    let breaks = |i: usize| {
        let past = i - 20..i;
        let turnover: Vec<f64> = past.clone().map(|k| b.v[k] * b.c[k]).collect();
        b.c[i] > trend[i]
            && b.c[i] > highest(&b.h[past.clone()])
            && b.v[i] >= 1.5 * py_mean(&b.v[past])
            && py_mean(&turnover) >= min_turnover
    };
    (0..b.len()).map(|i| i >= 50 && breaks(i)).collect()
}

/// Every rule for this bar size in the Lab's order. The request adds rules that only Python knows and names the
/// ones to leave out.
fn rules_for(request: &Request, b: &Bars, step: i64) -> Result<Vec<Rule>> {
    let (body, calendar) = (&request.body, &request.calendar);
    let mut found = rules::classic(b);
    let missing: Vec<&str> = body["missing"].as_array().into_iter().flatten().filter_map(Value::as_str).collect();
    found.extend(rules::extra(b).into_iter().filter(|(key, ..)| !missing.contains(key)));
    if step == 5 || step == 15 {
        let range = |opening, volume| above_range(b, step, opening, volume, calendar);
        found.push(("orb15", "Opening range 15m", range(Some(15), false)));
        found.push(("orb30", "Opening range 30m", range(Some(30), false)));
        found.push(("pdh", "Previous day high", range(None, false)));
        found.push(("orb30_volume", "Opening range 30m with volume", range(Some(30), true)));
        found.extend(rules_india::intraday(b, step));
    }
    if step == 15 {
        found.extend(rules_india::research_intraday(b, calendar.mis_flat));
        found.extend(rules_popular::intraday(b, calendar.mis_flat));
    }
    if step == DAY {
        let min_turnover = body["scanner"]["min_turnover"].as_f64().ok_or_else(|| Error("Scanner has no min_turnover".into()))?;
        let context = Context::parse(&body["context"])?;
        found.push(("nse_volume_channel", "NSE 20-session volume breakout", volume_breakout(b, min_turnover)));
        found.extend(rules_india::daily(b, &context));
        found.extend(rules_india::research_daily(b, &context, calendar)?);
        found.extend(rules_popular::daily(b));
    }
    let mut out: Vec<Rule> =
        found.into_iter().map(|(key, name, long)| Rule { key: key.into(), name: name.into(), long }).collect();
    for rule in body["own_rules"].as_array().into_iter().flatten() {
        let (Some(key), Some(name), Some(long)) = (rule[0].as_str(), rule[1].as_str(), rule[2].as_array()) else {
            return Err(Error("An added rule is damaged".into()));
        };
        let long: Vec<bool> = long.iter().map(|x| x.as_i64().is_some_and(|x| x > 0)).collect();
        if long.len() != b.len() {
            return Err(Error(format!("Rule {key} does not cover every bar")));
        }
        let rule = Rule { key: key.into(), name: name.into(), long };
        match out.iter_mut().find(|r| r.key == rule.key) {
            Some(known) => *known = rule,
            None => out.push(rule),
        }
    }
    Ok(out)
}

fn bars_and_step(request: &Request) -> Result<(Bars, i64)> {
    let step = request.body["step"].as_i64().filter(|s| *s > 0).ok_or_else(|| Error("Request has no bar size".into()))?;
    Ok((Bars::parse(&request.body["bars"])?, step))
}

pub fn signals(request: &Request) -> Result<Value> {
    let (bars, step) = bars_and_step(request)?;
    let listed = |r: Rule| json!([r.key, r.name, r.long.into_iter().map(u8::from).collect::<Vec<_>>()]);
    Ok(rules_for(request, &bars, step)?.into_iter().map(listed).collect())
}

/// One rule's results, before the gate that compares it with all the others.
struct Tested {
    row: Value,
    oos_return: f64,
    daily: Vec<f64>,
    sample: Vec<f64>,
    /// Signal bar and exit bar of every trade.
    spans: Vec<(usize, usize)>,
}

struct Lab<'a> {
    bars: &'a Bars,
    usual: Vec<Option<Outcome>>,
    /// The same trades at twice the slippage.
    stressed: Vec<Option<Outcome>>,
    /// ln(1 + net) of `usual`.
    growth: Vec<f64>,
    split: usize,
    bars_per_year: f64,
}

impl Lab<'_> {
    /// Share of circular shifts of the signals that do at least as well. It keeps the spacing between entries and
    /// trades every shifted signal with its own bracket, overlap and charges.
    fn timing_p(&self, signals: &[usize], observed: f64) -> f64 {
        let (n, split) = (self.bars.len(), self.split);
        let window = n - split;
        let mut shifted = Vec::with_capacity(signals.len());
        let as_good = |shift: &usize| {
            shifted.clear();
            shifted.extend(signals.iter().map(|i| (i - split + shift) % window + split));
            shifted.sort_unstable();
            py_sum(taken(shifted.iter().copied(), &self.usual, n).map(|(i, _)| self.growth[i])) >= observed - 1e-12
        };
        (0..window).filter(as_good).count() as f64 / window as f64
    }

    fn test(&self, rule: &Rule) -> Tested {
        let (n, split) = (self.bars.len(), self.split);
        let entries: Vec<usize> = (WARM_UP..n).filter(|i| rule.long[*i] && !rule.long[i - 1]).collect();
        let (early, late) = entries.split_at(entries.partition_point(|i| *i < split));
        let inside: Vec<_> = taken(early.iter().copied(), &self.usual, split).collect();
        let outside: Vec<_> = taken(late.iter().copied(), &self.usual, n).collect();
        let all: Vec<_> = inside.iter().chain(&outside).copied().collect();
        // Mark open positions at each close until the bracket exit.
        let mut daily = vec![0.0; n];
        for (i, trade) in &all {
            let mut before = 1.0;
            for j in i + 1..=trade.exit_bar {
                let value =
                    if j == trade.exit_bar { 1.0 + trade.net } else { self.bars.c[j] * trade.quantity as f64 / trade.paid };
                daily[j] = value / before - 1.0;
                before = value;
            }
        }
        let daily = daily.split_off(WARM_UP);
        let sample: Vec<f64> = outside.iter().map(|(_, t)| t.net).collect();
        let observed = sum(&sample.iter().map(|r| r.ln_1p()).collect::<Vec<_>>());
        let p = (!sample.is_empty()).then(|| self.timing_p(late, observed));

        let (mut equity, mut peak, mut drawdown) = (1.0, 1.0f64, 0.0f64);
        for r in &daily {
            equity *= 1.0 + r;
            peak = peak.max(equity);
            drawdown = drawdown.min(equity / peak - 1.0);
        }
        let size = daily.len() as f64;
        let (average, sd) = (mean(&daily), std(&daily, 0));
        let downside = mean(&daily.iter().map(|r| r.min(0.0) * r.min(0.0)).collect::<Vec<_>>()).sqrt();
        let cagr = (equity.ln() / (size / self.bars_per_year)).exp_m1();
        let yearly = self.bars_per_year.sqrt();
        let ratio = |a: f64, b: f64| (b != 0.0).then(|| a / b);
        let nets: Vec<f64> = all.iter().map(|(_, t)| t.net).collect();
        let count = nets.len() as f64;
        let gains = py_sum(nets.iter().map(|r| r.max(0.0)));
        let losses = -py_sum(nets.iter().map(|r| r.min(0.0)));
        let compound = |nets: &mut dyn Iterator<Item = f64>| nets.fold(1.0, |total, r| total * (1.0 + r)) - 1.0;
        let oos_return = observed.exp_m1();
        let row = json!({
            "key": rule.key, "name": rule.name, "net": equity - 1.0, "cagr": cagr, "drawdown": drawdown,
            "sharpe": ratio(average, sd).map(|r| r * yearly), "sortino": ratio(average, downside).map(|r| r * yearly),
            "calmar": ratio(cagr, drawdown.abs()),
            "exposure": all.iter().map(|(i, t)| t.exit_bar - i).sum::<usize>() as f64 / size,
            "trades": nets.len(), "win_rate": ratio(nets.iter().filter(|r| **r > 0.0).count() as f64, count),
            "profit_factor": ratio(gains, losses), "in_sample": compound(&mut inside.iter().map(|(_, t)| t.net)),
            "oos": oos_return, "oos_trades": sample.len(),
            "stress_oos": compound(&mut taken(late.iter().copied(), &self.stressed, n).map(|(_, t)| t.net)),
            "expectancy": (!sample.is_empty()).then(|| mean(&sample)), "p": p,
            "charges": py_sum(all.iter().map(|(_, t)| t.fees)), "slippage": py_sum(all.iter().map(|(_, t)| t.slippage)),
        });
        Tested { row, oos_return, daily, sample, spans: all.iter().map(|(i, t)| (*i, t.exit_bar)).collect() }
    }
}

pub fn run(request: &Request) -> Result<Value> {
    let body = &request.body;
    let (bars, step) = bars_and_step(request)?;
    let n = bars.len();
    if n < 400 {
        return Err(Error(format!("Need 400 closed bars. Available: {n}")));
    }
    let product = match body["product"].as_str() {
        Some("CNC") => Product::Delivery,
        Some("MIS") => Product::Intraday,
        other => return Err(Error(format!("Unknown product {other:?}"))),
    };
    let execution = Execution::parse(body)?;
    let rules = rules_for(request, &bars, step)?;
    let market = Market::new(&bars, step, product, &execution, &request.calendar);
    let (usual, stressed) = thread::scope(|scope| {
        let stressed = scope.spawn(|| market.opportunities(BUDGET, 2.0));
        (market.opportunities(BUDGET, 1.0), stressed.join())
    });
    let lab = Lab {
        bars: &bars,
        growth: usual.iter().map(|o| o.as_ref().map_or(0.0, |o| o.net.ln_1p())).collect(),
        usual,
        stressed: stressed.map_err(|panic| Error(crate::reason(&*panic)))?,
        split: WARM_UP + (0.7 * (n - WARM_UP) as f64) as usize,
        bars_per_year: body["bars_per_year"].as_f64().ok_or_else(|| Error("Request has no bars_per_year".into()))?,
    };
    let mut tested = parallel(&rules, || Ok(()), |(), rule| Ok(lab.test(rule)))?;

    let mut label_end: Vec<usize> = (0..n - WARM_UP).collect();
    for (signal, exit) in tested.iter().flat_map(|t| &t.spans) {
        let end = &mut label_end[signal - WARM_UP];
        *end = (*end).max(exit - WARM_UP);
    }
    let columns: Vec<Vec<f64>> = tested.iter_mut().map(|t| std::mem::take(&mut t.daily)).collect();
    let (pbo, splits) = validation::overfitting(&columns, &label_end)?;

    let usable = tested.iter().map(|t| &t.sample).filter(|s| s.len() > 3 && std(s, 0) > 1e-12);
    let sharpes: Vec<f64> = usable.map(|s| mean(s) / std(s, 1)).collect();
    let variance = (sharpes.len() > 1).then(|| var(&sharpes, 1));
    let missing = body["missing"].as_array().map_or(0, Vec::len);
    let candidates = tested.len() + missing;
    // The unshifted path is always counted, so p < .05/N needs more than 20*N shifts.
    let (available, required) = (n - lab.split, 20 * candidates + 1);
    let trials = candidates.max(body["dsr_trials"].as_u64().unwrap_or(0) as usize);
    let unverified = body["unverified"].as_str();
    let mut promoted = Vec::new();
    for t in &mut tested {
        let luck = validation::deflated_sharpe_p(&t.sample, trials, variance);
        let p = t.row["p"].as_f64();
        let checks = [
            (unverified.is_some(), unverified.unwrap_or_default()),
            (missing > 0, "Candidate library incomplete"),
            (t.sample.len() < 100, "Fewer than 100 OOS trades"),
            (luck >= 0.05, "DSR p ≥ 0.05"),
            (pbo.is_none_or(|p| p >= 0.3), "PBO ≥ 0.30"),
            (t.row["expectancy"].as_f64().unwrap_or(0.0) <= 0.0, "Nonpositive net expectancy"),
            (t.row["stress_oos"].as_f64().is_some_and(|r| r <= 0.0), "Nonpositive OOS return at 2× slippage"),
            (available < required, "Insufficient timing shifts"),
            (p.is_none_or(|p| p >= 0.05 / candidates as f64), "Random timing gate"),
        ];
        let reasons: Vec<&str> = checks.iter().filter(|(failed, _)| *failed).map(|(_, reason)| *reason).collect();
        if reasons.is_empty() {
            promoted.push(t.row["key"].clone());
        }
        t.row["dsr_p"] = luck.into();
        t.row["reasons"] = reasons.into();
    }
    tested.sort_by(|a, b| b.oos_return.partial_cmp(&a.oos_return).unwrap_or(Ordering::Equal));
    let rows: Vec<Value> = tested.into_iter().map(|t| t.row).collect();
    Ok(json!({"rows": rows, "pbo": pbo, "splits": splits, "promoted": promoted,
              "timing": {"available": available, "required": required, "minimum_p": 1.0 / available as f64}}))
}
