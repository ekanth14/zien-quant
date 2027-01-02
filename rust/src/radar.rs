//! Unusual buying and selling on 15-minute bars (`radar.py`). It only informs.
use rusqlite::OptionalExtension;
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

/// (time, open, close, volume, high, low)
type Price = (i64, f64, f64, f64, f64, f64);
/// (samples, lean, flow): what the order books of a quarter hour said (`peakwatch.book_facts`).
type Books = (i64, f64, f64);

struct Tier {
    name: &'static str,
    price: f64,
    unusual: f64,
    volume: f64,
}

/// From what on the order books back a move or speak against it.
struct Weight {
    lean: f64,
    with: f64,
    against: f64,
}

struct Rules {
    turn_bars: usize,
    turn_back: f64,
    book: Weight,
    least_sessions: usize,
    most_sessions: usize,
    least_spread: f64,
    tiers: [Tier; 2],
}

/// What became of an alert's move.
enum Turn {
    Watching,
    Stayed,
    WentOn(i64),
    Turned { t: i64, price: f64, back: f64, after: [Option<f64>; 3] },
}

impl Turn {
    fn json(&self) -> Value {
        match self {
            Turn::Watching => json!({"state": "watching"}),
            Turn::Stayed => json!({"state": "no turn"}),
            Turn::WentOn(t) => json!({"state": "went on", "t": t}),
            Turn::Turned { t, price, back, after } => {
                json!({"state": "turned", "t": t, "price": price, "back": back, "after": after})
            }
        }
    }
}

/// The order books of an alert's bar, both numbers positive when they back its move.
struct Backing {
    samples: i64,
    lean: f64,
    flow: f64,
    says: &'static str,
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
    turn: Turn,
    book: Option<Backing>,
}

fn slot(t: i64) -> i64 {
    (t - at(day_of(t), 0)) / 60
}

/// In hundredths of a percent.
fn points(from: f64, to: f64) -> f64 {
    1e4 * (to / from).ln()
}

/// The move of the price against the market, 15, 30 and 60 minutes after bar `i`. None beyond the day's end or a hole.
fn after(rows: &[Price], i: usize, market: &HashMap<i64, f64>) -> [Option<f64>; 3] {
    let (t, close) = (rows[i].0, rows[i].2);
    AFTER.map(|k| {
        let later = rows.get(i + k).filter(|r| r.0 - t == k as i64 * BAR && day_of(r.0) == day_of(t))?;
        let moves = rows[i + 1..=i + k].iter().map(|r| market.get(&r.0).copied().unwrap_or(0.0));
        Some(points(close, later.2) - py_sum(moves))
    })
}

/// Whether the move of bar `i` turned within the next bars of its day: a close back below the alert's close (for a rise) that gives
/// back at least 35 % of the bar, but not all of it, before any new high.
fn turn(rows: &[Price], i: usize, sign: f64, market: &HashMap<i64, f64>, rules: &Rules) -> Turn {
    let (t, open, close, ..) = rows[i];
    let extreme = |r: &Price| if sign > 0.0 { r.4 } else { r.5 };
    let top = extreme(&rows[i]);
    for j in i + 1..=i + rules.turn_bars {
        let Some(row) = rows.get(j) else {
            let over = rows.last().is_some_and(|r| slot(r.0) >= *SLOTS.end());
            return if over { Turn::Stayed } else { Turn::Watching };
        };
        if day_of(row.0) != day_of(t) {
            break;
        }
        if sign * (extreme(row) - top) > 0.0 {
            return Turn::WentOn(row.0);
        }
        let back = (top - row.2) / (top - open);
        if sign * (row.2 - close) < 0.0 && back >= rules.turn_back && sign * (row.2 - open) > 0.0 {
            return Turn::Turned { t: row.0, price: row.2, back, after: after(rows, j, market) };
        }
    }
    Turn::Stayed
}

fn backing(book: Books, sign: f64, weight: &Weight) -> Backing {
    let (samples, lean, flow) = (book.0, sign * book.1, sign * book.2);
    let backed = lean >= weight.lean || flow >= weight.with;
    let doubted = lean <= -weight.lean || flow <= -weight.against;
    let says = match (backed, doubted) {
        (true, false) => "with",
        (false, true) => "against",
        _ => "unclear",
    };
    Backing { samples, lean, flow, says }
}

/// Every bar of one stock that stands out, judged by earlier sessions only.
fn alerts<'a>(
    symbol: &'a str,
    rows: &[Price],
    market: &HashMap<i64, f64>,
    rules: &Rules,
    books: &HashMap<(String, i64), Books>,
) -> Vec<Alert<'a>> {
    let mut before: HashMap<i64, Vec<(f64, f64)>> = HashMap::new();
    let mut found = Vec::new();
    for (i, &(t, open, close, volume, high, _)) in rows.iter().enumerate() {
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
                let after = after(rows, i, market);
                let highest = || rows[i + 1..=i + AFTER[2]].iter().map(|r| r.4).fold(f64::MIN, f64::max);
                let (lift, reach) = (high / open - 1.0, after[2].map(|_| highest() / close - 1.0));
                let (tier, price, further) = (tier.name, close, Value::Null);
                let turn = turn(rows, i, sign, market, rules);
                let book = books.get(&(symbol.to_owned(), t)).map(|book| backing(*book, sign, &rules.book));
                let volume = times;
                found.push(Alert {
                    symbol,
                    t,
                    up,
                    tier,
                    price,
                    change,
                    unusual,
                    volume,
                    after,
                    lift,
                    reach,
                    further,
                    turn,
                    book,
                });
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

const fn side(up: bool) -> &'static str {
    if up { "buying" } else { "selling" }
}

/// How the prices went on after many bars.
fn then(group: &[&[Option<f64>; 3]]) -> Vec<Value> {
    let after = |k: usize| {
        let moves: Vec<f64> = group.iter().filter_map(|after| after[k]).collect();
        let rose = moves.iter().filter(|x| **x > 0.0).count();
        let known = !moves.is_empty();
        json!({"minutes": 15 * AFTER[k], "count": moves.len(), "median": known.then(|| median(&moves)),
               "rose": known.then(|| rose as f64 / moves.len() as f64)})
    };
    (0..AFTER.len()).map(after).collect()
}

fn outcome(past: &[&Alert], up: bool, tier: &str) -> Value {
    let group: Vec<_> = past.iter().filter(|a| a.up == up && (tier == "all" || a.tier == tier)).map(|a| &a.after).collect();
    json!({"side": side(up), "tier": tier, "alerts": group.len(), "after": then(&group)})
}

fn turned(past: &[&Alert], up: bool, tier: &str) -> Value {
    let group: Vec<_> = past.iter().filter(|a| a.up == up && (tier == "all" || a.tier == tier)).collect();
    let turns = group.iter().filter_map(|a| match &a.turn {
        Turn::Turned { after, .. } => Some(after),
        _ => None,
    });
    let turns: Vec<_> = turns.collect();
    json!({"side": side(up), "tier": tier, "alerts": group.len(), "turned": turns.len(), "after": then(&turns)})
}

fn backed(past: &[&Alert], up: bool, says: &str) -> Value {
    let fits = |a: &&&Alert| a.up == up && a.book.as_ref().is_some_and(|b| b.says == says);
    let group: Vec<_> = past.iter().filter(fits).map(|a| &a.after).collect();
    json!({"side": side(up), "says": says, "alerts": group.len(), "after": then(&group)})
}

/// What the order books said, by stock and quarter hour.
fn books(request: &Request) -> Result<HashMap<(String, i64), Books>> {
    let path = request.runtime.join("india").join("radar_ticks.db");
    if !path.exists() {
        return Ok(HashMap::new());
    }
    let db = readonly(&path)?;
    let made = "SELECT 1 FROM sqlite_master WHERE name='books'";
    if db.query_row(made, [], |_| Ok(())).optional()?.is_none() {
        return Ok(HashMap::new());
    }
    let mut read = db.prepare("SELECT symbol,t,samples,lean,flow FROM books")?;
    let rows = read.query_map([], |r| Ok(((r.get(0)?, r.get(1)?), (r.get(2)?, r.get(3)?, r.get(4)?))))?;
    Ok(rows.collect::<rusqlite::Result<_>>()?)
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
        let mut rows: Vec<Price> = kept.map(|b| (b.t, b.o, b.c, b.v, b.h, b.l)).collect();
        let archived = rows.len();
        for bar in live.get(*symbol).filter(|_| archived > 0).and_then(Value::as_array).into_iter().flatten() {
            let read = || {
                let (open, close) = (bar[1].as_f64()?, bar[2].as_f64()?);
                let (high, low) = (bar[4].as_f64().unwrap_or(open.max(close)), bar[5].as_f64().unwrap_or(open.min(close)));
                Some((bar[0].as_i64()?, open, close, bar[3].as_f64()?, high, low))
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
    let (turning, weight) = (object(&cfg["turn"])?, object(&cfg["book"])?);
    let rules = Rules {
        turn_bars: num(turning, "bars")?.f() as usize,
        turn_back: num(turning, "back")?.f(),
        book: Weight { lean: num(weight, "lean")?.f(), with: num(weight, "with")?.f(), against: num(weight, "against")?.f() },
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
    let books = books(request)?;
    let mut found = parallel(&stocks, || Ok(()), |(), (symbol, rows)| Ok(alerts(symbol, rows, &market, &rules, &books)))?;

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
                   "lift": a.lift, "reach": a.reach, "turn": a.turn.json(), "book": a.book.as_ref().map(|b| {
                       json!({"samples": b.samples, "lean": b.lean, "flow": b.flow, "says": b.says})
                   }), "further": a.further})
        })
        .collect();
    let days: BTreeSet<i64> = past.iter().map(|a| day_of(a.t)).collect();
    let history: Vec<Value> = [(true, "big"), (true, "all"), (false, "big"), (false, "all")]
        .iter()
        .map(|(up, tier)| outcome(&past, *up, tier))
        .collect();
    let groups = [(true, "big"), (true, "all"), (false, "big"), (false, "all")];
    let turns: Vec<Value> = groups.iter().map(|(up, tier)| turned(&past, *up, tier)).collect();
    let groups = [(true, "with"), (true, "against"), (false, "with"), (false, "against")];
    let backed: Vec<Value> = groups.iter().map(|(up, says)| backed(&past, *up, says)).collect();
    Ok(json!({"day": today.map(iso), "newest": newest, "stocks": stocks.len(), "alerts": shown, "sessions": days.len(),
              "from": days.first().map(|d| iso(*d)), "history": history, "turns": turns, "books": backed}))
}
