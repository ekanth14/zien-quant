//! The Big Player Bot (`bigplayer.py`): seven rules answer the radar's strongest alerts, each with pretend money of its own.
use rusqlite::{Connection, OptionalExtension, params};
use serde_json::{Value, json};

use crate::clock::ist;
use crate::intraday::{add, f, grid, minutes, set, side, take};
use crate::ledger::{Book, Step, active, controls, get, object, parse, refuse, shares, text};
use crate::listing::Row;
use crate::money::{Product, Side};
use crate::orderbook::levels;
use crate::python::{Moment, dumps, truthy};
use crate::stats::py_sum;
use crate::{Error, Result};

/// Whose wallets these are. The fast desk (`fast.py`) keeps its rules' money with the same code.
pub struct Bot {
    table: &'static str,
    journal: &'static str,
    name: &'static str,
}

const BIG_PLAYER: Bot = Bot { table: "bigplayer", journal: "BigPlayer", name: "The Big Player Bot" };
const FAST: Bot = Bot { table: "fast", journal: "Fast", name: "The fast desk" };

/// The bot that the request's `rules` belong to.
pub fn bot(body: &Row) -> Result<&'static Bot> {
    match text(object(get(body, "rules")?)?, "bot")? {
        "bigplayer" => Ok(&BIG_PLAYER),
        "fast" => Ok(&FAST),
        other => Err(Error(format!("Unknown bot {other}"))),
    }
}

/// What is stored, if the bot was ever started.
pub fn wallet(db: &Connection, bot: &Bot) -> Result<Option<Row>> {
    let made = "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?";
    if db.query_row(made, [bot.table], |_| Ok(())).optional()?.is_none() {
        return Ok(None);
    }
    let found: Option<String> = db.query_row(&format!("SELECT data FROM {}", bot.table), [], |r| r.get(0)).optional()?;
    found.map(|data| parse(&data)).transpose()
}

fn write(book: &Book, bot: &Bot, wallet: Row) -> Result<()> {
    book.db.execute(&format!("INSERT OR REPLACE INTO {} VALUES(1,?)", bot.table), params![dumps(&wallet.into())])?;
    Ok(())
}

fn needed(book: &Book, bot: &Bot) -> Step<Row> {
    wallet(book.db, bot)?.map_or_else(|| refuse(format!("{} has not been started", bot.name)), Ok)
}

fn inner<'a>(row: &'a mut Row, key: &str) -> Result<&'a mut Row> {
    row.get_mut(key).and_then(Value::as_object_mut).ok_or_else(|| Error(format!("The bot has no {key}")))
}

fn each(r: &Row, value: impl Fn(&Row) -> Result<f64>) -> Result<f64> {
    let lots = object(get(r, "held")?)?.values();
    Ok(py_sum(lots.map(|lot| value(object(lot)?)).collect::<Result<Vec<_>>>()?))
}

fn gains(r: &Row) -> Result<f64> {
    each(r, |lot| Ok(side(text(lot, "side")?)? * (f(lot, "mark")? - f(lot, "entry")?) * shares(lot)? as f64))
}

fn worth(r: &Row) -> Result<f64> {
    Ok(f(r, "cash")? + gains(r)?)
}

fn roll(w: &mut Row, today: &str) -> Result<()> {
    if text(w, "day")? != today {
        w.insert("day".into(), today.into());
        for r in inner(w, "rules")?.values_mut().filter_map(Value::as_object_mut) {
            let opening = worth(r)?;
            r.insert("opening".into(), opening.into());
        }
    }
    Ok(())
}

pub fn start(book: &Book, bot: &Bot, budget: f64, rules: &Row) -> Step<()> {
    let most = book.start()?.f();
    if !(50_000.0..=most).contains(&budget) {
        return refuse(format!("Each rule needs between Rs 50,000 and Rs {most:.0}"));
    }
    if let Some(w) = wallet(book.db, bot)? {
        let holds = object(get(&w, "rules")?)?.values().any(|r| truthy(r.get("held")));
        if !truthy(w.get("stopped")) || holds {
            return refuse(format!("{} is already running", bot.name));
        }
    }
    let table = bot.table;
    book.db.execute_batch(&format!(
        "CREATE TABLE IF NOT EXISTS {table}(id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL);
         CREATE TABLE IF NOT EXISTS {table}_trades(id INTEGER PRIMARY KEY, run TEXT NOT NULL, data TEXT NOT NULL)"
    ))?;
    let mut fresh = Row::new();
    for rule in listed(rules)? {
        let own = json!({"cash": budget, "charges": 0.0, "opening": budget, "held": {}, "days": []});
        fresh.insert(text(object(rule)?, "key")?.into(), own);
    }
    let w = json!({"budget": budget, "started": book.now.iso(), "stopped": false, "day": "", "rules": fresh});
    write(book, bot, object(&w)?.clone())?;
    Ok(book.event(&format!("{}Start", bot.journal), "", &json!({"budget": budget}))?)
}

/// No new trades; what is held is sold at the next price.
pub fn stop(book: &Book, bot: &Bot) -> Step<()> {
    let mut w = needed(book, bot)?;
    w.insert("stopped".into(), true.into());
    write(book, bot, w)?;
    Ok(book.event(&format!("{}Stop", bot.journal), "", &json!({}))?)
}

fn listed(rules: &Row) -> Result<&Vec<Value>> {
    get(rules, "rules")?.as_array().ok_or_else(|| Error("The bot has no rules".into()))
}

/// The side (1 to buy first, -1 to sell first) and the stop as a part of the price, or why the rule leaves this alert alone.
fn sign_of(rule: &Row, found: &Row) -> Result<std::result::Result<(f64, f64), &'static str>> {
    let figure = |row: &Row, key: &str| row.get(key).and_then(Value::as_f64);
    // The fast desk: `found` says which of its signals fired, and to which side.
    if let Some(signal) = rule.get("signal").and_then(Value::as_str) {
        let up = found.get("signals").and_then(|s| s.get(signal)).and_then(Value::as_f64).unwrap_or(0.0);
        if up == 0.0 || figure(rule, "side").is_some_and(|side| side != up) {
            return Ok(Err("NO_SIGNAL"));
        }
        if up * figure(found, "lean").unwrap_or(0.0) < figure(rule, "lean").unwrap_or(f64::NEG_INFINITY) {
            return Ok(Err("BOOK_AGAINST"));
        }
        let Some(range) = figure(found, "range").filter(|x| *x != 0.0) else { return Ok(Err("NO_DATA")) };
        return Ok(Ok((up, f(rule, "stop_ranges")? * range)));
    }
    let direction = text(found, "side")?;
    let up = if direction == "buying" { 1.0 } else { -1.0 };
    if rule.get("only").and_then(Value::as_str).is_some_and(|only| only != direction) {
        return Ok(Err("OTHER_DIRECTION"));
    }
    let range = figure(found, "range").filter(|x| *x != 0.0);
    if rule.contains_key("stop_ranges") && range.is_none() {
        return Ok(Err("NO_DATA"));
    }
    if let Some(clue) = rule.get("clue").and_then(Value::as_str) {
        let base = figure(found, if clue == "beyond_average" { "average" } else { "open" }).filter(|x| *x != 0.0);
        let value = match (clue, base, range) {
            ("smooth", ..) => figure(found, "smooth"),
            (_, Some(base), Some(range)) => Some((f(found, "price")? / base - 1.0) / range),
            _ => None,
        };
        let Some(value) = value.map(|v| up * v) else { return Ok(Err("NO_DATA")) };
        let least = figure(rule, "at_least").unwrap_or(f64::NEG_INFINITY);
        if value < least || value >= figure(rule, "below").unwrap_or(f64::INFINITY) {
            return Ok(Err("CONDITION"));
        }
    }
    let away = match (rule.get("stop"), range) {
        (None, Some(range)) => f(rule, "stop_ranges")? * range,
        _ => f(rule, "stop")?,
    };
    Ok(Ok((if truthy(rule.get("follow")) { up } else { -up }, away)))
}

/// `{rule: what it did}`; empty when this alert has had its answer already.
pub fn alert(book: &Book, bot: &Bot, body: &Row) -> Step<Value> {
    let row = |key: &str| object(get(body, key)?);
    let (found, market, rules) = (row("alert")?, row("market")?, row("rules")?);
    let (symbol, moment) = (text(found, "symbol")?, book.now.unix());
    let mut w = needed(book, bot)?;
    let key = format!("{}:{symbol}:{}", bot.table, get(found, "t")?);
    if book.db.query_row("SELECT 1 FROM seen WHERE key=?", [&key], |_| Ok(())).optional()?.is_some() {
        return Ok(json!({}));
    }
    book.db.execute("INSERT INTO seen VALUES(?)", [&key])?;
    roll(&mut w, &book.today())?;
    let limit = |key: &str| f(rules, key);
    let figure = |key: &str| market.get(key).and_then(Value::as_f64).unwrap_or(0.0);
    let (bids, asks) = (levels(market.get("bids"))?, levels(market.get("asks"))?);
    let (bid, ask) = bids.first().zip(asks.first()).map_or((0.0, 0.0), |(b, a)| (b.0, a.0));
    let bar = rules.get("bar").and_then(Value::as_f64).unwrap_or(900.0);
    let age = moment - f(found, "t")? - bar;
    let late = !book.market_open() || (ist(moment).1 / 60.0) as i64 >= minutes(text(rules, "last_entry")?)?;
    let sound = truthy(market.get("fresh")) && !truthy(market.get("exclusions")) && market.get("halted") == Some(&false.into());
    let general = [
        (active(&controls(book.db)?) && !truthy(w.get("stopped")), "INACTIVE"),
        (!late, "TOO_LATE"),
        ((0.0..=limit("window")?).contains(&age), "TOO_SLOW"),
        (sound, "MARKET_CONTROLS"),
        (truthy(market.get("leverage")), "NOT_INTRADAY"),
        (0.0 < bid && bid < ask, "ORDER_BOOK"),
        (ask / bid - 1.0 <= limit("max_spread")?, "SPREAD"),
    ];
    let general = general.iter().find(|(ok, _)| !ok).map(|(_, why)| *why);
    let mut answers = Row::new();
    for rule in listed(rules)? {
        let rule = object(rule)?;
        let name = text(rule, "key")?;
        // A rule added after the start begins with the next one.
        let Some(r) = inner(&mut w, "rules")?.get_mut(name).and_then(Value::as_object_mut) else { continue };
        let answer = answer(book, rule, r, found, general, [&bids, &asks], [figure("lower"), figure("upper")], rules)?;
        if answer != "NO_SIGNAL" {
            answers.insert(name.into(), answer.into());
        }
    }
    let answers = Value::from(answers);
    let noted = json!({"t": get(found, "t")?, "side": get(found, "side")?, "price": get(found, "price")?, "answers": answers});
    book.event(&format!("{}Alert", bot.journal), symbol, &noted)?;
    write(book, bot, w)?;
    Ok(answers)
}

#[allow(clippy::too_many_arguments)]
fn answer(
    book: &Book,
    rule: &Row,
    r: &mut Row,
    found: &Row,
    general: Option<&'static str>,
    [bids, asks]: [&Vec<(f64, i64)>; 2],
    [lower, upper]: [f64; 2],
    rules: &Row,
) -> Result<String> {
    let limit = |key: &str| f(rules, key);
    let (symbol, value, wish) = (text(found, "symbol")?, worth(r)?, sign_of(rule, found)?);
    let lots = object(get(r, "held")?)?;
    let own = [
        (lots.contains_key(symbol), "ALREADY_HELD"),
        (lots.len() as f64 >= limit("open_cap")?, "OPEN_CAP"),
        (value <= f(r, "opening")? * (1.0 - limit("loss_limit")?), "DAY_LOSS"),
    ];
    let (sign, away) = match (general, wish) {
        (_, Err("NO_SIGNAL")) => return Ok("NO_SIGNAL".into()),
        (Some(why), _) | (None, Err(why)) => return Ok(why.into()),
        (None, Ok(wish)) => wish,
    };
    if let Some((_, why)) = own.iter().find(|(broken, _)| *broken) {
        return Ok((*why).into());
    }
    let (bid, ask) = (bids[0].0, asks[0].0);
    let (name, best, offers) = if sign > 0.0 { ("LONG", ask, asks) } else { ("SHORT", bid, bids) };
    let (opens, closes) = if sign > 0.0 { (Side::Buy, Side::Sell) } else { (Side::Sell, Side::Buy) };
    let (slip, now) = (limit("slippage")?, book.now);
    let free = f(r, "cash")? + gains(r)?.min(0.0) - each(r, |lot| Ok(shares(lot)? as f64 * f(lot, "entry")?))?;
    // Allowed, and what one share loses at the stop.
    let (risk, loss) = (value * limit("risk_fraction")?, best * (away + slip) + (ask - bid) / 2.0);
    let visible = |side: &[(f64, i64)]| side.iter().map(|(_, size)| size).sum::<i64>();
    let seen = visible(bids).min(visible(asks)) as f64;
    let whole = |shares: f64| shares.max(0.0).floor() as i64;
    let charge = |side, price, quantity| book.fees.total(Product::Intraday, side, price, quantity);
    let most = (risk / loss).min(value * limit("position_cap")? / best).min(free / best).min(seen * limit("book_share")?);
    let mut quantity = whole(most);
    if quantity > 0 {
        let fees = py_sum([charge(opens, best, quantity), charge(closes, best, quantity)]);
        quantity = whole((quantity as f64).min((risk - fees) / loss).min((free - fees) / best));
    }
    let Some((_, average)) = take(offers, quantity, sign, None).filter(|_| quantity > 0) else { return Ok("NO_ROOM".into()) };
    let entry = grid(average * (1.0 + sign * slip), sign > 0.0);
    let stop = grid(entry * (1.0 - sign * away), sign < 0.0);
    let part = |key: &str| rule.get(key).and_then(Value::as_f64);
    let aim = part("target_stops").map(|stops| stops * away).or(part("target"));
    let target = aim.map(|t| grid(entry * (1.0 + sign * t), sign > 0.0));
    let other = target.unwrap_or(stop);
    if !(0.0 < lower && lower <= stop.min(other) && stop.max(other) <= upper) {
        return Ok("BAND".into());
    }
    let mut until = now.at_minute(book.calendar.mis_flat);
    if let Some(limit) = rule.get("minutes").and_then(Value::as_i64) {
        let hour = now.plus_minutes(limit);
        until = if until.since(hour) > 0.0 { hour } else { until };
    }
    let fee = charge(opens, entry, quantity);
    add(r, "cash", -fee)?;
    add(r, "charges", fee)?;
    let lot = json!({"side": name, "qty": quantity, "entry": entry, "stop": stop, "target": target, "until": until.iso(), "fee": fee,
                     "mark": entry, "stamp": now.unix(), "opened": now.iso(), "alert": get(found, "t")?, "why": ""});
    inner(r, "held")?.insert(symbol.into(), lot);
    Ok(format!("{name} {quantity}"))
}

/// Marks every position and closes what is due into the visible order books. The answer is the number of fills.
pub fn trade(book: &Book, bot: &Bot, body: &Row) -> Step<i64> {
    let (quotes, books) = (object(get(body, "quotes")?)?, object(get(body, "books")?)?);
    let (today, moment, slip) = (book.today(), book.now.unix(), f(object(get(body, "rules")?)?, "slippage")?);
    let mut w = needed(book, bot)?;
    if !active(&controls(book.db)?) || !book.market_open() {
        return Ok(0);
    }
    roll(&mut w, &today)?;
    let square_off = (ist(moment).1 / 60.0) as i64 >= book.calendar.mis_flat;
    let (stopped, run) = (truthy(w.get("stopped")), text(&w, "started")?.to_owned());
    let mut filled = 0;
    for (rule, r) in inner(&mut w, "rules")?.iter_mut() {
        let r = r.as_object_mut().ok_or_else(|| Error("A rule has no money".into()))?;
        for (symbol, lot) in object(get(r, "held")?)?.clone() {
            let Some(q) = quotes.get(&symbol).and_then(Value::as_object) else { continue };
            let (mut lot, stamp) = (object(&lot)?.clone(), f(q, "stamp")?);
            if !(0.0..=30.0).contains(&(moment - stamp)) || stamp < f(&lot, "stamp")? {
                continue;
            }
            let (sign, price) = (side(text(&lot, "side")?)?, f(q, "price")?);
            let target = lot.get("target").and_then(Value::as_f64);
            set(&mut lot, [("mark", price.into()), ("stamp", get(q, "stamp")?.clone())]);
            let why = if !text(&lot, "why")?.is_empty() {
                text(&lot, "why")?
            } else if sign * (price - f(&lot, "stop")?) <= 0.0 {
                "stop"
            } else if target.is_some_and(|t| sign * (price - t) >= 0.0) {
                "target"
            } else if square_off || text(&lot, "opened")?.get(..10) != Some(today.as_str()) {
                "square_off"
            } else if book.now.since(Moment::parse(text(&lot, "until")?)?) >= 0.0 {
                "time"
            } else if stopped {
                "stopped"
            } else {
                ""
            }
            .to_owned();
            let limit = target.filter(|_| why == "target");
            // It stays due when the price comes back; a target is only a limit.
            if limit.is_none() {
                lot.insert("why".into(), why.as_str().into());
            }
            let (shown, closes) = if sign > 0.0 { ("bids", Side::Sell) } else { ("asks", Side::Buy) };
            let offers = levels(books.get(&symbol).and_then(|b| b.get(shown)))?;
            let quantity = shares(&lot)?;
            let done = if why.is_empty() { None } else { take(&offers, quantity, -sign, limit) };
            let Some((sold, average)) = done else {
                inner(r, "held")?.insert(symbol, lot.into());
                continue;
            };
            let price = limit.unwrap_or_else(|| grid(average * (1.0 - sign * slip), sign < 0.0));
            let fee = book.fees.total(Product::Intraday, closes, price, sold);
            let paid = f(&lot, "fee")? * sold as f64 / quantity as f64;
            let gross = sign * (price - f(&lot, "entry")?) * sold as f64;
            add(r, "cash", gross - fee)?;
            add(r, "charges", fee)?;
            let closed = json!({"rule": rule, "symbol": symbol, "side": get(&lot, "side")?, "qty": sold, "entry": get(&lot, "entry")?,
                                "exit": price, "stop": get(&lot, "stop")?, "target": get(&lot, "target")?, "gross": gross,
                                "charges": paid + fee, "net": gross - fee - paid, "why": why, "alert": get(&lot, "alert")?,
                                "opened": get(&lot, "opened")?, "closed": book.now.iso()});
            let into = format!("INSERT INTO {}_trades(run,data) VALUES(?,?)", bot.table);
            book.db.execute(&into, params![run, dumps(&closed)])?;
            add(&mut lot, "fee", -paid)?;
            lot.insert("qty".into(), (quantity - sold).into());
            if sold == quantity {
                inner(r, "held")?.shift_remove(&symbol);
            } else {
                inner(r, "held")?.insert(symbol, lot.into());
            }
            filled += 1;
        }
        let value = worth(r)?;
        let days = r.get_mut("days").and_then(Value::as_array_mut).ok_or_else(|| Error("A rule has no days".into()))?;
        if days.last().is_some_and(|d| d[0] == today.as_str()) {
            days.pop();
        }
        days.push(json!([today, value]));
    }
    write(book, bot, w)?;
    Ok(filled)
}
