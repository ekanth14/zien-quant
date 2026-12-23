//! Read-only market data from the user's broker (`providers/`). Python resolves instruments, keeps the answers and falls back
//! to its own version when the core fails; a broker's refusal is an answer, so it is not asked twice.
//!
//! Keys come from the environment. No answer, error text or log contains one.
use serde_json::{Map, Value, json};
use std::collections::HashMap;
use std::env;
use std::sync::Mutex;
use std::time::{Duration, Instant};

use crate::budget::Timer;
use crate::clock::{iso, ist};
use crate::listing::Row;
use crate::net::{self, Answer, Trouble};
use crate::python::{Num, dumps, truthy};
use crate::{Error, Request, Result};

mod angel;
mod dhan;
mod fyers;
mod upstox;
mod yahoo;

const AGENT: &str = "Mozilla/5.0 (ZILLERS India research terminal)";
const LARGEST: usize = 20_000_000;
/// Every other call only reads, so it may be sent again.
const LOGINS: [&str; 2] = ["/generateAccessToken", "/loginByPassword"];

pub enum Stop {
    /// The broker's answer is no, or there is none. The kind tells Python which exception to raise.
    Failed { kind: &'static str, text: String },
    /// The core itself failed: Python takes over.
    Core(Error),
}

pub type Reply<T> = std::result::Result<T, Stop>;

impl From<Error> for Stop {
    fn from(e: Error) -> Self {
        Self::Core(e)
    }
}

impl From<rusqlite::Error> for Stop {
    fn from(e: rusqlite::Error) -> Self {
        Self::Core(e.into())
    }
}

pub fn fail<T>(text: impl Into<String>) -> Reply<T> {
    Err(Stop::Failed { kind: "provider", text: text.into() })
}

/// An answer without the parts it must have.
fn unreadable(name: &str) -> Stop {
    Stop::Failed { kind: "provider", text: format!("{name} returned an unreadable response") }
}

/// `text[:80]`.
fn short(text: &str) -> String {
    text.chars().take(80).collect()
}

/// `str(first or second or default)[:80]` for a broker's explanation.
fn explained(d: &Value, keys: &[&str], default: &str) -> String {
    let found = keys.iter().map(|k| &d[*k]).find(|v| truthy(Some(v)));
    short(&found.map_or_else(|| default.to_owned(), |v| v.as_str().map_or_else(|| v.to_string(), str::to_owned)))
}

/// An environment variable; an empty one counts as missing.
fn key(name: &str) -> Option<String> {
    env::var(name).ok().filter(|v| !v.is_empty())
}

fn needed(name: &str) -> Reply<String> {
    key(name).map_or_else(|| fail(format!("{name} is missing in .env")), Ok)
}

/// `float(v)`.
fn float(v: &Value) -> Option<f64> {
    v.as_f64().or_else(|| v.as_str()?.trim().parse().ok())
}

/// `int(v)`.
fn whole(v: &Value) -> Option<i64> {
    v.as_i64().or_else(|| v.as_f64().map(|x| x as i64)).or_else(|| v.as_str()?.trim().parse().ok())
}

fn list(v: &Value) -> &[Value] {
    v.as_array().map_or(&[], Vec::as_slice)
}

/// Daily bars are kept under 09:15 IST of their session.
fn daily_stamp(ts: f64) -> i64 {
    crate::clock::at(ist(ts).0, 9 * 60 + 15)
}

/// `strftime("%Y-%m-%d %H:%M:%S")`, IST.
fn local_time(ts: f64) -> String {
    let (day, seconds) = ist(ts);
    let s = seconds as i64;
    format!("{} {:02}:{:02}:{:02}", iso(day), s / 3600, s / 60 % 60, s % 60)
}

/// At most one call every `gap` seconds in this process.
struct Limiter(Mutex<Option<Instant>>);

impl Limiter {
    const fn new() -> Self {
        Self(Mutex::new(None))
    }

    fn wait(&self, timer: &Timer, gap: f64) {
        let now = Instant::now();
        let start = {
            let mut next = self.0.lock().unwrap_or_else(|e| e.into_inner());
            let start = next.map_or(now, |at| at.max(now));
            *next = Some(start + Duration::from_secs_f64(gap));
            start
        };
        timer.wait((start - now).as_secs_f64());
    }
}

/// One request of Python's: what it asks for, and the clock that its calls wait by.
struct Job<'a> {
    request: &'a Request,
    timer: Timer,
}

impl Job<'_> {
    fn field(&self, key: &str) -> &Value {
        &self.request.body[key]
    }

    fn text(&self, key: &str) -> Result<&str> {
        self.field(key).as_str().ok_or_else(|| Error(format!("Request has no {key}")))
    }

    fn number(&self, key: &str) -> Result<f64> {
        self.field(key).as_f64().ok_or_else(|| Error(format!("Request has no {key}")))
    }

    /// The period of a history request.
    fn period(&self) -> Result<(f64, f64)> {
        Ok((self.number("start")?, self.number("end")?))
    }

    /// [ticker, the broker's own name for it or null if it has none].
    fn instruments(&self) -> Result<Vec<(&str, Option<&str>)>> {
        list(self.field("instruments"))
            .iter()
            .map(|pair| Ok((pair[0].as_str().ok_or_else(|| Error("An instrument has no ticker".into()))?, pair[1].as_str())))
            .collect()
    }

    /// `http_json`.
    fn json(&self, name: &str, method: &str, url: &str, headers: &[(&str, &str)], body: Option<&Value>) -> Reply<Value> {
        let body = body.map(dumps);
        let mut all = vec![("Accept", "application/json"), ("User-Agent", AGENT)];
        all.extend_from_slice(headers);
        if body.is_some() {
            all.push(("Content-Type", "application/json"));
        }
        let call = net::Call {
            method,
            url,
            headers: &all,
            body: body.as_deref(),
            timeout: 15.0,
            limit: LARGEST,
            repeatable: !LOGINS.iter().any(|path| url.contains(path)),
        };
        match net::send(&call) {
            Ok(Answer { status: 200..300, body }) => serde_json::from_slice(&body).map_err(|_| unreadable(name)),
            Ok(Answer { status, .. }) => {
                Err(Stop::Failed { kind: refusal(status), text: format!("{name} rejected the request (HTTP {status})") })
            }
            Err(Trouble::TooLarge) => fail(format!("{name} response too large")),
            Err(trouble) => fail(format!("{name} connection failed ({})", trouble.name())),
        }
    }

    /// Quotes in batches: `ask` gets the broker's names of one batch and answers by name.
    fn quotes(&self, batch: usize, ask: impl Fn(&[&str]) -> Reply<HashMap<String, Quote>>) -> Reply<Value> {
        let mut out = Row::new();
        for part in self.instruments()?.chunks(batch) {
            let known: Vec<&str> = part.iter().filter_map(|(_, id)| *id).collect();
            if known.is_empty() {
                continue;
            }
            let found = ask(&known)?;
            for (ticker, id) in part {
                let Some(quote) = id.and_then(|id| found.get(id)) else { continue };
                if let Some(price) = quote.price.as_f64().filter(|p| *p > 0.0) {
                    let (stamp, change, volume) = (&quote.stamp, &quote.change, &quote.volume);
                    let row = json!({"price": price, "stamp": stamp, "change": change, "volume": volume});
                    out.insert((*ticker).to_owned(), row);
                }
            }
        }
        Ok(out.into())
    }
}

/// How a call's error status reads in `Stop::Failed`.
fn refusal(status: u16) -> &'static str {
    match status {
        401 | 403 => "auth",
        429 => "limit",
        _ => "provider",
    }
}

struct Quote {
    price: Value,
    stamp: Value,
    change: Value,
    volume: Value,
}

/// `dict.fromkeys(names)`.
fn unique<'a>(names: &[&'a str]) -> Vec<&'a str> {
    let mut out: Vec<&str> = Vec::with_capacity(names.len());
    for name in names {
        if !out.contains(name) {
            out.push(name);
        }
    }
    out
}

/// (price, quantity) of one side of an order book.
fn side(levels: &Value, quantity: &str) -> Option<Vec<(f64, i64)>> {
    let priced = list(levels).iter().filter(|x| float(&x["price"]).is_some_and(|p| p > 0.0));
    priced.map(|x| Some((float(&x["price"])?, whole(&x[quantity])?))).collect()
}

/// What the fleet needs of an order book.
fn book(bids: &[(f64, i64)], asks: &[(f64, i64)], lower: f64, upper: f64, name: &str) -> Reply<Value> {
    let (Some(&(bid, _)), Some(&(ask, _))) = (bids.first(), asks.first()) else {
        return fail(format!("One-sided or crossed {name} order book"));
    };
    if bid >= ask {
        return fail(format!("One-sided or crossed {name} order book"));
    }
    let mid = (bid + ask) / 2.0;
    let worth = |side: &[(f64, i64)], near: &dyn Fn(f64) -> bool| {
        Num::sum(side.iter().filter(|(p, _)| near(*p)).map(|(p, q)| Num::Float(p * *q as f64)))
    };
    let (bought, sold) = (worth(bids, &|p| p >= mid * 0.998), worth(asks, &|p| p <= mid * 1.002));
    let (b, s) = (bought.f(), sold.f());
    let depth = if s < b { sold } else { bought };
    let imbalance = if b + s != 0.0 { json!((b - s) / (b + s)) } else { Value::Null };
    Ok(json!({"lower": lower, "upper": upper, "bid": bid, "ask": ask, "spread": (ask - bid) / mid,
              "depth": depth.json(), "imbalance": imbalance, "bids": bids, "asks": asks}))
}

/// The order book and circuit limits of a quote. An unknown limit is stored as 0 or 1e12, "not at a limit".
fn book_of(row: &Value, lower: &str, upper: &str, name: &str) -> Reply<Value> {
    let sides = side(&row["depth"]["buy"], "quantity").zip(side(&row["depth"]["sell"], "quantity"));
    let (bids, asks) = sides.ok_or_else(|| unreadable(name))?;
    let limit = |key: &str, unknown: f64| if truthy(row.get(key)) { float(&row[key]) } else { Some(unknown) };
    let limits = limit(lower, 0.0).zip(limit(upper, 1e12));
    let (lower, upper) = limits.ok_or_else(|| unreadable(name))?;
    book(&bids, &asks, lower, upper, name)
}

fn bar(t: i64, prices: [&Value; 4], volume: &Value) -> Option<Value> {
    let [o, h, l, c] = prices;
    let v = if truthy(Some(volume)) { float(volume)? } else { 0.0 };
    Some(json!({"t": t, "o": o, "h": h, "l": l, "c": c, "v": v}))
}

/// Answers `{"value": ...}` or `{"failed": text, "kind": ...}`.
pub fn call(request: &Request) -> Result<Value> {
    let job = Job { request, timer: Timer::new(request) };
    let answer = match job.text("provider")? {
        "FYERS" => fyers::run(&job),
        "DHAN" => dhan::run(&job),
        "ANGEL" => angel::run(&job),
        "UPSTOX" => upstox::run(&job),
        "YAHOO" => yahoo::run(&job),
        other => Err(Error(format!("Unknown provider {other}")).into()),
    };
    let mut out = Map::new();
    match answer {
        Ok(value) => out.insert("value".into(), value),
        Err(Stop::Failed { kind, text }) => {
            out.insert("kind".into(), kind.into());
            out.insert("failed".into(), text.into())
        }
        Err(Stop::Core(e)) => return Err(e),
    };
    if job.field("waiting").is_number() {
        out.insert("held_back".into(), json!(*job.timer.held_back.borrow())); // for the tests
    }
    Ok(out.into())
}

fn unknown(op: &str) -> Stop {
    Error(format!("Unknown broker operation {op}")).into()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn order_book() {
        let Ok(b) = book(&[(99.9, 100), (99.8, 50), (90.0, 1000)], &[(100.1, 80)], 0.0, 1e12, "X") else { panic!() };
        assert_eq!((b["bid"].as_f64(), b["ask"].as_f64()), (Some(99.9), Some(100.1)));
        assert_eq!(b["depth"].as_f64(), Some(100.1 * 80.0)); // the smaller side; far levels do not count
        for (bids, asks) in [(vec![(100.0, 1)], vec![(99.0, 1)]), (vec![], vec![(99.0, 1)]), (vec![(1.0, 1)], vec![])] {
            assert!(matches!(book(&bids, &asks, 0.0, 1.0, "X"), Err(Stop::Failed { .. })));
        }
    }

    #[test]
    fn numbers_as_text() {
        assert_eq!((float(&json!(" 12.5 ")), float(&json!("x")), float(&Value::Null)), (Some(12.5), None, None));
        assert_eq!((whole(&json!(12.9)), whole(&json!("12"))), (Some(12), Some(12)));
        assert_eq!(unique(&["a", "b", "a"]), ["a", "b"]);
    }
}
