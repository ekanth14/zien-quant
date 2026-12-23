//! The Swing Lab's model portfolio of its candidate system, and where that system did best (`swing_lab.py`).
use serde_json::{Map, Value, json};
use std::cmp::Ordering;
use std::collections::{BTreeMap, HashMap};

use crate::clock::{iso, year_month_day};
use crate::indicators::Bars;
use crate::series::{mean, std};
use crate::stats::{py_floor_div, py_sum};
use crate::swing::{Status, Trade, strength_or_last};

const SLOTS: usize = 10;
const CAPITAL: f64 = 1_000_000.0;
const CURVE_POINTS: usize = 260;

/// A value by day, in day order.
pub struct Levels(pub Vec<(i64, f64)>);

impl Levels {
    /// The last value on or before `day`.
    pub fn at(&self, day: i64) -> Option<f64> {
        self.0.partition_point(|(d, _)| *d <= day).checked_sub(1).map(|k| self.0[k].1)
    }
}

/// The candidate's trades with the prices of the stocks they are in.
pub struct Priced<'a> {
    pub trades: &'a [Trade],
    pub prices: &'a HashMap<usize, Bars>,
    pub symbols: &'a [String],
}

impl Priced<'_> {
    fn bars(&self, t: &Trade) -> &Bars {
        &self.prices[&t.stock]
    }

    fn day_in(&self, t: &Trade) -> i64 {
        self.bars(t).day[t.first]
    }

    /// Closed trades that the market filter let through.
    fn finished(&self) -> impl Iterator<Item = &Trade> {
        self.trades.iter().filter(|t| t.status == Status::Closed && t.market_up)
    }
}

fn price_on(b: &Bars, day: i64, prices: &[f64]) -> Option<f64> {
    b.day.binary_search(&day).ok().map(|k| prices[k])
}

struct Holding<'a> {
    trade: &'a Trade,
    bars: &'a Bars,
    quantity: f64,
    entry: f64,
    mark: f64,
    out: i64,
}

/// Equal slots, the strongest signal first while one is free, marked to the close every session, with the round-trip
/// cost charged at the exit. Compared with NIFTY 50 and the equal-weight universe from the same day.
pub fn portfolio(found: &Priced, nifty: &Levels, universe: &Levels, cost: f64) -> Value {
    let mut waiting: Vec<&Trade> = found.trades.iter().filter(|t| t.market_up).collect();
    let order = |t: &Trade| (found.bars(t).t[t.first], -strength_or_last(t.strength));
    waiting.sort_by(|a, b| order(a).partial_cmp(&order(b)).unwrap_or(Ordering::Equal));
    let none = |mut model: Value| {
        model["skipped"] = json!({"n": 0, "avg": null});
        model
    };
    let Some(start) = waiting.iter().map(|t| found.day_in(t)).min() else {
        return none(json!({"trades": 0, "note": "No candidate trades in the archive yet"}));
    };
    let mut cash = CAPITAL;
    let (mut held, mut curve, mut results): (Vec<Holding>, Vec<(i64, f64)>, Vec<f64>) = Default::default();
    for (day, _) in universe.0.iter().copied().filter(|(d, _)| *d >= start) {
        held.retain(|p| {
            if p.out > day || p.trade.status != Status::Closed {
                return true;
            }
            let (price, fee) = (p.entry * (1.0 + p.trade.gross / 100.0), p.quantity * p.entry * cost);
            cash += p.quantity * price - fee;
            results.push(p.quantity * (price - p.entry) - fee);
            false
        });
        let close = |p: &Holding| price_on(p.bars, day, &p.bars.c).unwrap_or(p.mark);
        let value = cash + py_sum(held.iter().map(|p| p.quantity * close(p)));
        for trade in waiting.iter().filter(|t| found.day_in(t) == day) {
            if held.len() >= SLOTS || held.iter().any(|p| p.trade.stock == trade.stock) {
                continue;
            }
            let bars = found.bars(trade);
            let Some(price) = price_on(bars, day, &bars.o).filter(|p| *p != 0.0) else { continue };
            let quantity = py_floor_div((value / SLOTS as f64).min(cash), price).trunc();
            if quantity > 0.0 {
                cash -= quantity * price;
                held.push(Holding { trade, bars, quantity, entry: price, mark: price, out: bars.day[trade.last] });
            }
        }
        for p in &mut held {
            p.mark = price_on(p.bars, day, &p.bars.c).unwrap_or(p.mark);
        }
        curve.push((day, cash + py_sum(held.iter().map(|p| p.quantity * p.mark))));
    }
    if curve.len() < 2 {
        return none(json!({"trades": results.len(), "note": "Too few sessions since the first candidate trade"}));
    }
    let own: Vec<(i64, Option<f64>)> = curve.iter().map(|(d, v)| (*d, Some(v / CAPITAL * 100.0))).collect();
    let rebased = |levels: &Levels| -> Vec<(i64, Option<f64>)> {
        let base = levels.at(start).filter(|b| *b != 0.0);
        curve.iter().map(|(d, _)| (*d, base.and_then(|b| Some(levels.at(*d)? / b * 100.0)))).collect()
    };
    let (index, equal) = (rebased(nifty), rebased(universe));
    let skipped: Vec<f64> = found
        .trades
        .iter()
        .filter(|t| !t.market_up && t.status == Status::Closed && found.day_in(t) >= start)
        .map(|t| t.net)
        .collect();
    let won = results.iter().filter(|r| **r > 0.0).count();
    json!({
        "start": iso(start), "trades": results.len(), "open": held.len(),
        "win": (!results.is_empty()).then(|| (100 * won) as f64 / results.len() as f64),
        "metrics": metrics(&own), "nifty": metrics(&index), "ew": metrics(&equal),
        "curve": thin(&own), "curve_nifty": thin(&index), "curve_ew": thin(&equal),
        "skipped": {"n": skipped.len(), "avg": (!skipped.is_empty()).then(|| plain_mean(&skipped))},
    })
}

fn plain_mean(v: &[f64]) -> f64 {
    py_sum(v.iter().copied()) / v.len() as f64
}

/// About `CURVE_POINTS` evenly spaced points, always with the last one.
fn thin(rows: &[(i64, Option<f64>)]) -> Value {
    let step = rows.len().div_ceil(CURVE_POINTS).max(1);
    let last = rows.last().filter(|_| !(rows.len() - 1).is_multiple_of(step));
    rows.iter().step_by(step).chain(last).map(|(day, v)| json!([iso(*day), v])).collect()
}

fn metrics(levels: &[(i64, Option<f64>)]) -> Value {
    let points: Vec<(i64, f64)> = levels.iter().filter_map(|(d, v)| Some((*d, v.filter(|v| *v != 0.0)?))).collect();
    let [(first_day, first), .., (last_day, last)] = points[..] else { return json!({}) };
    let years = ((last_day - first_day) as f64 / 365.25).max(1.0 / 365.25);
    let returns: Vec<f64> = points.windows(2).map(|w| (w[1].1 - w[0].1) / w[0].1).collect();
    let (mut peak, mut drawdown) = (f64::MIN, f64::MAX);
    let mut ends: BTreeMap<i64, (f64, f64)> = BTreeMap::new();
    for (day, v) in &points {
        peak = peak.max(*v);
        drawdown = drawdown.min(v / peak - 1.0);
        ends.entry(year_month_day(*day).0).or_insert((*v, *v)).1 = *v;
    }
    let by_year = ends.iter().map(|(year, (opened, closed))| {
        let base = ends.get(&(year - 1)).map_or(*opened, |before| before.1);
        (year.to_string(), json!((closed / base - 1.0) * 100.0))
    });
    let sd = std(&returns, 0);
    json!({
        "total": (last / first - 1.0) * 100.0,
        "cagr": (years >= 0.5).then(|| ((last / first).powf(1.0 / years) - 1.0) * 100.0),
        "max_dd": drawdown * 100.0,
        "sharpe": (returns.len() > 2 && sd != 0.0).then(|| mean(&returns) / sd * 252f64.sqrt()),
        "years": by_year.collect::<Map<_, _>>(), "span_years": years,
    })
}

/// Net results by group, in the order the groups first appear.
fn grouped<'a>(items: impl Iterator<Item = (&'a str, f64)>) -> Vec<(&'a str, Vec<f64>)> {
    let mut places: HashMap<&str, usize> = HashMap::new();
    let mut out: Vec<(&str, Vec<f64>)> = Vec::new();
    for (key, net) in items {
        let k = *places.entry(key).or_insert(out.len());
        if k == out.len() {
            out.push((key, Vec::new()));
        }
        out[k].1.push(net);
    }
    out
}

fn best_first(rows: &mut [(f64, Value)]) {
    rows.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(Ordering::Equal));
}

fn win_rate(v: &[f64]) -> f64 {
    (100 * v.iter().filter(|x| **x > 0.0).count()) as f64 / v.len() as f64
}

fn bucket(x: f64, edges: [f64; 3], labels: [&'static str; 4]) -> &'static str {
    labels[edges.iter().position(|e| x < *e).unwrap_or(3)]
}

/// Which kinds of stocks the candidate's own trades did best in.
pub fn profile<'a>(found: &Priced<'a>, sectors: &'a Map<String, Value>, turnover: &HashMap<&str, &Value>) -> Value {
    type View<'v, 'a> = (&'static str, &'v dyn Fn(&Trade) -> &'a str);
    const MIN_TRADES: usize = 8;
    let symbol = |t: &Trade| found.symbols[t.stock].as_str();
    let sector = |t: &Trade| sectors.get(symbol(t)).and_then(Value::as_str).filter(|s| !s.is_empty()).unwrap_or("Others");
    let liquidity = |t: &Trade| {
        let crore = turnover.get(symbol(t)).and_then(|v| v.as_f64()).unwrap_or(0.0) / 1e7;
        bucket(crore, [10.0, 30.0, 100.0], ["Under ₹10 cr/day", "₹10–30 cr/day", "₹30–100 cr/day", "₹100 cr+/day"])
    };
    let width = |t: &Trade| bucket(t.risk, [6.0, 9.0, 13.0], ["Tight (< 6%)", "6–9%", "9–13%", "Wide (> 13%)"]);
    let strength = |t: &Trade| {
        let labels = ["Weaker than NIFTY", "RS 0–15", "RS 15–30", "RS 30+ (leaders)"];
        t.strength.map_or("Unknown", |s| bucket(s, [0.0, 15.0, 30.0], labels))
    };
    let views: [View<'_, 'a>; 4] = [
        ("Sector", &sector),
        ("Liquidity (median turnover)", &liquidity),
        ("Base width (risk to stop)", &width),
        ("Strength vs NIFTY (63 sessions)", &strength),
    ];
    let mut groups = Map::new();
    for (title, key) in views {
        let found = grouped(found.finished().map(|t| (key(t), t.net)));
        let mut rows: Vec<(f64, Value)> = found
            .iter()
            .filter(|(_, v)| v.len() >= MIN_TRADES)
            .map(|(k, v)| (plain_mean(v), json!({"k": k, "n": v.len(), "avg": plain_mean(v), "win": win_rate(v)})))
            .collect();
        best_first(&mut rows);
        groups.insert(title.into(), rows.into_iter().map(|r| r.1).collect());
    }
    json!({"groups": groups, "trades": found.finished().count(), "min_n": MIN_TRADES})
}

pub fn best_stocks(found: &Priced, sectors: &Map<String, Value>) -> Value {
    let stocks = grouped(found.finished().map(|t| (found.symbols[t.stock].as_str(), t.net)));
    let mut rows: Vec<(f64, Value)> = stocks
        .iter()
        .filter(|(_, v)| v.len() >= 2)
        .map(|(symbol, v)| {
            let total = py_sum(v.iter().copied());
            let row = json!({"sym": symbol, "n": v.len(), "avg": plain_mean(v), "total": total, "win": win_rate(v),
                             "sector": sectors.get(*symbol)});
            (plain_mean(v), row)
        })
        .collect();
    best_first(&mut rows);
    rows.into_iter().take(25).map(|r| r.1).collect()
}
