//! Where the experiments put a trade's stop and target (`experiments.py`): a stop that follows the price, a target that moves up
//! for a strong riser, and a strong riser that rides on behind its highest price.
use serde_json::{Value, json};

use crate::indicators::{Bars, atr_wilder, ema, highest};
use crate::intraday::{f, grid, step};
use crate::ledger::{get, num, object, text};
use crate::listing::Row;
use crate::stats::{median, py_sum};
use crate::{Error, Request, Result};

struct Rules {
    atr: usize,
    trail_bars: usize,
    trail: f64,
    trail_after: f64,
    near: f64,
    raise: f64,
    bars_left: i64,
}

struct Trade {
    entry: f64,
    stop: f64,
    target: f64,
    intraday: bool,
}

/// The trade's first stop and target.
struct First {
    stop: f64,
    target: f64,
}

/// The average range after the last bar; `None` with too few bars or when nothing moved.
fn spread(bars: &Bars, rules: &Rules) -> Option<f64> {
    atr_wilder(bars, rules.atr).last().copied().filter(|x| *x > 0.0)
}

/// The high of the last five closed bars less 2.5 times the average range, once a bar has closed higher than the entry by the
/// trade's first risk.
fn trailed(entry: f64, first_stop: f64, bars: &Bars, opened: f64, rules: &Rules) -> Option<f64> {
    let since = bars.t.iter().position(|t| *t as f64 >= opened)?;
    let (closes, highs) = (&bars.c[since..], &bars.h[since..]);
    let risen = highest(closes) >= entry + rules.trail_after * (entry - first_stop);
    if closes.len() < rules.trail_bars || entry <= first_stop || !risen {
        return None;
    }
    let level = grid(highest(&highs[highs.len() - rules.trail_bars..]) - rules.trail * spread(bars, rules)?, false);
    (level < *closes.last()?).then_some(level)
}

/// The average range, when a position rises strongly towards its target.
fn strong(p: &Trade, bars: &Bars, rules: &Rules) -> Option<f64> {
    let n = bars.len();
    if n < 60 {
        return None;
    }
    let (last, close) = (n - 1, &bars.c);
    if !(p.entry < close[last] && close[last] < p.target) {
        return None;
    }
    let spread = spread(bars, rules).filter(|spread| p.target - close[last] <= rules.near * spread)?;
    let (fast, slow) = (ema(close, 9)[last], ema(close, 21)[last]);
    let today: Vec<usize> = (0..n).filter(|i| bars.day[*i] == bars.day[last]).collect();
    let volume = py_sum(today.iter().map(|i| bars.v[*i]));
    let worth = py_sum(today.iter().map(|i| (bars.h[*i] + bars.l[*i] + close[*i]) / 3.0 * bars.v[*i]));
    let way = py_sum(close[n - 11..].windows(2).map(|w| (w[1] - w[0]).abs()));
    let clock = |i: usize| (bars.minute[i], bars.on_minute[i]);
    let same: Vec<f64> = (0..last).filter(|i| clock(*i) == clock(last)).map(|i| bars.v[i]).collect();
    let same = &same[same.len().saturating_sub(20)..];
    let good = fast > slow
        && close[last] > highest(&bars.h[n - 21..last])
        && volume != 0.0
        && close[last] > worth / volume
        && way != 0.0
        && (close[last] - close[n - 11]) / way >= 0.5
        && same.len() >= 5
        && bars.v[last] >= 1.2 * median(same);
    good.then_some(spread)
}

/// Stop and target for a position that rises strongly towards its target.
fn raised(p: &Trade, first: &First, bars: &Bars, upper: f64, rules: &Rules) -> Option<(f64, f64)> {
    let (spread, last) = (strong(p, bars, rules)?, *bars.c.last()?);
    let most = first.target + 2.0 * (p.entry - first.stop);
    let target = grid((p.target + rules.raise * spread).min(most).min(upper - step(upper)), false);
    (target - p.target >= 0.25 * spread).then(|| (p.stop.max(grid(last - spread, false)), target))
}

/// Stop and target with which a strong riser starts to ride. An intraday trade needs an hour left for it.
fn ridden(p: &Trade, first: &First, bars: &Bars, upper: f64, flat: i64, rules: &Rules) -> Option<(f64, f64)> {
    let spread = strong(p, bars, rules)?;
    if p.intraday && bars.minute.last()? + 15 * (1 + rules.bars_left) > flat {
        return None;
    }
    let target = grid((first.target + 2.0 * (p.entry - first.stop)).min(upper - step(upper)), false);
    (target > p.target).then(|| (p.stop.max(grid(bars.c[bars.len() - 1] - spread, false)), target))
}

/// The stop of a riding position: 2.5 times the average range below the highest price since it started to ride.
fn followed(bars: &Bars, since: i64, rules: &Rules) -> Option<f64> {
    let start = bars.t.iter().position(|t| *t >= since)?;
    let level = grid(highest(&bars.h[start..]) - rules.trail * spread(bars, rules)?, false);
    (level < *bars.c.last()?).then_some(level)
}

/// The new levels of one open position after the last closed bar. Null when nothing moves.
pub fn levels(request: &Request) -> Result<Value> {
    let body = object(&request.body)?;
    let (at, was, cfg) = (object(get(body, "position")?)?, object(get(body, "first")?)?, object(get(body, "rules")?)?);
    let count = |row: &Row, key: &str| -> Result<usize> { Ok(f(row, key)? as usize) };
    let rules = Rules {
        atr: count(cfg, "atr")?,
        trail_bars: count(cfg, "trail_bars")?,
        trail: f(cfg, "trail")?,
        trail_after: f(cfg, "trail_after")?,
        near: f(cfg, "near")?,
        raise: f(cfg, "raise")?,
        bars_left: f(cfg, "bars_left")? as i64,
    };
    let intraday = text(at, "product")? == "MIS";
    let p = Trade { entry: f(at, "entry")?, stop: f(at, "stop")?, target: f(at, "target")?, intraday };
    let first = First { stop: f(was, "stop")?, target: f(was, "target")? };
    let chosen = get(body, "chosen")?.as_array().ok_or_else(|| Error("Request has no list of experiments".into()))?;
    let on = |name: &str| chosen.iter().any(|x| x == name);
    let overnight = get(body, "overnight")?.as_bool().unwrap_or(false);
    let (bars, upper) = (Bars::parse(get(body, "bars")?)?, f(body, "upper")?);
    let (mut stop, mut target, mut who, mut kept) = (p.stop, p.target, None, was.clone());
    if on("trail")
        && let Some(level) = trailed(p.entry, first.stop, &bars, f(body, "opened")?, &rules).filter(|x| *x > stop)
    {
        (stop, who) = (level, Some("trail"));
    }
    let riding = was.get("riding").and_then(Value::as_i64);
    let start = || ridden(&p, &first, &bars, upper, request.calendar.mis_flat, &rules);
    if let Some(since) = riding {
        if let Some(level) = followed(&bars, since, &rules).filter(|x| on("ride") && *x > stop) {
            (stop, who) = (level, Some("ride"));
        }
    } else if let Some(new) = (on("ride") && (intraday || overnight)).then(start).flatten() {
        (stop, target, who) = (stop.max(new.0), new.1, Some("ride"));
        kept.insert("riding".into(), json!(bars.t.last()));
    } else if on("raise_target")
        && !intraday
        && overnight
        && num(was, "raised")?.f() < 2.0
        && let Some(new) = raised(&p, &first, &bars, upper, &rules)
    {
        (stop, target, who) = (stop.max(new.0), new.1, Some("raise_target"));
        kept.insert("raised".into(), json!(num(was, "raised")?.f() as i64 + 1));
    }
    Ok(who.map_or(Value::Null, |who| json!({"stop": stop, "target": target, "who": who, "first": kept})))
}
