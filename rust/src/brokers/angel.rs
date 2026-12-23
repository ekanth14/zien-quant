//! Angel One SmartAPI (`providers/angel.py`).
use serde_json::{Value, json};
use std::collections::HashMap;
use std::sync::Mutex;

use super::{
    Job, Limiter, Quote, Reply, bar, book_of, daily_stamp, explained, fail, list, local_time, needed, unique, unreadable,
};
use crate::clock::{at, parse_day};
use crate::crypto::totp;
use crate::python::{Moment, truthy};

const API: &str = "https://apiconnect.angelone.in";
const NAME: &str = "Angel One";
/// A login lasts until midnight; it is renewed after six hours.
const LOGIN_LASTS: f64 = 6.0 * 3600.0;

/// (token, time of login) by connection. Kept in memory only.
static LOGINS: Mutex<Option<HashMap<i64, (String, f64)>>> = Mutex::new(None);
static PACE: Limiter = Limiter::new();

pub fn run(job: &Job) -> Reply<Value> {
    match job.text("op")? {
        "quotes" => job.quotes(50, |ids| quotes(job, ids)),
        "depth" => {
            let id = job.text("instrument")?;
            let Some(row) = full(job, &[id])?.remove(id) else { return fail("Angel One returned no depth") };
            book_of(&row, "lowerCircuit", "upperCircuit", NAME)
        }
        "history" => history(job),
        "status" => {
            let (_, since) = login(job)?;
            Ok(json!({"valid": true, "realtime": true, "provider": "ANGEL", "expires": since + LOGIN_LASTS}))
        }
        op => Err(super::unknown(op)),
    }
}

fn post(job: &Job, path: &str, token: Option<&str>, body: &Value) -> Reply<Value> {
    let (app, bearer) = (needed("ANGEL_API_KEY")?, format!("Bearer {}", token.unwrap_or_default()));
    let mut headers = vec![
        ("X-PrivateKey", app.as_str()),
        ("X-UserType", "USER"),
        ("X-SourceID", "WEB"),
        ("X-ClientLocalIP", "127.0.0.1"),
        ("X-ClientPublicIP", "127.0.0.1"),
        ("X-MACAddress", "00:00:00:00:00:00"),
    ];
    if token.is_some() {
        headers.push(("Authorization", &bearer));
    }
    job.json(NAME, "POST", &format!("{API}{path}"), &headers, Some(body))
}

fn login(job: &Job) -> Reply<(String, f64)> {
    let connection = job.number("connection")? as i64;
    let mut logins = LOGINS.lock().unwrap_or_else(|e| e.into_inner());
    let logins = logins.get_or_insert_default();
    let now = job.timer.now();
    if let Some(known) = logins.get(&connection).filter(|(_, since)| now - since < LOGIN_LASTS) {
        return Ok(known.clone());
    }
    let code = totp(&needed("ANGEL_TOTP_SECRET")?, now)?;
    let body = json!({"clientcode": needed("ANGEL_CLIENT_CODE")?, "password": needed("ANGEL_PIN")?, "totp": code});
    let d = post(job, "/rest/auth/angel-user/v1/loginByPassword", None, &body)?;
    let token = d["data"]["jwtToken"].as_str().filter(|t| !t.is_empty() && truthy(d.get("status")));
    let Some(token) = token else {
        return fail(format!("Angel One login failed: {}", explained(&d, &["message"], "check client code, PIN and TOTP")));
    };
    let new = (token.to_owned(), job.timer.now());
    logins.insert(connection, new.clone());
    Ok(new)
}

fn ask(job: &Job, path: &str, body: &Value) -> Reply<Value> {
    let mut d = post(job, path, Some(&login(job)?.0), body)?;
    if !truthy(d.get("status")) {
        return fail(format!("Angel One: {}", explained(&d, &["message", "errorcode"], "request refused")));
    }
    Ok(d["data"].take())
}

fn full(job: &Job, ids: &[&str]) -> Reply<HashMap<String, Value>> {
    let body = json!({"mode": "FULL", "exchangeTokens": {"NSE": unique(ids)}});
    let data = ask(job, "/rest/secure/angelbroking/market/v1/quote/", &body)?;
    let known = list(&data["fetched"]).iter().filter_map(|r| Some((r["symbolToken"].as_str()?, r)));
    Ok(known.map(|(id, r)| (id.to_owned(), r.clone())).collect())
}

/// `strptime(text, "%d-%b-%Y %H:%M:%S")`, IST.
fn feed_time(text: &str) -> Option<f64> {
    const MONTHS: [&str; 12] = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
    let (date, time) = text.split_once(' ')?;
    let &[d, name, y] = &date.split('-').collect::<Vec<_>>()[..] else { return None };
    let month = MONTHS.iter().position(|m| *m == name.to_lowercase())? + 1;
    let day = parse_day(&format!("{y:0>4}-{month:02}-{d:0>2}")).ok()?;
    let clock = time.split(':').map(|p| p.parse::<i64>().ok()).collect::<Option<Vec<_>>>()?;
    let &[h, m, s] = &clock[..] else { return None };
    ((0..24).contains(&h) && (0..60).contains(&m) && (0..60).contains(&s)).then(|| (at(day, h * 60 + m) + s) as f64)
}

fn quotes(job: &Job, ids: &[&str]) -> Reply<HashMap<String, Quote>> {
    let quote = |r: Value| {
        let stamp = json!(r["exchFeedTime"].as_str().and_then(feed_time));
        let (change, volume) = (r["percentChange"].clone(), r["tradeVolume"].clone());
        Quote { price: r["ltp"].clone(), stamp, change, volume }
    };
    Ok(full(job, ids)?.into_iter().map(|(id, r)| (id, quote(r))).collect())
}

fn history(job: &Job) -> Reply<Value> {
    let ((mut from, end), tf) = (job.period()?, job.number("tf")? as i64);
    let (interval, days) = match tf {
        1 => ("ONE_MINUTE", 30.0),
        5 => ("FIVE_MINUTE", 100.0),
        15 => ("FIFTEEN_MINUTE", 200.0),
        60 => ("ONE_HOUR", 400.0),
        1440 => ("ONE_DAY", 2000.0),
        _ => return fail(format!("Angel One has no {tf}-minute candles")),
    };
    let mut rows = Vec::new();
    while from < end {
        let until = end.min(from + days * 86_400.0);
        PACE.wait(&job.timer, 1.0 / 2.5);
        let minute = |ts: f64| local_time(ts)[..16].to_owned();
        let body = json!({"exchange": "NSE", "symboltoken": job.text("instrument")?, "interval": interval,
                          "fromdate": minute(from), "todate": minute(until)});
        for row in list(&ask(job, "/rest/secure/angelbroking/historical/v1/getCandleData", &body)?) {
            rows.push(candle(row, tf).ok_or_else(|| unreadable(NAME))?);
        }
        from = until;
    }
    Ok(rows.into())
}

/// [time with zone, open, high, low, close, volume].
pub fn candle(row: &Value, tf: i64) -> Option<Value> {
    let t = Moment::parse(row[0].as_str()?).ok()?.unix();
    bar(if tf >= 1440 { daily_stamp(t) } else { t.floor() as i64 }, [&row[1], &row[2], &row[3], &row[4]], &row[5])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn times() {
        let day = parse_day("2026-11-20").unwrap();
        assert_eq!(feed_time("20-Nov-2026 15:29:59"), Some((at(day, 929) + 59) as f64));
        assert_eq!((feed_time("20-Foo-2026 15:29:59"), feed_time("")), (None, None));
        let row = json!(["2026-11-20T00:00:00+05:30", 1, 2, 0.5, 1.5, null]);
        let bar = candle(&row, 1440).unwrap();
        assert_eq!((bar["t"].as_i64(), bar["v"].as_f64()), (Some(at(day, 555)), Some(0.0)));
    }
}
