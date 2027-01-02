//! The intraday book (`intraday.py`): what the last bar suggests in both directions, and a paper wallet with margins, short
//! sales and limits of its own. A short sale is tested against the proven limits as its mirror image, a purchase.
use rusqlite::{Connection, OptionalExtension, params};
use serde_json::{Value, json};

use crate::clock::{ist, parse_day};
use crate::execution::brackets;
use crate::gate::{self, Facts, Limits, Order};
use crate::indicators::{Bars, atr, ema};
use crate::ledger::{Book, Step, active, controls, get, num, object, parse, refuse, shares, text};
use crate::listing::Row;
use crate::money::{Product, Side};
use crate::orderbook::{Levels, SLIP, levels, walk};
use crate::python::{Moment, dumps, truthy};
use crate::stats::py_sum;
use crate::{Error, Request, Result};

const TICKS: [(f64, f64); 6] =
    [(250.0, 0.01), (1000.0, 0.05), (5000.0, 0.1), (10000.0, 0.5), (20000.0, 1.0), (f64::INFINITY, 5.0)];

pub fn step(price: f64) -> f64 {
    TICKS.iter().find(|(below, _)| price < *below).map_or(5.0, |(_, step)| *step)
}

/// The next price NSE accepts, upwards or downwards.
pub fn grid(price: f64, up: bool) -> f64 {
    let step = step(price);
    let steps = if up { (price / step - 1e-6).ceil() } else { (price / step + 1e-6).floor() };
    (steps * step * 100.0 + 0.5).floor() / 100.0
}

pub fn f(row: &Row, key: &str) -> Result<f64> {
    Ok(num(row, key)?.f())
}

pub fn minutes(clock: &str) -> Result<i64> {
    let part = |range| clock.get(range).and_then(|x: &str| x.parse::<i64>().ok());
    part(0..2).zip(part(3..5)).map(|(h, m)| h * 60 + m).ok_or_else(|| Error(format!("Not a time of day: {clock}")))
}

fn highest(v: &[f64]) -> f64 {
    v.iter().copied().fold(f64::MIN, f64::max)
}

// ------------------------------------------------------------------------------------------------------------------ orders
enum StopAt {
    Price(f64),
    /// This far from the entry.
    Away(f64),
}

struct Setup {
    name: &'static str,
    stop: StopAt,
    target: Option<f64>,
}

fn wilder(b: &Bars) -> Option<f64> {
    const N: usize = 14;
    let range = |i: usize| (b.h[i] - b.l[i]).max((b.h[i] - b.c[i - 1]).abs()).max((b.l[i] - b.c[i - 1]).abs());
    let ranges: Vec<f64> = (1..b.len()).map(range).collect();
    let first = py_sum(ranges.get(..N)?.iter().copied()) / N as f64;
    Some(ranges[N..].iter().fold(first, |value, x| (value * (N - 1) as f64 + x) / N as f64))
}

/// The morning short rules that the last bar completes.
fn morning(b: &Bars, daily: &Bars, ex_date: bool, now: Moment, request: &Request, limits: &Row) -> Result<Vec<Setup>> {
    let (day, n) = (now.day(), b.len());
    let regular = &request.body["calendar"]["regular"][1];
    let start = minutes(regular.as_str().ok_or_else(|| Error("No regular session".into()))?)?;
    let from = (0..n).find(|&i| ist(b.t[i] as f64).0 == day).unwrap_or(n);
    let today = from..n;
    let clock = |i: usize| (ist(b.t[i] as f64).1 / 60.0) as i64;
    let special = |(date, _): (&String, &Value)| parse_day(date).is_ok_and(|d| d == day);
    let unusual = request.body["calendar"]["special"].as_object().is_some_and(|days| days.iter().any(special));
    let whole = today.clone().enumerate().all(|(k, i)| ist(b.t[i] as f64).0 == day && clock(i) == start + 15 * k as i64);
    let late = start + 15 * today.len() as i64 > minutes(text(limits, "last_bar_end")?)?;
    if today.len() < 2 || unusual || !request.calendar.session(now.unix()).trades || !whole || late {
        return Ok(Vec::new());
    }
    let on = |rule: &str| truthy(limits.get(rule));
    let (first, last) = (from, n - 1);
    let broke = b.c[first] < b.o[first] && b.c[last] < b.l[first] && b.c[first + 1..last].iter().all(|c| *c >= b.l[first]);
    let mut found = Vec::new();
    if on("orb") && broke {
        let sessions = f(limits, "sessions")? as usize;
        let openings: Vec<f64> = (0..from).filter(|&i| clock(i) == start && b.v[i] > 0.0).map(|i| b.v[i]).collect();
        let usual = &openings[openings.len().saturating_sub(sessions)..];
        if usual.len() == sessions
            && b.v[first] >= py_sum(usual.iter().copied()) / sessions as f64
            && let Some(spread) = wilder(daily).filter(|x| *x != 0.0)
        {
            found.push(Setup { name: "Short ORB 15m", stop: StopAt::Away(f(limits, "orb_stop")? * spread), target: None });
        }
    }
    if on("gap_fade") && broke && from > 0 && !ex_date {
        let (close, gap) = (b.c[from - 1], &limits["gap"]);
        let jump = b.o[first] / close - 1.0;
        if gap[0].as_f64().is_some_and(|least| least < jump) && gap[1].as_f64().is_some_and(|most| jump < most) {
            let stop = StopAt::Price(b.h[first] + step(b.h[first]));
            found.push(Setup { name: "Short gap fade", stop, target: Some(close) });
        }
    }
    if on("failed_rally") {
        let (mut money, mut volume, mut average) = (0.0, 0.0, Vec::new());
        for i in today.clone() {
            money += (b.h[i] + b.l[i] + b.c[i]) / 3.0 * b.v[i];
            volume += b.v[i];
            average.push(if volume != 0.0 { money / volume } else { 0.0 });
        }
        let (rally, mut armed) = (f(limits, "rally")?, None);
        for i in first + 1..n {
            let mean = average[i - from];
            if let Some(a) = armed {
                if i - a <= 2 && b.c[i] < b.l[i - 1] {
                    if i == last && mean != 0.0 {
                        let high = highest(&b.h[a..n]); // the day's first one only
                        let stop = StopAt::Price(high + step(high));
                        found.push(Setup { name: "Short failed rally", stop, target: Some(mean) });
                    }
                    break;
                }
                if i - a > 2 {
                    armed = None;
                }
            }
            if armed.is_none() && mean != 0.0 && b.c[i] / mean - 1.0 > rally {
                armed = Some(i);
            }
        }
    }
    if on("failed_high") && daily.len() >= 20 {
        let level = highest(&daily.h[daily.len() - 20..]);
        let back = |above: usize| (above + 1..n).find(|&i| b.c[i] < level);
        if let Some(above) = today.clone().find(|&i| b.h[i] > level).filter(|&above| back(above) == Some(last)) {
            let high = highest(&b.h[above..n]);
            found.push(Setup { name: "Short failed high", stop: StopAt::Price(high + step(high)), target: None });
        }
    }
    Ok(found)
}

pub fn orders(request: &Request) -> Result<Value> {
    let body = object(&request.body)?;
    let (b, daily) = (Bars::parse(get(body, "bars")?)?, Bars::parse(get(body, "daily")?)?);
    let (bid, ask, imbalance, floor) = (f(body, "bid")?, f(body, "ask")?, f(body, "imbalance")?, f(body, "stop_floor")?);
    let limits = object(get(object(get(body, "rules")?)?, "morning")?)?;
    let now = Moment::parse(text(body, "at")?)?;
    let mut found = Vec::new();
    let mut add = |name: &str, sign: f64, confidence: f64, stop: StopAt, target: Option<f64>, cover: &Value| {
        let entry = if sign > 0.0 { ask } else { bid };
        let wished = match stop {
            StopAt::Price(stop) => sign * (entry - stop),
            StopAt::Away(distance) => distance,
        };
        let distance = (entry * floor).max(wished);
        // The stop is rounded away from the price, the target towards it.
        let target = grid(target.unwrap_or(entry + sign * 2.0 * distance), sign < 0.0);
        let stop = grid(entry - sign * distance, sign < 0.0);
        if stop > 0.0 && sign * (target - entry) > 0.0 {
            let side = if sign > 0.0 { "LONG" } else { "SHORT" };
            found.push(json!({"strategy": name, "side": side, "confidence": confidence, "entry": entry, "stop": stop,
                              "target": target, "cover": cover}));
        }
    };
    for s in morning(&b, &daily, truthy(body.get("ex_date")), now, request, limits)? {
        add(s.name, -1.0, 0.85, s.stop, s.target, get(limits, "cover_by")?);
    }
    let n = b.len();
    if n >= 22 {
        let (away, gain) = brackets(floor, b.c[n - 1], atr(&b, 14)[n - 1], Product::Intraday);
        let (fast, slow) = (ema(&b.c, 9), ema(&b.c, 21));
        let quiet = n >= 50 && {
            let garman_klass = |i: usize| {
                let (range, body) = ((b.h[i] / b.l[i]).ln(), (b.c[i] / b.o[i]).ln());
                (0.5 * (range * range) - (2.0 * 2f64.ln() - 1.0) * (body * body)).max(0.0)
            };
            let noise: Vec<f64> = (n - 50..n - 1).map(garman_klass).collect();
            let (usual, recent) = (py_sum(noise.iter().copied()), py_sum(noise[39..].iter().copied()));
            usual > 0.0 && recent / 10.0 < 0.7 * 0.7 * usual / noise.len() as f64
        };
        for sign in [1.0, -1.0] {
            let entry = if sign > 0.0 { ask } else { bid };
            let (stop, target) = (entry * (1.0 - sign * away), entry * (1.0 + sign * gain));
            let (last, before) = (n - 1, n - 21..n - 1);
            let edge = if sign > 0.0 { highest(&b.h[before]) } else { b.l[before].iter().copied().fold(f64::MAX, f64::min) };
            if quiet && sign * (b.c[last] - edge) > 0.0 && sign * imbalance > 0.0 {
                add("Volatility breakout", sign, 0.8, StopAt::Price(stop), Some(target), &Value::Null);
            }
            if sign * (fast[last] - slow[last]) > 0.0 && sign * (b.c[last] - fast[last]) >= 0.0 {
                let crossed = sign * (fast[last - 1] - slow[last - 1]) <= 0.0;
                add("EMA 9/21", sign, if crossed { 0.75 } else { 0.65 }, StopAt::Price(stop), Some(target), &Value::Null);
            }
        }
    }
    if truthy(body.get("flip")) {
        for order in &mut found {
            let buys = order["side"] == "LONG";
            let name = format!("{}, reversed", order["strategy"].as_str().unwrap_or_default());
            let (stop, target) = (order["target"].take(), order["stop"].take());
            order["strategy"] = name.into();
            order["side"] = if buys { "SHORT" } else { "LONG" }.into();
            order["entry"] = if buys { bid } else { ask }.into();
            (order["stop"], order["target"], order["flipped"]) = (stop, target, true.into());
        }
    }
    Ok(found.into())
}

// ------------------------------------------------------------------------------------------------------------------ wallet
const TABLES: &str = "CREATE TABLE IF NOT EXISTS intraday(id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL);
     CREATE TABLE IF NOT EXISTS intraday_trades(id INTEGER PRIMARY KEY, run TEXT NOT NULL, data TEXT NOT NULL)";

/// The wallet as it is stored, if there is one.
pub fn wallet(db: &Connection) -> Result<Option<Row>> {
    let made = "SELECT 1 FROM sqlite_master WHERE type='table' AND name='intraday'";
    if db.query_row(made, [], |_| Ok(())).optional()?.is_none() {
        return Ok(None);
    }
    let found: Option<String> = db.query_row("SELECT data FROM intraday", [], |r| r.get(0)).optional()?;
    found.map(|data| parse(&data)).transpose()
}

fn write(book: &Book, wallet: Row) -> Result<()> {
    book.db.execute("INSERT OR REPLACE INTO intraday VALUES(1,?)", params![dumps(&wallet.into())])?;
    Ok(())
}

fn needed(book: &Book) -> Step<Row> {
    wallet(book.db)?.map_or_else(|| refuse("There is no intraday book"), Ok)
}

fn held(w: &mut Row) -> Result<&mut Row> {
    w.get_mut("held").and_then(Value::as_object_mut).ok_or_else(|| Error("The book has no positions".into()))
}

pub fn set<const N: usize>(row: &mut Row, values: [(&str, Value); N]) {
    row.extend(values.map(|(key, value)| (key.to_owned(), value)));
}

pub fn add(row: &mut Row, key: &str, amount: f64) -> Result<()> {
    let sum = f(row, key)? + amount;
    row.insert(key.into(), sum.into());
    Ok(())
}

fn sign(lot: &Row) -> Result<f64> {
    side(text(lot, "side")?)
}

pub fn side(name: &str) -> Result<f64> {
    match name {
        "LONG" => Ok(1.0),
        "SHORT" => Ok(-1.0),
        _ => Err(Error(format!("Unknown side {name}"))),
    }
}

fn each(w: &Row, value: impl Fn(&Row) -> Result<f64>) -> Result<f64> {
    let lots = object(get(w, "held")?)?.values();
    Ok(py_sum(lots.map(|lot| value(object(lot)?)).collect::<Result<Vec<_>>>()?))
}

fn gains(w: &Row) -> Result<f64> {
    each(w, |lot| Ok(sign(lot)? * (f(lot, "mark")? - f(lot, "entry")?) * shares(lot)? as f64))
}

fn worth(w: &Row) -> Result<f64> {
    Ok(f(w, "cash")? + gains(w)?)
}

fn roll(w: &mut Row, today: &str) -> Result<()> {
    if text(w, "day")? != today {
        let opening = worth(w)?;
        set(w, [("day", today.into()), ("opening", opening.into()), ("entries", 0.into())]);
    }
    Ok(())
}

/// Buys from the asks (sign 1) or sells into the bids (sign -1), never beyond `limit`.
pub fn take(side: &[(f64, i64)], shares: i64, sign: f64, limit: Option<f64>) -> Option<(i64, f64)> {
    let mirrored: Levels = side.iter().map(|(price, size)| (sign * price, *size)).collect();
    walk(&mirrored, shares, limit.map_or(f64::INFINITY, |l| sign * l)).map(|(done, price)| (done, sign * price))
}

pub fn start(book: &Book, budget: f64, shorts: bool) -> Step<()> {
    let most = book.start()?.f();
    if !(50_000.0..=most).contains(&budget) {
        return refuse(format!("The book needs between Rs 50,000 and Rs {most:.0}"));
    }
    if wallet(book.db)?.is_some_and(|w| !truthy(w.get("stopped")) || truthy(w.get("held"))) {
        return refuse("The intraday book is already running");
    }
    book.db.execute_batch(TABLES)?;
    let fresh = json!({"budget": budget, "cash": budget, "charges": 0.0, "started": book.now.iso(), "stopped": false,
                       "shorts": shorts, "guard": true, "peak": budget, "day": "", "opening": budget, "entries": 0, "held": {},
                       "days": []});
    write(book, object(&fresh)?.clone())?;
    Ok(book.event("IntradayStart", "", &json!({"budget": budget, "shorts": shorts}))?)
}

pub fn switch(book: &Book, name: &str, on: bool) -> Step<()> {
    let mut w = needed(book)?;
    match name {
        "shorts" | "guard" | "flip" => w.insert(name.into(), on.into()),
        "resume" => {
            let value = worth(&w)?;
            w.insert("peak".into(), value.into())
        }
        "stop" => w.insert("stopped".into(), true.into()),
        _ => return refuse("Unknown switch"),
    };
    write(book, w)?;
    Ok(book.event("IntradaySwitch", "", &json!({"name": name, "on": on}))?)
}

/// Marks a position to be closed at the next price.
pub fn close(book: &Book, symbol: &str) -> Step<()> {
    let mut w = needed(book)?;
    let Some(lot) = held(&mut w)?.get_mut(symbol).and_then(Value::as_object_mut) else {
        return refuse(format!("{symbol} is not in the intraday book"));
    };
    lot.insert("why".into(), "manual".into());
    write(book, w)?;
    Ok(book.event("IntradayClose", symbol, &json!({}))?)
}

struct Past {
    symbol: String,
    net: f64,
    stopped: bool,
    age: f64,
}

/// The latest closed trades, newest first.
fn past(book: &Book) -> Result<Vec<Past>> {
    let mut query = book.db.prepare("SELECT data FROM intraday_trades ORDER BY id DESC LIMIT 200")?;
    let rows = query.query_map([], |r| r.get::<_, String>(0))?;
    rows.map(|row| {
        let t = parse(&row?)?;
        let age = book.now.since(Moment::parse(text(&t, "closed")?)?);
        Ok(Past { symbol: text(&t, "symbol")?.into(), net: f(&t, "net")?, stopped: text(&t, "why")? == "stop", age })
    })
    .collect()
}

/// `{"result": ...}` with APPROVED, DUPLICATE or the vetoes. An approval brings the order as a second gate tests it: a short
/// sale as its mirror image, and as cash what the free margin can buy. Without a decision nothing is written.
pub fn enter(book: &Book, body: &Row) -> Step<Value> {
    let row = |key: &str| object(get(body, key)?);
    let (order, market, rules) = (row("order")?, row("market")?, row("rules")?);
    let decision = body.get("decision").and_then(Value::as_object);
    let (symbol, name) = (text(order, "symbol")?, text(order, "side")?);
    let sign = side(name)?;
    let (opens, closes) = if sign > 0.0 { (Side::Buy, Side::Sell) } else { (Side::Sell, Side::Buy) };
    let mut w = needed(book)?;
    let bar = get(order, "bar")?;
    let key = format!("intraday:{symbol}:{}", bar.as_str().map_or_else(|| dumps(bar), str::to_owned));
    if book.db.query_row("SELECT 1 FROM seen WHERE key=?", [&key], |_| Ok(())).optional()?.is_some() {
        return Ok(json!({"result": "DUPLICATE"}));
    }
    roll(&mut w, &book.today())?;
    let (mut price, stop, target) = (f(order, "entry")?, f(order, "stop")?, f(order, "target")?);
    let (value, session, past) = (worth(&w)?, book.calendar.session(book.now.unix()), past(book)?);
    let minute = (ist(book.now.unix()).1 / 60.0) as i64;
    let last = past.iter().find(|t| t.symbol == symbol);
    let manual = order.get("inr").filter(|v| truthy(Some(v))).and_then(Value::as_f64);
    let sector = market.get("sector").unwrap_or(&Value::Null);
    let lots = object(get(&w, "held")?)?;
    let same = lots.values().filter(|lot| lot.get("sector") == Some(sector)).count();
    let known = truthy(Some(sector)) && sector != "General";
    let limit = |key: &str| f(rules, key);
    let limits = Limits {
        risk_fraction: limit("risk_fraction")?,
        position_cap: limit("position_cap")?,
        participation: limit("participation")?,
        daily_cap: limit("daily_cap")? as i64,
        open_cap: limit("open_cap")? as usize,
        sector_cap: limit("sector_cap")? as usize,
        stop_floor: f(row("risk")?, "stop_floor")?,
    };
    let entries = f(&w, "entries")? as i64;
    let paper = active(&controls(book.db)?) && !truthy(w.get("stopped"));
    let intraday = session.open && minute < book.calendar.mis_cutoff;
    // The rules for purchases judge what the signal asked for, also when the book does the opposite.
    let flipped = truthy(order.get("flipped"));
    let buys = (sign > 0.0) != flipped;
    let (hoped, feared) = if flipped { (stop - price, price - target) } else { (target - price, price - stop) };
    let reward = hoped >= limit("long_reward_risk")? * feared;
    let mut rulings = vec![
        (paper, "INACTIVE"),
        (intraday, "SESSION"),
        (value > f(&w, "opening")? * (1.0 - limit("loss_limit")?), "DAY_LOSS"),
        (value > f(&w, "peak")? * (1.0 - limit("drawdown_limit")?), "DRAWDOWN"),
        (sign > 0.0 || truthy(w.get("shorts")), "SHORTS_OFF"),
        (sign > 0.0 || truthy(market.get("leverage")), "SHORT_NOT_ALLOWED"),
        (!lots.contains_key(symbol), "ALREADY_HELD"),
        (lots.len() < limits.open_cap, "OPEN_CAP"),
        (known && same < limits.sector_cap, "SECTOR_CAP"),
        (entries < limits.daily_cap, "DAILY_CAP"),
        (last.is_none_or(|t| t.net >= 0.0 || t.age > 3600.0), "LOSS_COOLDOWN"),
        (!truthy(w.get("guard")) || past.iter().filter(|t| t.stopped && t.age < 4.0 * 3600.0).count() < 3, "STOP_GUARD"),
        (!buys || manual.is_some() || minute < minutes(text(rules, "last_long")?)?, "LATE_LONG"),
        (!buys || manual.is_some() || reward, "REWARD_RISK"),
    ];
    let broken = |rulings: &[(bool, &'static str)]| rulings.iter().filter(|(ok, _)| !ok).map(|(_, why)| *why).collect::<Vec<_>>();
    let Some(decision) = decision else {
        return Ok(json!({"result": broken(&rulings).join(",")}));
    };
    book.db.execute("INSERT INTO seen VALUES(?)", [&key])?;
    book.event("IntradayDebate", symbol, &decision.clone().into())?;
    let figure = |key: &str| market.get(key).and_then(Value::as_f64);
    let (low, high) = (figure("lower").unwrap_or(0.0), figure("upper").unwrap_or(0.0));
    let (risk, gain) = (sign * (price - stop), sign * (target - price));
    let controlled =
        truthy(market.get("fresh")) && !truthy(market.get("exclusions")) && market.get("halted") == Some(&false.into());
    let bracket = 0.0 < low && low <= stop.min(target) && stop.max(target) <= high && risk > 0.0 && gain > 0.0;
    let agreed = decision.get("verdict") == Some(&"APPROVE".into())
        && decision.get("conviction").and_then(Value::as_f64).is_some_and(|c| c >= 6.0);
    rulings.extend([
        (controlled, "MARKET_CONTROLS"),
        (bracket, "BAND_OR_BRACKET"),
        (risk >= price * limits.stop_floor - 1e-9, "STOP_FLOOR"),
        (agreed, "DEBATE"),
        (!truthy(decision.get("meta_veto")), "META_LABEL_SKIP"),
        (lots.is_empty() || figure("max_correlation").is_some_and(|c| c < 0.85), "CORRELATION"),
    ]);
    let mut vetoes = broken(&rulings);
    let (mut quantity, mut fee, mut leverage, mut checked) = (0, 0.0, 1.0, Value::Null);
    if vetoes.is_empty() {
        leverage = figure("leverage").unwrap_or(1.0).clamp(1.0, 5.0);
        let margins = each(&w, |lot| f(lot, "margin"))?;
        let money = f(&w, "cash")? + gains(&w)?.min(0.0) - margins;
        let room = value * limit("max_exposure")? - each(&w, |lot| Ok(shares(lot)? as f64 * f(lot, "mark")?))?;
        let adv = figure("adv").ok_or_else(|| Error("No turnover".into()))?;
        let multiplier = figure("multiplier").ok_or_else(|| Error("No multiplier".into()))?.clamp(0.0, 1.0);
        let sized = |price: f64| {
            let cap = (value * limits.risk_fraction / (sign * (price - stop)))
                .min(value * limits.position_cap / price)
                .min(room / price)
                .min(adv * limits.participation / price)
                .min(money * leverage / price);
            (manual.map_or(cap, |inr| cap.min(inr / price)).max(0.0) * multiplier).floor() as i64
        };
        let offers = levels(market.get(if sign > 0.0 { "asks" } else { "bids" }))?;
        let wanted = sized(price);
        let shown = take(&offers, wanted, sign, Some(price * (1.0 + sign * SLIP))).filter(|_| wanted > 0);
        if wanted > 0 && shown.is_none() {
            vetoes.push("ORDER_BOOK");
        }
        quantity = shown.map_or(0, |(most, average)| most.min(sized(average)));
        if let Some((_, average)) = take(&offers, quantity, sign, None).filter(|_| quantity > 0) {
            price = average;
            let charge = |n: i64| if n > 0 { book.fees.total(Product::Intraday, opens, price, n) } else { 0.0 };
            fee = charge(quantity);
            while quantity > 0 && quantity as f64 * price / leverage + fee > money {
                quantity -= 1;
                fee = charge(quantity);
            }
        }
        if quantity == 0 && vetoes.is_empty() {
            vetoes.push("MARGIN");
        }
        if quantity > 0 {
            let back = book.fees.total(Product::Intraday, closes, target, quantity);
            if sign * (target - price) * (quantity as f64) < 3.0 * (fee + back) {
                vetoes.push("TARGET_BELOW_COSTS");
            }
        }
        if vetoes.is_empty() {
            let mirror =
                Order { price, stop: price - sign * (price - stop), target: price + sign * (target - price), wanted: None };
            let facts = Facts {
                open: lots.len(),
                sector: Some(same),
                entries_today: entries,
                nav: value,
                cash: money * leverage,
                adv,
                ..Facts::default()
            };
            vetoes = gate::broken(&mirror, &facts, &limits, quantity, fee);
            checked = json!({"entry": price, "stop": mirror.stop, "target": mirror.target, "qty": quantity, "nav": value,
                             "cash": facts.cash, "adv": adv, "open": lots.len()});
        }
    }
    let mut verdict = json!({"strategy": get(order, "strategy")?, "side": name, "vetoes": vetoes, "qty": if vetoes.is_empty() { quantity } else { 0 }});
    // The OCaml gate's opinion on exactly this order. It can only add a veto.
    if let Some(second) = body.get("second").and_then(Value::as_object).filter(|_| vetoes.is_empty()) {
        let status = text(second, "status")?;
        let status = if status == "agree" && second.get("qty") != Some(&quantity.into()) { "outdated" } else { status };
        verdict["ocaml"] = status.into();
        if status == "blocked" {
            vetoes.push("OCAML_GATE");
            verdict["vetoes"] = json!(vetoes);
            verdict["qty"] = 0.into();
        }
    }
    book.event("IntradayDecision", symbol, &verdict)?;
    if !vetoes.is_empty() {
        write(book, w)?;
        return Ok(json!({"result": vetoes.join(",")}));
    }
    add(&mut w, "cash", -fee)?;
    add(&mut w, "charges", fee)?;
    w.insert("entries".into(), (entries + 1).into());
    let lot = json!({"side": name, "qty": quantity, "entry": price, "stop": stop, "target": target, "leverage": leverage,
                     "margin": quantity as f64 * price / leverage, "fee": fee, "mark": price, "stamp": book.now.unix(),
                     "sector": sector, "strategy": get(order, "strategy")?, "opened": book.now.iso(), "cover": get(order, "cover")?,
                     "why": ""});
    held(&mut w)?.insert(symbol.into(), lot);
    write(book, w)?;
    let action = if sign > 0.0 { "BUY" } else { "SELL" };
    let fill = json!({"side": action, "price": price, "qty": quantity, "strategy": get(order, "strategy")?});
    book.event("IntradayFill", symbol, &fill)?;
    Ok(json!({"result": "APPROVED", "order": checked}))
}

/// Marks the positions and closes what is due into the visible order books. The answer is the number of fills.
pub fn trade(book: &Book, body: &Row) -> Step<i64> {
    let (quotes, books) = (object(get(body, "quotes")?)?, object(get(body, "books")?)?);
    let (today, moment) = (book.today(), book.now.unix());
    let mut w = needed(book)?;
    if !active(&controls(book.db)?) || !book.market_open() {
        return Ok(0);
    }
    roll(&mut w, &today)?;
    let square_off = (ist(moment).1 / 60.0) as i64 >= book.calendar.mis_flat;
    let mut filled = 0;
    for (symbol, lot) in object(get(&w, "held")?)?.clone() {
        let Some(q) = quotes.get(&symbol).and_then(Value::as_object) else { continue };
        let (mut lot, stamp) = (object(&lot)?.clone(), f(q, "stamp")?);
        if !(0.0..=30.0).contains(&(moment - stamp)) || stamp < f(&lot, "stamp")? {
            continue;
        }
        let (sign, price, target) = (sign(&lot)?, f(q, "price")?, f(&lot, "target")?);
        set(&mut lot, [("mark", price.into()), ("stamp", get(q, "stamp")?.clone())]);
        let why = if !text(&lot, "why")?.is_empty() {
            text(&lot, "why")?.to_owned()
        } else if sign * (price - f(&lot, "stop")?) <= 0.0 {
            "stop".into()
        } else if sign * (price - target) >= 0.0 {
            "target".into()
        } else if square_off || text(&lot, "opened")?.get(..10) != Some(today.as_str()) {
            "square_off".into()
        } else if book.now.since(Moment::parse(text(&lot, "cover")?)?) >= 0.0 {
            "time".into()
        } else {
            String::from(if truthy(w.get("stopped")) { "stopped" } else { "" })
        };
        // It stays due when the price comes back; a target is only a limit.
        if why != "target" {
            lot.insert("why".into(), why.as_str().into());
        }
        let (side, closes, action) = if sign > 0.0 { ("bids", Side::Sell, "SELL") } else { ("asks", Side::Buy, "BUY") };
        let offers = levels(books.get(&symbol).and_then(|b| b.get(side)))?;
        let quantity = shares(&lot)?;
        let done = if why.is_empty() { None } else { take(&offers, quantity, -sign, (why == "target").then_some(target)) };
        let Some((sold, price)) = done else {
            held(&mut w)?.insert(symbol, lot.into());
            continue;
        };
        let fee = book.fees.total(Product::Intraday, closes, price, sold);
        let part = |key: &str| -> Result<f64> { Ok(f(&lot, key)? * sold as f64 / quantity as f64) };
        let (paid, blocked) = (part("fee")?, part("margin")?);
        let gross = sign * (price - f(&lot, "entry")?) * sold as f64;
        add(&mut w, "cash", gross - fee)?;
        add(&mut w, "charges", fee)?;
        let closed = json!({"symbol": symbol, "side": get(&lot, "side")?, "strategy": get(&lot, "strategy")?,
                            "sector": get(&lot, "sector")?, "qty": sold, "entry": get(&lot, "entry")?, "exit": price, "stop": get(&lot, "stop")?,
                            "target": get(&lot, "target")?, "gross": gross, "charges": paid + fee, "net": gross - fee - paid, "why": why, "opened": get(&lot, "opened")?,
                            "closed": book.now.iso()});
        let row = params![text(&w, "started")?, dumps(&closed)];
        book.db.execute("INSERT INTO intraday_trades(run,data) VALUES(?,?)", row)?;
        add(&mut lot, "fee", -paid)?;
        add(&mut lot, "margin", -blocked)?;
        lot.insert("qty".into(), (quantity - sold).into());
        if sold == quantity {
            held(&mut w)?.shift_remove(&symbol);
        } else {
            held(&mut w)?.insert(symbol.clone(), lot.into());
        }
        filled += 1;
        book.event("IntradayFill", &symbol, &json!({"side": action, "price": price, "qty": sold, "why": why}))?;
    }
    let value = worth(&w)?;
    let peak = f(&w, "peak")?.max(value);
    w.insert("peak".into(), peak.into());
    let days = w.get_mut("days").and_then(Value::as_array_mut).ok_or_else(|| Error("The book has no days".into()))?;
    if days.last().is_some_and(|d| d[0] == today.as_str()) {
        days.pop();
    }
    days.push(json!([today, value]));
    write(book, w)?;
    Ok(filled)
}
