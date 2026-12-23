//! Unusual buying and selling on 15-minute bars (`radar.py`). It only informs.
use serde_json::{Value, json};
use std::collections::{BTreeSet, HashMap};

use crate::bars::{Archive, actions_for, readonly};
use crate::clock::{at, day_of, iso};
use crate::ledger::{num, object};
use crate::listing::{Row, state};
use crate::stats::{median, py_sum};
use crate::{Error, Request, Result, parallel};

const BAR: i64 = 900;
const LOAD: i64 = 1750;
const SLOTS: std::ops::RangeInclusive<i64> = 9 * 60 + 15..=15 * 60 + 15;
const AFTER: [usize; 3] = [1, 2, 4];
const LEAST: usize = 100;

/// (time, open, close, volume, high)
type Price = (i64, f64, f64, f64, f64);

struct Tier {
    name: &'static str,
    price: f64,
    unusual: f64,
    volume: f64,
}

struct Rules {
    least_sessions: usize,
    most_sessions: usize,
    least_spread: f64,
    tiers: [Tier; 2],
}

struct Alert<'a> {
    symbol: &'a str,
    t: i64,
    up: bool,
    tier: &'static str,
    price: f64,
    change: f64,
    unusual: f64,
    volume: f64,
    after: [Option<f64>; 3],
    lift: f64,
    reach: Option<f64>,
    further: Value,
}

fn slot(t: i64) -> i64 {
    (t - at(day_of(t), 0)) / 60
}

/// In hundredths of a percent.
fn points(from: f64, to: f64) -> f64 {
    1e4 * (to / from).ln()
}

/// Every bar of one stock that stands out, judged by earlier sessions only.
fn alerts<'a>(symbol: &'a str, rows: &[Price], market: &HashMap<i64, f64>, rules: &Rules) -> Vec<Alert<'a>> {
    let mut before: HashMap<i64, Vec<(f64, f64)>> = HashMap::new();
    let mut found = Vec::new();
    for (i, &(t, open, close, volume, high)) in rows.iter().enumerate() {
        let Some(whole) = market.get(&t) else { continue };
        let change = points(open, close) - whole;
        let earlier = before.entry(slot(t)).or_default();
        let past = &earlier[earlier.len().saturating_sub(rules.most_sessions)..];
        if past.len() >= rules.least_sessions {
            let centre = median(&past.iter().map(|p| p.0).collect::<Vec<_>>());
            let spread = 1.4826 * median(&past.iter().map(|p| (p.0 - centre).abs()).collect::<Vec<_>>());
            let up = change > 0.0;
            let sign = if up { 1.0 } else { -1.0 };
            let unusual = sign * ((change - centre) / rules.least_spread.max(spread));
            let times = volume / median(&past.iter().map(|p| p.1).collect::<Vec<_>>());
            let fits = |x: &&Tier| change.abs() >= x.price && unusual >= x.unusual && times >= x.volume;
            if let Some(tier) = rules.tiers.iter().find(fits).filter(|_| sign * (close - open) > 0.0) {
                let after = AFTER.map(|k| {
                    let later = rows.get(i + k).filter(|r| r.0 - t == k as i64 * BAR && day_of(r.0) == day_of(t))?;
                    let moves = rows[i + 1..=i + k].iter().map(|r| market.get(&r.0).copied().unwrap_or(0.0));
                    Some(points(close, later.2) - py_sum(moves))
                });
                let highest = || rows[i + 1..=i + AFTER[2]].iter().map(|r| r.4).fold(f64::MIN, f64::max);
                let (lift, reach) = (high / open - 1.0, after[2].map(|_| highest() / close - 1.0));
                let (tier, price, further) = (tier.name, close, Value::Null);
                found.push(Alert { symbol, t, up, tier, price, change, unusual, volume: times, after, lift, reach, further });
            }
        }
        earlier.push((change, volume));
    }
    found
}

/// How far the price may still go within the hour after today's big buying alerts, from the reach of earlier ones measured against
/// their own rise.
fn estimate(found: &mut [&mut Alert], today: i64) {
    let mut seen = BTreeSet::new();
    let first = found.iter().filter(|a| a.up && a.tier == "big" && seen.insert((a.symbol, day_of(a.t))));
    let earlier = first.filter(|a| day_of(a.t) < today && a.lift > 0.0);
    let mut ratios: Vec<f64> = earlier.filter_map(|a| Some(a.reach? / a.lift)).collect();
    ratios.sort_by(f64::total_cmp);
    let share = |least: f64| ratios.iter().filter(|r| **r >= least).count() as f64 / ratios.len() as f64;
    let point = |p: f64| {
        let at = p * (ratios.len() - 1) as f64;
        let low = at as usize;
        ratios[low] + (at - low as f64) * (ratios[(low + 1).min(ratios.len() - 1)] - ratios[low])
    };
    let mut again = BTreeSet::new();
    for a in found.iter_mut().filter(|a| a.up && a.tier == "big" && day_of(a.t) == today) {
        if ratios.len() >= LEAST && a.lift > 0.0 && slot(a.t) <= 14 * 60 + 15 {
            a.further = json!({"count": ratios.len(), "low": a.lift * point(0.25), "middle": a.lift * point(0.5),
                               "high": a.lift * point(0.75), "top": a.lift * point(0.9), "one": share(0.01 / a.lift),
                               "two": share(0.02 / a.lift), "again": again.contains(a.symbol)});
        }
        again.insert(a.symbol);
    }
}

fn outcome(past: &[&Alert], up: bool, tier: &str) -> Value {
    let group: Vec<_> = past.iter().filter(|a| a.up == up && (tier == "all" || a.tier == tier)).collect();
    let after = |k: usize| {
        let moves: Vec<f64> = group.iter().filter_map(|a| a.after[k]).collect();
        let rose = moves.iter().filter(|x| **x > 0.0).count();
        let known = !moves.is_empty();
        json!({"minutes": 15 * AFTER[k], "count": moves.len(), "median": known.then(|| median(&moves)),
               "rose": known.then(|| rose as f64 / moves.len() as f64)})
    };
    json!({"side": if up { "buying" } else { "selling" }, "tier": tier, "alerts": group.len(),
           "after": (0..AFTER.len()).map(after).collect::<Vec<_>>()})
}

fn prices(request: &Request, live: &Row, members: &[&str]) -> Result<Vec<Vec<Price>>> {
    let path = request.candles();
    if !path.exists() {
        return Ok(vec![Vec::new(); members.len()]);
    }
    let actions = state(&request.runtime, "corporate_actions.json")?;
    let open = || Ok(Archive { db: readonly(&path)?, now: request.now, calendar: &request.calendar });
    parallel(members, open, |archive, symbol| {
        let bars = archive.candles(symbol, "15m", &actions_for(&actions, symbol)?, LOAD)?;
        let kept = bars.iter().filter(|b| SLOTS.contains(&slot(b.t)) && b.v > 0.0);
        let mut rows: Vec<Price> = kept.map(|b| (b.t, b.o, b.c, b.v, b.h)).collect();
        let archived = rows.len();
        for bar in live.get(*symbol).filter(|_| archived > 0).and_then(Value::as_array).into_iter().flatten() {
            let read = || {
                let (open, close) = (bar[1].as_f64()?, bar[2].as_f64()?);
                Some((bar[0].as_i64()?, open, close, bar[3].as_f64()?, bar[4].as_f64().unwrap_or(open.max(close))))
            };
            let bar = read().ok_or_else(|| Error("Unreadable live bar".into()))?;
            if rows[..archived].binary_search_by_key(&bar.0, |r| r.0).is_err() {
                rows.push(bar);
            }
        }
        rows.sort_by_key(|r| r.0);
        Ok(rows)
    })
}

pub fn scan(request: &Request) -> Result<Value> {
    let cfg = object(&request.body["rules"])?;
    let f = |key: &str| Ok::<_, Error>(num(cfg, key)?.f());
    let tier = |name: &'static str| {
        let row = object(cfg.get(name).unwrap_or(&Value::Null))?;
        Ok::<_, Error>(Tier {
            name,
            price: num(row, "move")?.f(),
            unusual: num(row, "unusual")?.f(),
            volume: num(row, "volume")?.f(),
        })
    };
    let rules = Rules {
        least_sessions: f("least_sessions")? as usize,
        most_sessions: f("most_sessions")? as usize,
        least_spread: f("least_spread")?,
        tiers: [tier("big")?, tier("watch")?],
    };
    let universe = state(&request.runtime, "universe.json")?;
    let listed = universe.get("symbols").and_then(Value::as_array).into_iter().flatten();
    let members: Vec<&str> = listed.filter_map(|r| r["symbol"].as_str()).collect();
    let bars = prices(request, object(&request.body["live"])?, &members)?;

    let mut moves: HashMap<i64, Vec<f64>> = HashMap::new();
    for &(t, open, close, ..) in bars.iter().flatten() {
        moves.entry(t).or_default().push(points(open, close));
    }
    let least = f("min_stocks")? as usize;
    let market: HashMap<i64, f64> = moves.iter().filter(|(_, m)| m.len() >= least).map(|(t, m)| (*t, median(m))).collect();
    let stocks: Vec<(&str, Vec<Price>)> = members.into_iter().zip(bars).filter(|(_, rows)| !rows.is_empty()).collect();
    let mut found = parallel(&stocks, || Ok(()), |(), (symbol, rows)| Ok(alerts(symbol, rows, &market, &rules)))?;

    let newest = market.keys().max().copied();
    let today = newest.map(day_of);
    if let Some(today) = today {
        estimate(&mut found.iter_mut().flatten().collect::<Vec<_>>(), today);
    }
    let (mut shown, mut past): (Vec<&Alert>, Vec<&Alert>) = (Vec::new(), Vec::new());
    for alert in found.iter().flatten() {
        if Some(day_of(alert.t)) == today { shown.push(alert) } else { past.push(alert) }
    }
    shown.sort_by(|a, b| b.t.cmp(&a.t).then(b.unusual.total_cmp(&a.unusual)));
    let shown: Vec<Value> = shown
        .iter()
        .map(|a| {
            json!({"symbol": a.symbol, "t": a.t, "day": iso(day_of(a.t)), "side": if a.up { "buying" } else { "selling" },
                   "tier": a.tier, "price": a.price, "move": a.change, "unusual": a.unusual, "volume": a.volume, "after": a.after,
                   "lift": a.lift, "reach": a.reach, "further": a.further})
        })
        .collect();
    let days: BTreeSet<i64> = past.iter().map(|a| day_of(a.t)).collect();
    let history: Vec<Value> = [(true, "big"), (true, "all"), (false, "big"), (false, "all")]
        .iter()
        .map(|(up, tier)| outcome(&past, *up, tier))
        .collect();
    Ok(json!({"day": today.map(iso), "newest": newest, "stocks": stocks.len(), "alerts": shown, "sessions": days.len(),
              "from": days.first().map(|d| iso(*d)), "history": history}))
}
