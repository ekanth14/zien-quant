//! Has a sharp rise reached its top (`peakwatch.py`)? It only informs.
use rusqlite::params;
use serde_json::{Map, Value, json};

use crate::bars::readonly;
use crate::clock::{at, ist, parse_day};
use crate::ledger::{num, object};
use crate::stats::py_sum;
use crate::{Error, Request, Result, parallel};

const END: i64 = 930;
const PAUSE: i64 = 60 * 60;

/// (time, price, day's volume, day's high, day's low)
type Sample = (f64, Option<f64>, Option<f64>, Option<f64>, Option<f64>);

struct Bar {
    t: i64,
    high: f64,
    low: f64,
    close: f64,
    volume: f64,
}

struct Rule {
    rise: f64,
    hour: usize,
    back: f64,
    late: f64,
    wait: i64,
    fade: Option<f64>,
    average: bool,
    bounce: Option<f64>,
    from: i64,
    until: i64,
}

impl Rule {
    fn parse(value: &Value) -> Result<Self> {
        let row = object(value)?;
        let f = |key: &str| Ok::<_, Error>(num(row, key)?.f());
        Ok(Self {
            rise: f("rise")?,
            hour: f("hour")? as usize,
            back: f("back")?,
            late: f("late")?,
            wait: f("wait")? as i64,
            fade: value["fade"].as_f64(),
            average: value["average"] == json!(true),
            bounce: value["bounce"].as_f64(),
            from: f("from")? as i64,
            until: f("until")? as i64,
        })
    }
}

#[derive(Clone)]
struct Call {
    t: i64,
    price: f64,
    top: f64,
    half: f64,
    back: f64,
    outcome: Option<&'static str>,
    ended: Option<i64>,
}

impl Call {
    fn json(&self) -> Value {
        json!({"t": self.t, "price": self.price, "top": self.top, "half": self.half, "back": self.back, "outcome": self.outcome,
               "ended": self.ended})
    }
}

struct Spike {
    start: i64,
    base: f64,
    base_t: i64,
    top: f64,
    top_t: i64,
    state: &'static str,
    calls: Vec<Call>,
    t: i64,
    price: f64,
    back: f64,
    since: i64,
    fade: Option<f64>,
    first: usize,
    peak: usize,
}

fn minute(t: i64) -> i64 {
    (ist(t as f64).1 / 60.0) as i64
}

/// Python's `max(a, b)`: the first unless the second is larger.
fn larger(a: f64, b: f64) -> f64 {
    if b > a { b } else { a }
}

fn smaller(a: f64, b: f64) -> f64 {
    if b < a { b } else { a }
}

fn minutes(samples: &[Sample]) -> Vec<Bar> {
    let mut bars: Vec<Bar> = Vec::new();
    let (mut volume_was, mut high_was, mut low_was): (Option<f64>, Option<f64>, Option<f64>) = (None, None, None);
    for &(t, price, volume, high, low) in samples {
        let Some(price) = price.filter(|p| *p > 0.0) else { continue };
        let (high, low) = (high.filter(|x| *x != 0.0), low.filter(|x| *x != 0.0));
        let start = (t / 60.0).floor() as i64 * 60;
        let traded = volume.zip(volume_was).map_or(0.0, |(now, was)| larger(0.0, now - was));
        let top = high.zip(high_was).filter(|(now, was)| now > was && *now > price).map_or(price, |x| x.0);
        let bottom = low.zip(low_was).filter(|(now, was)| now < was && *now < price).map_or(price, |x| x.0);
        match bars.last_mut().filter(|b| b.t == start) {
            Some(b) => {
                (b.high, b.low, b.close) = (larger(b.high, top), smaller(b.low, bottom), price);
                b.volume += traded;
            }
            None => bars.push(Bar { t: start, high: top, low: bottom, close: price, volume: traded }),
        }
        (volume_was, high_was, low_was) = (volume.or(volume_was), high.or(high_was), low.or(low_was));
    }
    bars
}

/// The first bar with the highest high.
fn highest(bars: &[Bar], range: std::ops::RangeInclusive<usize>) -> usize {
    range.reduce(|best, i| if bars[i].high > bars[best].high { i } else { best }).unwrap_or_default()
}

/// How far the price rose again after its lowest point since the top.
fn bounced(after: &[Bar]) -> f64 {
    if after.len() < 3 {
        return 0.0;
    }
    let lowest = (1..after.len()).fold(0, |best, i| if after[i].low < after[best].low { i } else { best });
    let highest = after[lowest + 1..].iter().map(|b| b.high).reduce(f64::max);
    highest.map_or(0.0, |high| high - after[lowest].low)
}

/// Every spike of a day with its calls, judged minute by minute with what was known at each close.
fn spikes(bars: &[Bar], rule: &Rule) -> Vec<Spike> {
    let five: Vec<f64> = (0..bars.len()).map(|i| py_sum(bars[i.saturating_sub(4)..=i].iter().map(|b| b.volume))).collect();
    let (mut found, mut active): (Vec<Spike>, bool) = (Vec::new(), false);
    let (mut value, mut volume) = (0.0, 0.0);
    for (i, bar) in bars.iter().enumerate() {
        value += (bar.high + bar.low + bar.close) / 3.0 * bar.volume;
        volume += bar.volume;
        let (clock, average) = (minute(bar.t), if volume > 0.0 { value / volume } else { bar.close });
        if !active {
            if !(rule.from..rule.until).contains(&clock) {
                continue;
            }
            // the last minute at the lowest price
            let hour = i.saturating_sub(rule.hour)..=i;
            let first = hour.reduce(|best, j| if bars[j].low <= bars[best].low { j } else { best }).unwrap_or(i);
            let base = bars[first].low;
            if bar.close >= base * (1.0 + rule.rise) {
                let peak = highest(bars, first..=i);
                let (top, top_t, base_t) = (bars[peak].high, bars[peak].t, bars[first].t);
                let (calls, state, price) = (Vec::new(), "rising", bar.close);
                found.push(Spike {
                    start: bar.t,
                    base,
                    base_t,
                    top,
                    top_t,
                    state,
                    calls,
                    t: bar.t,
                    price,
                    back: 0.0,
                    since: 0,
                    fade: None,
                    first,
                    peak,
                });
                active = true;
            }
            continue;
        }
        let Some(now) = found.last_mut() else { continue };
        if bar.high > now.top {
            if let Some(call) = now.calls.last_mut().filter(|c| c.outcome.is_none()) {
                (call.outcome, call.ended) = (Some("new high"), Some(bar.t));
            }
            (now.top, now.top_t, now.state, now.peak) = (bar.high, bar.t, "rising", i);
        }
        let rise = now.top - now.base;
        let back = (now.top - bar.close) / rise;
        if let Some(call) = now.calls.last_mut().filter(|c| c.outcome.is_none() && bar.close <= now.base + 0.5 * rise) {
            (call.outcome, call.ended) = (Some("held"), Some(bar.t));
            now.state = "held";
        }
        let busiest = five[now.first..=now.peak].iter().copied().fold(f64::MIN, larger);
        let fade = (busiest > 0.0).then(|| five[i] / busiest);
        let since = (bar.t - now.top_t) / 60;
        (now.t, now.price, now.back, now.since, now.fade) = (bar.t, bar.close, back, since, fade);
        if bar.close <= now.base || clock >= END {
            now.state = if bar.close <= now.base { "back at the start" } else { "session over" };
            active = false;
            continue;
        }
        let bounce = bounced(&bars[now.peak + 1..=i]) / rise;
        if now.state == "rising"
            && clock < rule.until
            && (rule.back..rule.late).contains(&back)
            && since >= rule.wait
            && rule.fade.is_none_or(|most| fade.is_some_and(|f| f <= most))
            && (!rule.average || bar.close < average)
            && rule.bounce.is_none_or(|least| bounce >= least)
        {
            let half = now.base + 0.5 * rise;
            now.calls.push(Call { t: bar.t, price: bar.close, top: now.top, half, back, outcome: None, ended: None });
            now.state = "called";
        }
    }
    found
}

fn card(bars: &[Bar], early: &Rule, strict: &Rule) -> Option<Value> {
    let (early, strict) = (spikes(bars, early), spikes(bars, strict));
    let now = early.last()?;
    let confirmed = strict.iter().find(|s| s.start == now.start).and_then(|s| s.calls.last());
    let calls = [now.calls.last(), confirmed];
    let open = confirmed.is_some_and(|c| c.outcome.is_none());
    let state = if open && ["rising", "called", "held"].contains(&now.state) { "confirmed" } else { now.state };
    let newest = calls.iter().flatten().map(|c| c.t).fold(now.top_t, i64::max);
    let resting = ["rising", "called", "confirmed"].contains(&state) && now.t - newest >= PAUSE;
    let dip = calls
        .iter()
        .flatten()
        .find(|c| c.outcome != Some("new high"))
        .map(|c| json!({"from": c.price, "to": now.base + 0.4 * (now.top - now.base), "line": now.base * 0.998}));
    let count = |found: &[Spike]| found.iter().map(|s| s.calls.len()).sum::<usize>();
    let wrong = early.iter().flat_map(|s| &s.calls).filter(|c| c.outcome == Some("new high")).count();
    Some(json!({"start": now.start, "base": now.base, "base_t": now.base_t, "top": now.top, "top_t": now.top_t, "t": now.t,
                "price": now.price, "back": now.back, "since": now.since, "fade": now.fade, "state": state,
                "early": calls[0].map(Call::json), "strict": calls[1].map(Call::json), "paused": resting.then_some(newest + PAUSE),
                "dip": dip, "spikes": early.len(), "calls": count(&early), "wrong": wrong, "confirmed": count(&strict)}))
}

/// The latest spike of each wanted share on one day.
pub fn cards(request: &Request) -> Result<Value> {
    let path = request.runtime.join("india").join("radar_ticks.db");
    let mut out = Map::new();
    if !path.exists() {
        return Ok(out.into());
    }
    let day = parse_day(request.body["day"].as_str().ok_or_else(|| Error("Request has no day".into()))?)?;
    let (from, to) = (at(day, 0) as f64, at(day + 1, 0) as f64);
    let (early, strict) = (Rule::parse(&request.body["early"])?, Rule::parse(&request.body["strict"])?);
    let symbols: Vec<&str> = request.body["symbols"].as_array().into_iter().flatten().filter_map(Value::as_str).collect();
    let open = || readonly(&path);
    let found = parallel(&symbols, open, |db, symbol| {
        let mut read =
            db.prepare_cached("SELECT t,price,volume,high,low FROM ticks WHERE symbol=? AND t>=? AND t<? ORDER BY t")?;
        let rows = read.query_map(params![symbol, from, to], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?)))?;
        Ok(card(&minutes(&rows.collect::<rusqlite::Result<Vec<Sample>>>()?), &early, &strict))
    })?;
    for (symbol, card) in symbols.iter().zip(found) {
        if let Some(card) = card {
            out.insert((*symbol).to_owned(), card);
        }
    }
    Ok(out.into())
}
