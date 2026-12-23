//! Upstox (`providers/upstox.py`).
use serde_json::{Value, json};
use std::collections::HashMap;

use super::angel::candle;
use super::{Job, Limiter, Quote, Reply, book_of, explained, fail, key, list, unique, unreadable};
use crate::clock::{iso, ist};
use crate::net;
use crate::python::{Moment, truthy};

const API: &str = "https://api.upstox.com";
const MARKET: &str = "/v2/market/status/NSE";

static PACE: Limiter = Limiter::new();

pub fn run(job: &Job) -> Reply<Value> {
    match job.text("op")? {
        "quotes" => job.quotes(400, |ids| quotes(job, ids)),
        "depth" => {
            let id = job.text("instrument")?;
            let Some(row) = full(job, &[id])?.remove(id) else { return fail("Upstox returned no depth") };
            book_of(&row, "lower_circuit_limit", "upper_circuit_limit", "Upstox")
        }
        "history" => history(job),
        "halted" => {
            let state = get(job, MARKET)?["status"].as_str().unwrap_or_default().to_uppercase();
            let open = ["NORMAL_OPEN", "OPEN"].contains(&state.as_str());
            Ok(if state.is_empty() { Value::Null } else { (!open).into() })
        }
        "status" => {
            get(job, MARKET)?;
            Ok(json!({"valid": true, "realtime": true, "provider": "UPSTOX", "expires": null}))
        }
        op => Err(super::unknown(op)),
    }
}

fn get(job: &Job, path: &str) -> Reply<Value> {
    let token = key("UPSTOX_ANALYTICS_TOKEN").or_else(|| key("UPSTOX_ACCESS_TOKEN"));
    let Some(token) = token else { return fail("Upstox token missing in .env: UPSTOX_ANALYTICS_TOKEN") };
    let bearer = format!("Bearer {token}");
    let mut d = job.json("Upstox", "GET", &format!("{API}{path}"), &[("Authorization", &bearer)], None)?;
    if d["status"] != "success" {
        return fail(format!("Upstox: {}", explained(&d["errors"][0], &["message"], "request refused")));
    }
    Ok(d["data"].take())
}

fn full(job: &Job, ids: &[&str]) -> Reply<HashMap<String, Value>> {
    let query = net::query(&[("instrument_key", &unique(ids).join(","))], "|,");
    let data = get(job, &format!("/v2/market-quote/quotes?{query}"))?;
    let rows = data.as_object().into_iter().flatten();
    Ok(rows.filter_map(|(_, r)| Some((r["instrument_token"].as_str()?.to_owned(), r.clone()))).collect())
}

/// Milliseconds as text or number, or a time with zone.
fn trade_time(r: &Value) -> Option<f64> {
    let v = ["last_trade_time", "timestamp"].iter().map(|k| &r[*k]).find(|v| truthy(Some(v)))?;
    let text = v.as_str().map_or_else(|| v.to_string(), str::to_owned);
    text.parse::<u64>().map(|ms| ms as f64 / 1000.0).ok().or_else(|| Moment::parse(&text).ok().map(Moment::unix))
}

fn quotes(job: &Job, ids: &[&str]) -> Reply<HashMap<String, Quote>> {
    let quote = |r: Value| {
        let moved = r["last_price"].as_f64().zip(r["net_change"].as_f64());
        let change = moved.filter(|(price, c)| price - c != 0.0).map(|(price, c)| c / (price - c) * 100.0);
        Quote { price: r["last_price"].clone(), stamp: json!(trade_time(&r)), change: json!(change), volume: r["volume"].clone() }
    };
    Ok(full(job, ids)?.into_iter().map(|(id, r)| (id, quote(r))).collect())
}

fn history(job: &Job) -> Reply<Value> {
    let ((start, end), tf) = (job.period()?, job.number("tf")? as i64);
    let (unit, n, span) = match tf {
        1 | 5 | 15 => ("minutes", tf, 28),
        60 => ("hours", 1, 88),
        1440 => ("days", 1, 3600),
        _ => return fail(format!("Upstox has no {tf}-minute candles")),
    };
    let id = net::quote(job.text("instrument")?, "");
    let mut rows = Vec::new();
    let mut read = |path: String| -> Reply<()> {
        PACE.wait(&job.timer, 0.25);
        for row in list(&get(job, &path)?["candles"]) {
            rows.push(candle(row, tf).ok_or_else(|| unreadable("Upstox"))?);
        }
        Ok(())
    };
    let (mut day, last) = (ist(start).0, ist(end).0);
    while day < last {
        let until = (last - 1).min(day + span);
        read(format!("/v3/historical-candle/{id}/{unit}/{n}/{}/{}", iso(until), iso(day)))?;
        day = until + 1;
    }
    if tf < 1440 {
        read(format!("/v3/historical-candle/intraday/{id}/{unit}/{n}"))?; // today's bars
    }
    Ok(rows.into())
}
