//! Dhan (`providers/dhan.py`). All ZILLERS processes share one pace and one login through `dhan.db`.
use rusqlite::{Connection, OptionalExtension, TransactionBehavior, params};
use serde_json::{Map, Value, json};
use std::collections::HashMap;
use std::path::Path;

use super::{Job, Quote, Reply, Stop, bar, book_of, daily_stamp, explained, fail, float, key, list, local_time, needed};
use crate::budget::shared;
use crate::clock::{at, iso, ist, parse_day};
use crate::crypto::totp;
use crate::net;
use crate::python::{dumps, truthy};

const API: &str = "https://api.dhan.co/v2";
const AUTH: &str = "https://auth.dhan.co/app/generateAccessToken";
const PLAN: &str = "web.dhan.co -> Profile -> Trading & Data APIs";
/// Seconds between calls, across every ZILLERS process.
const QUOTE_GAP: f64 = 1.05;
const DATA_GAP: f64 = 0.22;
/// A login is renewed half an hour before it expires.
const TOKEN_MARGIN: f64 = 1800.0;
const BATCH: usize = 1000;

pub fn run(job: &Job) -> Reply<Value> {
    match job.text("op")? {
        "quotes" => job.quotes(BATCH, |ids| quotes(job, ids)),
        "ohlc_rows" => ohlc_rows(job),
        "depth" => {
            let id = job.text("instrument")?;
            let row = full(job, &[id])?.remove(id);
            let Some(row) = row.filter(|r| truthy(Some(r))) else { return fail("Dhan returned no depth") };
            book_of(&row, "lower_circuit_limit", "upper_circuit_limit", "Dhan")
        }
        "history" => history(job),
        "status" => status(job),
        op => Err(super::unknown(op)),
    }
}

fn open(job: &Job) -> Reply<Connection> {
    let tables = "CREATE TABLE IF NOT EXISTS pace(kind TEXT PRIMARY KEY, next REAL);
                  CREATE TABLE IF NOT EXISTS login(k TEXT PRIMARY KEY, v TEXT);";
    Ok(shared(Path::new(job.text("db")?), tables)?)
}

fn pace(job: &Job, kind: &str) -> Reply<()> {
    let mut db = open(job)?;
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let next: Option<f64> = tx.query_row("SELECT next FROM pace WHERE kind=?", [kind], |r| r.get(0)).optional()?;
    let now = job.timer.now();
    let start = next.unwrap_or(0.0).max(now);
    let gap = if kind == "quote" { QUOTE_GAP } else { DATA_GAP };
    tx.execute("INSERT OR REPLACE INTO pace VALUES(?,?)", params![kind, start + gap])?;
    tx.commit()?;
    job.timer.wait(start - now);
    Ok(())
}

/// PIN and authenticator key, when Dhan's automatic login is set up.
fn automatic() -> Option<(String, String)> {
    key("DHAN_PIN").zip(key("DHAN_TOTP_SECRET"))
}

/// The shared automatic login, else the token from `.env`.
fn token(job: &Job, renew: bool) -> Reply<String> {
    let Some((pin, secret)) = automatic() else {
        return key("DHAN_ACCESS_TOKEN").map_or_else(|| fail("Dhan access token missing"), Ok);
    };
    let client = needed("DHAN_CLIENT_ID")?;
    let mut db = open(job)?;
    // The write lock is kept during the login: another process would end this one's session with its own.
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let saved: HashMap<String, String> = {
        let mut query = tx.prepare("SELECT k, v FROM login")?;
        query.query_map([], |r| Ok((r.get(0)?, r.get(1)?)))?.collect::<rusqlite::Result<_>>()?
    };
    let get = |k: &str| saved.get(k).map(String::as_str).unwrap_or_default();
    let left = get("expires").parse::<f64>().unwrap_or(0.0) - job.timer.now();
    if !renew && get("client") == client && !get("token").is_empty() && left > TOKEN_MARGIN {
        return Ok(get("token").to_owned());
    }
    let code = totp(&secret, job.timer.now())?;
    let query = net::query(&[("dhanClientId", &client), ("pin", &pin), ("totp", &code)], "");
    let d = job.json("Dhan login", "POST", &format!("{AUTH}?{query}"), &[], None)?;
    let Some(token) = d["accessToken"].as_str().filter(|t| !t.is_empty()) else {
        let why = explained(&d, &["message", "errorMessage"], "check client ID, PIN and TOTP");
        return fail(format!("Dhan login failed: {why}"));
    };
    let expires = parse_time(&d["expiryTime"]).unwrap_or(job.timer.now() + 23.0 * 3600.0);
    for (k, v) in [("client", client.as_str()), ("token", token), ("expires", &dumps(&expires.into()))] {
        tx.execute("INSERT OR REPLACE INTO login VALUES(?,?)", [k, v])?;
    }
    tx.commit()?;
    Ok(token.to_owned())
}

fn call(job: &Job, method: &str, path: &str, kind: &str, body: Option<&Value>) -> Reply<Value> {
    let mut renew = false;
    for attempt in 0..3 {
        pace(job, kind)?;
        let (token, client) = (token(job, renew)?, needed("DHAN_CLIENT_ID")?);
        renew = false;
        let headers = [("access-token", token.as_str()), ("client-id", client.as_str())];
        match job.json("Dhan", method, &format!("{API}{path}"), &headers, body) {
            // A rejected shared token: log in again once.
            Err(Stop::Failed { kind: "auth", .. }) if attempt == 0 && automatic().is_some() => renew = true,
            Err(Stop::Failed { kind: "auth", .. }) => {
                return fail(format!("Dhan rejected the token or the Data API plan is inactive ({PLAN})"));
            }
            Err(Stop::Failed { kind: "limit", .. }) if attempt < 2 => job.timer.hold_back(3.0 * f64::from(attempt + 1)),
            other => return other,
        }
    }
    fail("Dhan request failed")
}

/// Dhan's times: `dd/mm/yyyy HH:MM:SS` IST and variants, or Unix seconds. Its empty value is a date in 1980.
fn parse_time(v: &Value) -> Option<f64> {
    let digits = v.as_str().filter(|t| !t.is_empty() && t.bytes().all(|b| b.is_ascii_digit()));
    if let Some(ts) = v.as_f64().or_else(|| digits?.parse().ok()) {
        return Some(ts).filter(|t| *t > 1e9);
    }
    let (date, time) = v.as_str()?.split_once(' ')?;
    let numbers = |text: &str, sign: char| text.split(sign).map(|p| p.parse::<i64>().ok()).collect::<Option<Vec<_>>>();
    let year_first = date.find('-') == Some(4);
    let sign = if date.contains('/') { '/' } else { '-' };
    let &[a, m, b] = &numbers(date, sign)?[..] else { return None };
    let (y, d) = if year_first { (a, b) } else { (b, a) };
    let day = parse_day(&format!("{y:04}-{m:02}-{d:02}")).ok()?;
    let (clock, fraction) = match time.split_once('.') {
        Some((clock, fraction)) if year_first => (clock, format!("0.{fraction}").parse::<f64>().ok()?),
        _ => (time, 0.0),
    };
    let (h, min, s) = match numbers(clock, ':')?[..] {
        [h, m, s] => (h, m, s),
        [h, m] if sign == '/' => (h, m, 0),
        _ => return None,
    };
    let real = (0..24).contains(&h) && (0..60).contains(&min) && (0..60).contains(&s) && y > 2000;
    real.then(|| at(day, h * 60 + min) as f64 + s as f64 + fraction)
}

/// Raw quotes by instrument, "segment|id".
fn full(job: &Job, ids: &[&str]) -> Reply<HashMap<String, Value>> {
    let mut body: Map<String, Value> = Map::new();
    for id in ids {
        let parts = id.split_once('|').and_then(|(segment, id)| Some((segment, id.parse::<i64>().ok()?)));
        let (segment, id) = parts.ok_or_else(|| crate::Error("Not a Dhan instrument".into()))?;
        let entry = body.entry(segment).or_insert_with(|| json!([]));
        entry.as_array_mut().into_iter().for_each(|ids| ids.push(id.into()));
    }
    let d = call(job, "POST", "/marketfeed/quote", "quote", Some(&body.into()))?;
    let state = d.get("status").and_then(Value::as_str).unwrap_or("success").to_lowercase();
    if !["success", "ok"].contains(&state.as_str()) {
        return fail(format!("Dhan: {}", explained(&d, &["remarks", "errorMessage"], "quote refused")));
    }
    let mut out = HashMap::new();
    for (segment, rows) in d["data"].as_object().into_iter().flatten() {
        for (id, row) in rows.as_object().into_iter().flatten().filter(|(_, row)| row.is_object()) {
            out.insert(format!("{segment}|{id}"), row.clone());
        }
    }
    Ok(out)
}

fn previous_close(r: &Value) -> Option<f64> {
    let moved = r["last_price"].as_f64().zip(r["net_change"].as_f64()).map(|(price, change)| price - change);
    moved.filter(|p| *p > 0.0).or_else(|| r["ohlc"]["close"].as_f64().filter(|c| *c > 0.0))
}

fn quotes(job: &Job, ids: &[&str]) -> Reply<HashMap<String, Quote>> {
    let received = job.timer.now();
    let open = job.request.calendar.session(received).open;
    let quote = |r: Value| {
        // A live snapshot without a time of trade is stamped on receipt.
        let live = (open && truthy(r.get("volume"))).then_some(received);
        let change = r["last_price"].as_f64().zip(previous_close(&r)).map(|(price, prev)| (price / prev - 1.0) * 100.0);
        let stamp = json!(parse_time(&r["last_trade_time"]).or(live));
        Quote { price: r["last_price"].clone(), stamp, change: json!(change), volume: r["volume"].clone() }
    };
    Ok(full(job, ids)?.into_iter().map(|(id, r)| (id, quote(r))).collect())
}

/// Rows for the money-flow snapshots: price, open, high, low, previous close, average price, volume so far.
fn ohlc_rows(job: &Job) -> Reply<Value> {
    let mut out = Map::new();
    for part in job.instruments()?.chunks(BATCH) {
        let known: Vec<&str> = part.iter().filter_map(|(_, id)| *id).collect();
        if known.is_empty() {
            continue;
        }
        let found = full(job, &known)?;
        for (ticker, id) in part {
            let Some(r) = id.and_then(|id| found.get(id)) else { continue };
            let Some(price) = r["last_price"].as_f64().filter(|p| *p > 0.0) else { continue };
            let some = |v: &Value| if truthy(Some(v)) { v.clone() } else { Value::Null };
            let (o, average) = (&r["ohlc"], some(&r["average_price"]));
            let row =
                json!([price, some(&o["open"]), some(&o["high"]), some(&o["low"]), previous_close(r), average, r["volume"]]);
            out.insert((*ticker).to_owned(), row);
        }
    }
    Ok(out.into())
}

fn history(job: &Job) -> Reply<Value> {
    let (segment, id) = job.text("instrument")?.split_once('|').ok_or_else(|| crate::Error("Not a Dhan instrument".into()))?;
    let instrument = if segment == "IDX_I" { "INDEX" } else { "EQUITY" };
    let ((start, end), tf) = (job.period()?, job.number("tf")? as i64);
    let mut rows = Vec::new();
    if tf >= 1440 {
        let (mut day, last) = (ist(start).0, ist(end).0);
        while day <= last {
            let until = (last + 1).min(day + 365); // the end date itself is not included
            let body = json!({"securityId": id, "exchangeSegment": segment, "instrument": instrument, "expiryCode": 0,
                              "oi": false, "fromDate": iso(day), "toDate": iso(until)});
            read(&call(job, "POST", "/charts/historical", "data", Some(&body))?, true, &mut rows);
            day = until;
        }
        return Ok(rows.into());
    }
    if ![1, 5, 15, 25, 60].contains(&tf) {
        return fail(format!("Dhan has no {tf}-minute candles"));
    }
    let mut from = start;
    while from < end {
        let until = end.min(from + 89.0 * 86_400.0);
        let body = json!({"securityId": id, "exchangeSegment": segment, "instrument": instrument, "interval": tf.to_string(),
                          "oi": false, "fromDate": local_time(from), "toDate": local_time(until)});
        read(&call(job, "POST", "/charts/intraday", "data", Some(&body))?, false, &mut rows);
        from = until;
    }
    Ok(rows.into())
}

/// Dhan sends one list per column.
fn read(d: &Value, daily: bool, rows: &mut Vec<Value>) {
    let column = |key: &str| list(&d[key]);
    let columns = ["open", "high", "low", "close", "volume"].map(column);
    for (i, ts) in column("timestamp").iter().enumerate() {
        let values: Option<Vec<Value>> = columns.iter().map(|c| float(c.get(i)?).map(Value::from)).collect();
        let (Some(values), Some(ts)) = (values, float(ts)) else { continue };
        let [o, h, l, c, v] = &values[..] else { continue };
        rows.extend(bar(if daily { daily_stamp(ts) } else { ts as i64 }, [o, h, l, c], v));
    }
}

/// Token and Data API plan, from a call that has nothing to do with trading.
fn status(job: &Job) -> Reply<Value> {
    let d = call(job, "GET", "/profile", "data", None)?;
    let plan = d["dataPlan"].as_str().unwrap_or_default().to_lowercase();
    if !["", "active", "true"].contains(&plan.as_str()) {
        return fail(format!("Dhan Data API plan is not active ({PLAN})"));
    }
    Ok(json!({"valid": true, "realtime": true, "provider": "DHAN", "expires": parse_time(&d["tokenValidity"]),
              "data_plan": d["dataPlan"], "data_valid_until": d["dataValidity"]}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn times() {
        let expected = Some(at(parse_day("2026-11-20").unwrap(), 15 * 60 + 29) as f64 + 59.0);
        for text in ["20/11/2026 15:29:59", "2026-11-20 15:29:59", "20-11-2026 15:29:59"] {
            assert_eq!(parse_time(&json!(text)), expected, "{text}");
        }
        assert_eq!(parse_time(&json!("2026-11-20 15:29:59.5")), expected.map(|t| t + 0.5));
        assert_eq!(parse_time(&json!("20/11/2026 15:29")), expected.map(|t| t - 59.0));
        assert_eq!((parse_time(&json!(1_766_000_000)), parse_time(&json!("1766000000"))), (Some(1.766e9), Some(1.766e9)));
        for none in [json!(null), json!(""), json!(0), json!("01/01/1980 00:00:00"), json!("31/02/2026 10:00:00"), json!("soon")]
        {
            assert_eq!(parse_time(&none), None, "{none}");
        }
    }
}
