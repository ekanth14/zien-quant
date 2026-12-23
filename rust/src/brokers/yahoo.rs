//! Yahoo Finance (`providers/yahoo.py`): no account, prices may be delayed.
use serde_json::{Value, json};
use std::collections::HashMap;

use super::{Job, Limiter, Quote, Reply, Stop, bar, daily_stamp, fail, list, unique, unreadable};
use crate::clock::ist;
use crate::net;
use crate::python::truthy;

const API: &str = "https://query1.finance.yahoo.com";
const GAP: f64 = 0.5;

static PACE: Limiter = Limiter::new();

pub fn run(job: &Job) -> Reply<Value> {
    match job.text("op")? {
        "quotes" => job.quotes(20, |names| quotes(job, &unique(names))),
        "history" => history(job),
        op => Err(super::unknown(op)),
    }
}

fn get(job: &Job, path: &str) -> Reply<Value> {
    job.json("Yahoo", "GET", &format!("{API}{path}"), &[], None)
}

fn quote_of(meta: &Value) -> Option<Quote> {
    let some = |key: &str| meta.get(key).filter(|v| truthy(Some(v)));
    let (price, stamp) = (some("regularMarketPrice")?.clone(), some("regularMarketTime")?.clone());
    let previous = some("chartPreviousClose").or_else(|| some("previousClose")).and_then(Value::as_f64);
    let change = price.as_f64().zip(previous).map(|(price, previous)| (price / previous - 1.0) * 100.0);
    Some(Quote { price, stamp, change: json!(change), volume: meta["regularMarketVolume"].clone() })
}

fn quotes(job: &Job, names: &[&str]) -> Reply<HashMap<String, Quote>> {
    PACE.wait(&job.timer, GAP);
    let query = net::query(&[("symbols", &names.join(",")), ("range", "1d"), ("interval", "5m")], "^,");
    let few = names.len() <= 3;
    let d = match get(job, &format!("/v7/finance/spark?{query}")) {
        // A few stocks can be asked for one by one instead.
        Err(Stop::Failed { kind: "provider", .. }) if few => Value::Null,
        other => other?,
    };
    let mut out = HashMap::new();
    for item in list(&d["spark"]["result"]) {
        let Some(name) = item["symbol"].as_str().filter(|n| names.contains(n)) else { continue };
        out.extend(quote_of(&item["response"][0]["meta"]).map(|quote| (name.to_owned(), quote)));
    }
    if !few {
        return Ok(out);
    }
    for name in names {
        if out.contains_key(*name) {
            continue;
        }
        PACE.wait(&job.timer, GAP);
        let chart = match get(job, &format!("/v8/finance/chart/{}?interval=1m&range=1d", net::quote(name, "^._"))) {
            Err(Stop::Failed { .. }) if !out.is_empty() => break,
            other => other?,
        };
        let meta = &chart["chart"]["result"][0]["meta"];
        if meta["symbol"] == *name {
            out.extend(quote_of(meta).map(|quote| ((*name).to_owned(), quote)));
        }
    }
    Ok(out)
}

fn history(job: &Job) -> Reply<Value> {
    let ((start, end), tf) = (job.period()?, job.number("tf")? as i64);
    let (interval, days) = match tf {
        1 => ("1m", 7.0),
        5 => ("5m", 59.0),
        15 => ("15m", 59.0),
        60 => ("60m", 720.0),
        1440 => ("1d", 20_000.0),
        _ => return fail(format!("Yahoo has no {tf}-minute candles")),
    };
    PACE.wait(&job.timer, GAP);
    let whole = |ts: f64| (ts as i64).to_string();
    let (from, to) = (whole(start.max(end - days * 86_400.0)), whole(end));
    let query = net::query(&[("interval", interval), ("period1", &from), ("period2", &to), ("includePrePost", "false")], "");
    let name = net::quote(job.text("instrument")?, "^._");
    let d = get(job, &format!("/v8/finance/chart/{name}?{query}"))?;
    let result = &d["chart"]["result"][0];
    let columns = &result["indicators"]["quote"][0];
    let mut rows = Vec::new();
    for (i, t) in list(&result["timestamp"]).iter().enumerate() {
        let t = t.as_i64().ok_or_else(|| unreadable("Yahoo"))?;
        if tf < 1440 && !on_grid(job, t, tf) {
            continue;
        }
        let cell = |key: &str| columns[key].get(i).ok_or_else(|| unreadable("Yahoo"));
        let prices = [cell("open")?, cell("high")?, cell("low")?, cell("close")?];
        if prices.iter().any(|v| v.is_null()) {
            continue;
        }
        let stamp = if tf >= 1440 { daily_stamp(t as f64) } else { t };
        rows.push(bar(stamp, prices, cell("volume")?).ok_or_else(|| unreadable("Yahoo"))?);
    }
    Ok(rows.into())
}

/// Yahoo adds bars at odd moments, such as the last trade. Only whole bars of the session count.
fn on_grid(job: &Job, t: i64, tf: i64) -> bool {
    let calendar = &job.request.calendar;
    let (day, seconds) = ist(t as f64);
    if !calendar.knows(day) {
        return true;
    }
    let session = calendar.session(t as f64);
    let (minute, rest) = (seconds as i64 / 60, seconds as i64 % 60);
    session.open && rest == 0 && minute + tf <= session.end && (minute - session.start) % tf == 0
}
