//! The momentum portfolio (`momentum.py`): its ranking, and its own paper wallet in the ledger.
use rusqlite::{Connection, OptionalExtension, params};
use serde_json::{Value, json};
use std::collections::{HashMap, HashSet};

use crate::bars::{Archive, Bar, actions_for, readonly};
use crate::clock::{day_of, iso, ist, parse_day};
use crate::ledger::{Book, Step, active, controls, get, num, object, parse, refuse, shares, text};
use crate::listing::{Row, instruments, state};
use crate::money::{Product, Side};
use crate::orderbook::{SLIP, levels, walk};
use crate::potential::NIFTY;
use crate::python::{dumps, truthy};
use crate::stats::{median, py_sum};
use crate::{Error, Request, Result, parallel};

const LOAD: i64 = 420;
const YEAR: f64 = 250.0;

/// False when a price change is a split or bonus and not a move.
fn usual(change: f64) -> bool {
    (0.70..=1.45).contains(&change)
}

struct Rules<'a>(&'a Row);

impl Rules<'_> {
    fn f(&self, key: &str) -> Result<f64> {
        Ok(num(self.0, key)?.f())
    }

    fn n(&self, key: &str) -> Result<usize> {
        Ok(self.f(key)? as usize)
    }
}

/// (day, close on today's price basis, turnover) of each bar.
fn history(bars: &[Bar]) -> Vec<(i64, f64, f64)> {
    let mut out = Vec::with_capacity(bars.len());
    let mut factor = 1.0;
    for (i, b) in bars.iter().enumerate().rev() {
        out.push((day_of(b.t), b.c * factor, b.c * b.v));
        let gap = if i > 0 { b.o / bars[i - 1].c } else { 1.0 };
        if !usual(gap) {
            factor *= gap;
        }
    }
    out.reverse();
    out
}

/// Clenow's score: the yearly slope of a line through the logs, times its R squared.
fn steadiness(closes: &[f64]) -> f64 {
    let n = closes.len() as f64;
    let x: Vec<f64> = (0..closes.len()).map(|i| i as f64 - (n - 1.0) / 2.0).collect();
    let y: Vec<f64> = closes.iter().map(|c| c.ln()).collect();
    let (level, wide) = (py_sum(y.iter().copied()) / n, py_sum(x.iter().map(|a| a * a)));
    let y: Vec<f64> = y.iter().map(|b| b - level).collect();
    let slope = py_sum(x.iter().zip(&y).map(|(a, b)| a * b)) / wide;
    let rough = py_sum(y.iter().map(|b| b * b));
    if rough > 0.0 { (slope * YEAR).exp_m1() * (slope * slope * wide / rough) } else { 0.0 }
}

/// What the blended ranking needs: closes, the latest sessions it leaves out, and its two spans.
const BLEND: (usize, usize, [usize; 2]) = (274, 21, [126, 252]);

/// Ranks by 50 % the score, 25 % the 6-month and 25 % the 12-month rise for its volatility.
fn blend<'a>(ranked: &[(f64, &'a str, &[f64])]) -> Vec<(f64, &'a str)> {
    let (_, skip, spans) = BLEND;
    let rises = |closes: &[f64]| {
        let logs: Vec<f64> = closes[..closes.len() - skip].iter().map(|c| c.ln()).collect();
        let moves: Vec<f64> = logs.windows(2).map(|w| w[1] - w[0]).collect();
        let (n, end) = (moves.len() as f64, logs.len() - 1);
        let mean = py_sum(moves.iter().copied()) / n;
        let variance = py_sum(moves.iter().map(|x| (x - mean) * (x - mean))) / (n - 1.0);
        let rough = (variance.sqrt() * 252f64.sqrt()).max(0.08);
        spans.map(|span| (logs[end] - logs[end - span]) / rough)
    };
    let found: Vec<[f64; 2]> = ranked.iter().map(|(_, _, closes)| rises(closes)).collect();
    let columns: [Vec<f64>; 3] =
        [ranked.iter().map(|r| r.0).collect(), found.iter().map(|x| x[0]).collect(), found.iter().map(|x| x[1]).collect()];
    let share = |k: usize, i: usize| {
        let (x, all) = (columns[k][i], &columns[k]);
        let below = all.iter().filter(|y| **y < x).count() + all.iter().filter(|y| **y <= x).count();
        (below + 1) as f64 / (2 * all.len()) as f64
    };
    let score = |i: usize| 0.5 * share(0, i) + 0.25 * share(1, i) + 0.25 * share(2, i);
    let mut out: Vec<(f64, &str)> = ranked.iter().enumerate().map(|(i, r)| (score(i), r.1)).collect();
    out.sort_by(|a, b| b.0.total_cmp(&a.0).then_with(|| a.1.cmp(b.1)));
    out
}

/// One stock on the ranking's sessions. NaN where it has no price.
struct Stock {
    closes: Vec<f64>,
    worth: Vec<f64>,
}

impl Stock {
    fn window(&self, n: usize) -> Option<&[f64]> {
        let w = &self.closes[self.closes.len().checked_sub(n)?..];
        w.iter().all(|c| !c.is_nan()).then_some(w)
    }

    /// The last close is not above its average over `n` sessions.
    fn below(&self, n: usize) -> Option<bool> {
        let w = self.window(n)?;
        Some(w[n - 1] <= py_sum(w.iter().copied()) / n as f64)
    }

    fn last(&self) -> Option<f64> {
        self.closes.last().copied().filter(|c| !c.is_nan())
    }

    fn turnover(&self, n: usize, least: usize) -> Option<f64> {
        let known: Vec<f64> = self.worth[self.worth.len().saturating_sub(n)..].iter().copied().filter(|w| !w.is_nan()).collect();
        (known.len() >= least).then(|| median(&known))
    }
}

pub fn rank(request: &Request) -> Result<Value> {
    let rules = Rules(object(&request.body["rules"])?);
    let asked = object(&request.body["held"])?;
    let universe = state(&request.runtime, "universe.json")?;
    let listed = universe.get("symbols").and_then(Value::as_array).into_iter().flatten();
    let members: Vec<&str> = listed.filter_map(|r| r["symbol"].as_str()).collect();
    let mut out = json!({"as_of": null, "nifty": null, "members": members.len(), "liquid": 0, "ranked": 0, "coverage": 0.0, "rows": [], "held": {}});
    let path = request.candles();
    if !path.exists() {
        return Ok(out);
    }
    let actions = state(&request.runtime, "corporate_actions.json")?;
    let open = || Ok(Archive { db: readonly(&path)?, now: request.now, calendar: &request.calendar });
    let nifty = open()?.candles(NIFTY, "1d", &[], LOAD)?;
    let mut seen = HashSet::new();
    let names: Vec<&str> = members.iter().copied().chain(asked.keys().map(String::as_str)).filter(|s| seen.insert(*s)).collect();
    let known = parallel(&names, open, |archive, symbol| {
        Ok(history(&archive.candles(symbol, "1d", &actions_for(&actions, symbol)?, LOAD)?))
    })?;

    let member: HashSet<&str> = members.iter().copied().collect();
    let mut count: HashMap<i64, usize> = HashMap::new();
    for (_, bars) in names.iter().zip(&known).filter(|(s, _)| member.contains(*s)) {
        bars.iter().for_each(|(day, ..)| *count.entry(*day).or_default() += 1);
    }
    if nifty.is_empty() || count.is_empty() {
        return Ok(out);
    }
    // Some sessions reached the archive for a few stocks only. They would leave every other stock with a gap.
    let there = |b: &&Bar| count.get(&day_of(b.t)).copied().unwrap_or(0) as f64;
    let typical = median(&nifty.iter().map(|b| there(&b)).collect::<Vec<_>>());
    let days: Vec<(i64, f64)> = nifty.iter().filter(|b| there(b) >= typical / 2.0).map(|b| (day_of(b.t), b.c)).collect();
    let Some(&(last, index)) = days.last() else { return Ok(out) };
    let whole = nifty.iter().rev().take(5).map(|b| there(&b) / typical).fold(1.0, f64::min);
    let coverage = if typical > 0.0 { whole } else { 0.0 };
    let place: HashMap<i64, usize> = days.iter().enumerate().map(|(i, (day, _))| (*day, i)).collect();
    let stocks: HashMap<&str, Stock> = names
        .iter()
        .zip(&known)
        .map(|(symbol, bars)| {
            let (mut closes, mut worth) = (vec![f64::NAN; days.len()], vec![f64::NAN; days.len()]);
            for (i, close, value) in bars.iter().filter_map(|(day, c, v)| Some((*place.get(day)?, *c, *v))) {
                (closes[i], worth[i]) = (close, value);
            }
            (*symbol, Stock { closes, worth })
        })
        .collect();

    let mut sectors: HashMap<String, String> = HashMap::new();
    for r in instruments(&request.runtime)?.iter().filter(|r| r.get("series") == Some(&"EQ".into())) {
        let sector = r.get("sector").and_then(Value::as_str).unwrap_or_default();
        sectors.insert(text(r, "symbol")?.into(), sector.into());
    }
    let (least_price, least_turnover, least_history) = (rules.f("min_price")?, rules.f("min_turnover")?, rules.n("min_history")?);
    let mut liquid: Vec<(f64, &str)> = Vec::new();
    for symbol in &members {
        let stock = &stocks[symbol];
        if !sectors.get(*symbol).is_some_and(|s| !s.is_empty() && s != "General")
            || stock.last().is_none_or(|c| c < least_price)
            || stock.closes.iter().filter(|c| !c.is_nan()).count() < least_history
            || stock.turnover(20, 15).is_none_or(|t| t < least_turnover)
        {
            continue;
        }
        liquid.extend(stock.turnover(126, 60).map(|t| (t, *symbol)));
    }
    let best_first = |list: &mut Vec<(f64, &str)>| list.sort_by(|a, b| b.0.total_cmp(&a.0));
    best_first(&mut liquid);
    liquid.truncate(rules.n("universe")?);
    let (lookback, trend, most) = (rules.n("lookback")?, rules.n("trend")?, rules.f("max_move")?);
    let mut ranked: Vec<(f64, &str)> = Vec::new();
    for (_, symbol) in &liquid {
        let stock = &stocks[symbol];
        let Some(closes) = stock.window(lookback).filter(|_| stock.below(trend) == Some(false)) else { continue };
        let largest = closes.windows(2).map(|w| (w[1] / w[0]).ln().abs()).fold(0.0, f64::max);
        if largest.exp_m1() < most {
            ranked.push((steadiness(closes), symbol));
        }
    }
    let blended = text(rules.0, "ranking")? == "blend";
    let span = if blended { BLEND.0 } else { lookback };
    if blended {
        let whole = ranked.iter().filter_map(|(score, s)| Some((*score, *s, stocks[s].window(span)?)));
        ranked = blend(&whole.collect::<Vec<_>>());
    }
    best_first(&mut ranked);
    let position: HashMap<&str, usize> = ranked.iter().enumerate().map(|(i, (_, s))| (*s, i + 1)).collect();
    let rows: Vec<Value> = ranked
        .iter()
        .take(rules.n("keep")?)
        .map(|(score, s)| {
            json!({"symbol": s, "rank": position[s], "score": score, "sector": sectors[*s], "close": stocks[s].last()})
        })
        .collect();
    let mut held = Row::new();
    for (symbol, day) in asked {
        let day = parse_day(day.as_str().unwrap_or_default())?;
        let (stock, i) = (&stocks[symbol.as_str()], names.iter().position(|s| s == symbol).unwrap_or_default());
        let was = known[i].iter().find(|(d, ..)| *d == day).map(|(_, close, _)| *close);
        let row = json!({"was": was, "close": stock.last(), "rank": position.get(symbol.as_str()), "below": stock.below(trend),
                         "gap": stock.window(span).is_none()});
        held.insert(symbol.clone(), row);
    }
    let found = [
        ("as_of", iso(last).into()),
        ("nifty", index.into()),
        ("liquid", liquid.len().into()),
        ("ranked", ranked.len().into()),
        ("coverage", coverage.into()),
        ("rows", rows.into()),
        ("held", held.into()),
    ];
    found.into_iter().for_each(|(key, value)| out[key] = value);
    Ok(out)
}

const TABLE: &str = "CREATE TABLE IF NOT EXISTS momentum(id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL)";

/// The wallet as it is stored, if there is one.
pub fn wallet(db: &Connection) -> Result<Option<Row>> {
    let made = "SELECT 1 FROM sqlite_master WHERE type='table' AND name='momentum'";
    if db.query_row(made, [], |_| Ok(())).optional()?.is_none() {
        return Ok(None);
    }
    let found: Option<String> = db.query_row("SELECT data FROM momentum", [], |r| r.get(0)).optional()?;
    let Some(data) = found else { return Ok(None) };
    let mut wallet: Row = object(&json!({"careful": false}))?.clone(); // older wallets do not say
    wallet.extend(parse(&data)?);
    Ok(Some(wallet))
}

fn write(book: &Book, wallet: Row) -> Result<()> {
    book.db.execute("INSERT OR REPLACE INTO momentum VALUES(1,?)", params![dumps(&wallet.into())])?;
    Ok(())
}

fn needed(book: &Book) -> Step<Row> {
    wallet(book.db)?.map_or_else(|| refuse("There is no momentum portfolio"), Ok)
}

fn part<'a>(row: &'a mut Row, key: &str) -> Result<&'a mut Row> {
    row.get_mut(key).and_then(Value::as_object_mut).ok_or_else(|| Error(format!("The wallet has no {key}")))
}

fn list<'a>(row: &'a mut Row, key: &str) -> Result<&'a mut Vec<Value>> {
    row.get_mut(key).and_then(Value::as_array_mut).ok_or_else(|| Error(format!("The wallet has no {key}")))
}

fn f(row: &Row, key: &str) -> Result<f64> {
    Ok(num(row, key)?.f())
}

fn set<const N: usize>(row: &mut Row, values: [(&str, Value); N]) {
    row.extend(values.map(|(key, value)| (key.to_owned(), value)));
}

fn worth(wallet: &Row, price: &str) -> Result<f64> {
    let lots = object(get(wallet, "lots")?)?.values();
    let each = lots.map(|lot| object(lot).and_then(|l| Ok(shares(l)? as f64 * f(l, price)?))).collect::<Result<Vec<_>>>()?;
    Ok(f(wallet, "cash")? + py_sum(each))
}

/// The rules of this wallet: the careful version changes some.
fn rules_of(w: &Row, body: &Row) -> Result<Row> {
    let mut rules = object(get(body, "rules")?)?.clone();
    if truthy(w.get("careful")) {
        let careful = object(get(&rules, "careful")?)?.clone();
        rules.extend(careful);
    }
    Ok(rules)
}

/// Whether it lost too much today, or since its best close, to buy more.
fn paused(w: &Row, rules: &Rules) -> Result<bool> {
    let (budget, now) = (f(w, "budget")?, worth(w, "mark")?);
    let days = get(w, "days")?.as_array().into_iter().flatten();
    let closes: Vec<f64> = std::iter::once(budget).chain(days.filter_map(|d| d[1].as_f64())).collect();
    let (last, best) = (closes[closes.len() - 1], closes.iter().copied().fold(f64::MIN, f64::max));
    Ok(now < last * (1.0 - rules.f("day_loss")?) || now < best * (1.0 - rules.f("drawdown")?))
}

pub fn start(book: &Book, budget: f64, careful: bool) -> Step<()> {
    let most = book.start()?.f();
    if !(100_000.0..=most).contains(&budget) {
        return refuse(format!("The wallet needs between Rs 1,00,000 and Rs {most:.0}"));
    }
    if wallet(book.db)?.is_some_and(|w| !truthy(w.get("stopped")) || truthy(w.get("lots"))) {
        return refuse("The momentum portfolio is already running");
    }
    book.db.execute_batch(TABLE)?;
    let fresh = json!({"careful": careful, "budget": budget, "cash": budget, "started": book.now.iso(), "stopped": false, "planned": "", "month": "",
                       "week": "", "as_of": null, "lots": {}, "sells": {}, "buys": [], "fills": [], "closed": [], "days": []});
    write(book, object(&fresh)?.clone())?;
    Ok(book.event("MomentumStart", "", &json!({"budget": budget, "careful": careful}))?)
}

pub fn stop(book: &Book) -> Step<()> {
    let mut w = needed(book)?;
    let mut sells: Row = object(get(&w, "lots")?)?.keys().map(|s| (s.clone(), "stopped".into())).collect();
    sells.extend(object(get(&w, "sells")?)?.clone());
    set(&mut w, [("stopped", true.into()), ("buys", json!([])), ("sells", sells.into())]);
    write(book, w)?;
    Ok(book.event("MomentumStop", "", &Value::Null)?)
}

/// Accounts for a split or bonus since the last plan. False when no whole share is left.
fn resize(w: &mut Row, lot: &mut Row, was: f64) -> Result<bool> {
    let change = was / f(lot, "close")?;
    if usual(change) {
        return Ok(true);
    }
    let exact = shares(lot)? as f64 / change;
    let whole = (exact + 1e-6).floor();
    let cash = f(w, "cash")? + (exact - whole) * was;
    w.insert("cash".into(), cash.into());
    let (entry, mark) = (f(lot, "entry")? * change, f(lot, "mark")? * change);
    set(lot, [("qty", (whole as i64).into()), ("entry", entry.into()), ("mark", mark.into()), ("close", was.into())]);
    Ok(whole > 0.0)
}

pub fn plan(book: &Book, body: &Row) -> Step<bool> {
    let (rules, ranking) = (Rules(object(get(body, "rules")?)?), object(get(body, "ranking")?)?);
    let (today, week) = (book.today(), book.now.week());
    let as_of = get(ranking, "as_of")?.as_str();
    let age = as_of.map(parse_day).transpose()?.map(|day| book.now.day() - day);
    let Some(as_of) = as_of.filter(|_| age.is_some_and(|a| a > 0 && a as f64 <= rules.f("stale_days").unwrap_or(0.0))) else {
        return refuse(format!("Daily prices end on {}: refresh them first", as_of.unwrap_or("None")));
    };
    let mut w = needed(book)?;
    if text(&w, "planned")? == today {
        return Ok(false);
    }
    let least = f(&rules_of(&w, body)?, "min_coverage")?;
    if ranking.get("coverage").and_then(Value::as_f64).unwrap_or(1.0) < least {
        return refuse("The daily prices of the last sessions are incomplete: refresh them first");
    }
    let (review, checked) = (text(&w, "month")? != &today[..7], text(&w, "week")? != week);
    let (keep, stop) = (rules.n("keep")? as u64, rules.f("stop")?);
    let held = object(get(ranking, "held")?)?;
    for (symbol, lot) in object(get(&w, "lots")?)?.clone() {
        let Some(h) = held.get(&symbol).and_then(Value::as_object) else { continue };
        let mut lot = object(&lot)?.clone();
        let was = get(h, "was")?.as_f64().filter(|was| *was != 0.0);
        if let Some(was) = was
            && !resize(&mut w, &mut lot, was)?
        {
            part(&mut w, "lots")?.shift_remove(&symbol);
            part(&mut w, "sells")?.shift_remove(&symbol);
            continue;
        }
        // No price that day: missing data never sells.
        let close = get(h, "close")?.as_f64();
        if let Some(close) = close {
            // The mark too, so that a long pause never looks like a split.
            set(&mut lot, [("close", close.into()), ("day", as_of.into()), ("mark", close.into())]);
        }
        let entry = f(&lot, "entry")?;
        part(&mut w, "lots")?.insert(symbol.clone(), lot.into());
        let Some(close) = close else { continue };
        let why = if close <= entry * (1.0 - stop) {
            "stop"
        } else if checked && truthy(h.get("below")) {
            "trend"
        } else if review && !truthy(h.get("gap")) && get(h, "rank")?.as_u64().is_none_or(|r| r > keep) {
            "rank"
        } else {
            continue;
        };
        part(&mut w, "sells")?.entry(symbol).or_insert(why.into());
    }

    let rows = get(ranking, "rows")?.as_array().ok_or_else(|| Error("The ranking has no rows".into()))?;
    let rows = rows.iter().map(object).collect::<Result<Vec<_>>>()?;
    let (lots, sells) = (object(get(&w, "lots")?)?, object(get(&w, "sells")?)?);
    let mut wanted: Vec<&Row> = Vec::new();
    if truthy(w.get("stopped")) {
        // Nothing is bought any more.
    } else if review {
        let staying = lots.iter().filter(|(s, _)| !sells.contains_key(*s));
        let mut count: HashMap<&str, usize> = HashMap::new();
        let mut places = rules.n("holdings")?;
        for (_, lot) in staying {
            *count.entry(text(object(lot)?, "sector")?).or_default() += 1;
            places = places.saturating_sub(1);
        }
        let cap = rules.n("sector_cap")?;
        for row in &rows {
            if wanted.len() >= places {
                break;
            }
            let same = count.entry(text(row, "sector")?).or_default();
            if !lots.contains_key(text(row, "symbol")?) && *same < cap {
                wanted.push(row);
                *same += 1;
            }
        }
    } else {
        for order in get(&w, "buys")?.as_array().into_iter().flatten() {
            wanted.extend(rows.iter().find(|r| r.get("symbol") == order.get("symbol")).copied());
        }
    }
    let names: Vec<Value> = wanted.iter().map(|r| get(r, "symbol").cloned()).collect::<Result<_>>()?;
    let order =
        |r: &&Row| Ok(json!({"symbol": get(r, "symbol")?, "sector": get(r, "sector")?, "close": get(r, "close")?, "day": as_of}));
    let buys = wanted.iter().map(order).collect::<Result<Vec<Value>>>()?;
    let detail = json!({"as_of": as_of, "review": review, "sells": sells, "buys": names});
    let planned = [
        ("buys", buys.into()),
        ("planned", today.as_str().into()),
        ("month", today[..7].into()),
        ("week", week.into()),
        ("as_of", as_of.into()),
    ];
    set(&mut w, planned);
    let day = json!([as_of, worth(&w, "close")?, get(ranking, "nifty")?]);
    let days = list(&mut w, "days")?;
    if days.last().is_none_or(|d| d[0].as_str().is_some_and(|d| d < as_of)) {
        days.push(day);
    }
    write(book, w)?;
    book.event("MomentumPlan", "", &detail)?;
    Ok(true)
}

/// Fills queued orders from the visible order books and marks the holdings. The answer is the number of fills.
pub fn trade(book: &Book, body: &Row) -> Step<i64> {
    let (quotes, books) = (object(get(body, "quotes")?)?, object(get(body, "books")?)?);
    let (today, moment) = (book.today(), book.now.unix());
    let mut w = needed(book)?;
    if !active(&controls(book.db)?) || !book.market_open() {
        return Ok(0);
    }
    let rules = rules_of(&w, body)?;
    let rules = Rules(&rules);
    let side = |symbol: &str, side: &str| levels(books.get(symbol).and_then(|b| b.get(side)));
    let mut filled = 0;
    for (symbol, lot) in part(&mut w, "lots")?.iter_mut() {
        let Some(q) = quotes.get(symbol).and_then(Value::as_object) else { continue };
        let lot = lot.as_object_mut().ok_or_else(|| Error("The wallet has a damaged holding".into()))?;
        let price = f(q, "price")?;
        if (0.0..=30.0).contains(&(moment - f(q, "stamp")?)) && usual(price / f(lot, "mark")?) {
            lot.insert("mark".into(), price.into());
        }
    }
    for (symbol, why) in object(get(&w, "sells")?)?.clone() {
        let mut lot = object(get(object(get(&w, "lots")?)?, &symbol)?)?.clone();
        let (bids, held, cost) = (side(&symbol, "bids")?, shares(&lot)?, f(&lot, "cost")?);
        let Some((best, _)) = bids.first() else { continue };
        let Some((sold, price)) = walk(&bids, held, f64::INFINITY).filter(|_| usual(best / f(&lot, "mark").unwrap_or(0.0)))
        else {
            continue;
        };
        let due = text(&lot, "sold")? != today;
        let fee = f(&book.fees.charges(Product::Delivery, Side::Sell, price, sold, due)?, "total")?;
        let cost_sold = cost * sold as f64 / held as f64;
        let net = price * sold as f64 - fee - cost_sold;
        let cash = f(&w, "cash")? + (price * sold as f64 - fee);
        w.insert("cash".into(), cash.into());
        list(&mut w, "fills")?.push(json!([moment, "SELL", symbol, price, sold, fee]));
        let done = json!({"symbol": symbol, "qty": sold, "entry": get(&lot, "entry")?, "exit": price, "net": net, "why": why,
                          "opened": get(&lot, "opened")?, "closed": today});
        list(&mut w, "closed")?.push(done);
        if sold == held {
            part(&mut w, "lots")?.shift_remove(&symbol);
            part(&mut w, "sells")?.shift_remove(&symbol);
        } else {
            set(&mut lot, [("qty", (held - sold).into()), ("cost", (cost - cost_sold).into()), ("sold", today.as_str().into())]);
            part(&mut w, "lots")?.insert(symbol.clone(), lot.into());
        }
        filled += 1;
        book.event("MomentumFill", &symbol, &json!({"side": "SELL", "price": price, "qty": sold, "why": why}))?;
    }
    let bought_today = |w: &Row| -> Result<usize> {
        let fills = get(w, "fills")?.as_array().into_iter().flatten();
        let today = |f: &&Value| f[1] == "BUY" && f[0].as_f64().is_some_and(|t| ist(t).0 == book.now.day());
        Ok(fills.filter(today).count())
    };
    for order in list(&mut w, "buys")?.clone() {
        if paused(&w, &rules)? || bought_today(&w)? >= rules.n("buys_a_day")? {
            break;
        }
        let place = worth(&w, "mark")? * rules.f("invest")? / rules.f("holdings")? * rules.f("size")?;
        let cash = f(&w, "cash")?;
        if truthy(w.get("sells")) && cash < place {
            break; // the sales pay for the purchases
        }
        let wish = object(&order)?;
        let symbol = text(wish, "symbol")?;
        let asks = side(symbol, "asks")?;
        let Some(&(best, _)) = asks.first() else { continue };
        if !usual(best / f(wish, "close")?) {
            continue;
        }
        let most = rules.f("max_spread")?;
        let wide = |bid: f64| (best - bid) / ((best + bid) / 2.0) > most;
        if most < 1.0 && side(symbol, "bids")?.first().is_none_or(|(bid, _)| wide(*bid)) {
            continue;
        }
        let wanted = (cash.min(place) / best).floor() as i64;
        let offer = walk(&asks, wanted, best * (1.0 + SLIP));
        // Too little on offer: try again later. A share that costs more than a place is dropped.
        if wanted > 0 && offer.is_none_or(|(n, _)| n * 2 < wanted) {
            continue;
        }
        list(&mut w, "buys")?.retain(|b| *b != order);
        let Some((most, price)) = offer else { continue };
        let fee = |n: i64| book.fees.total(Product::Delivery, Side::Buy, price, n);
        let Some(n) = (1..=most).rev().find(|&n| n as f64 * price + fee(n) <= cash) else { continue };
        let cost = n as f64 * price + fee(n);
        w.insert("cash".into(), (cash - cost).into());
        list(&mut w, "fills")?.push(json!([moment, "BUY", symbol, price, n, fee(n)]));
        let lot = json!({"qty": n, "entry": price, "cost": cost, "mark": price, "sector": get(wish, "sector")?,
                         "close": get(wish, "close")?, "day": get(wish, "day")?, "opened": today, "sold": ""});
        part(&mut w, "lots")?.insert(symbol.into(), lot);
        filled += 1;
        book.event("MomentumFill", symbol, &json!({"side": "BUY", "price": price, "qty": n}))?;
    }
    write(book, w)?;
    Ok(filled)
}
