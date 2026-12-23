//! FYERS (`broker.py`, `fyers_history.py`).
use serde_json::{Value, json};

use super::{Job, Limiter, Reply, Stop, book, float, key, list, side, unknown, unreadable};
use crate::budget::{Limits, acquire, cooldown};
use crate::clock::ist;
use crate::crypto::base64url;
use crate::net::{self, Answer};

const API: &str = "https://api-t1.fyers.in/";
const NO_CONNECTION: &str = "FYERS connection or authorization failed";

static PACE: Limiter = Limiter::new();
static HISTORY_PACE: Limiter = Limiter::new();

pub fn run(job: &Job) -> Reply<Value> {
    match job.text("op")? {
        "call" => {
            let query: Vec<(&str, String)> = job.field("query").as_object().into_iter().flatten().map(argument).collect();
            get(job, job.text("path")?, &query)
        }
        "quotes" => quotes(job),
        "depth" => depth(job),
        "halted" => halted(job),
        "status" => {
            get(job, "api/v3/profile", &[])?;
            Ok(json!({"valid": true, "expires": expiry(&credentials()?.1)}))
        }
        "candles" => candles(job),
        op => Err(unknown(op)),
    }
}

fn argument<'a>((name, value): (&'a String, &Value)) -> (&'a str, String) {
    (name, value.as_str().map_or_else(|| value.to_string(), str::to_owned))
}

fn credentials() -> Reply<(String, String)> {
    let app = key("FYERS_APP_ID").or_else(|| key("FYERS_CLIENT_ID")).unwrap_or_default().trim().to_owned();
    let token = key("FYERS_ACCESS_TOKEN").unwrap_or_default().trim().to_owned();
    if app.is_empty() || token.is_empty() {
        let text = "Connect FYERS market data by setting FYERS_APP_ID and FYERS_ACCESS_TOKEN in the server's .env file.";
        return Err(Stop::Failed { kind: "not_configured", text: text.into() });
    }
    Ok((app, token))
}

/// When the token stops working, from its middle part.
fn expiry(token: &str) -> Option<i64> {
    let payload: Value = serde_json::from_slice(&base64url(token.split('.').nth(1)?)?).ok()?;
    super::whole(&payload["exp"])
}

fn take_slot(job: &Job, limits: &Limits) -> Reply<()> {
    match acquire(&job.timer, limits)? {
        Ok(_) => Ok(()),
        Err(text) => Err(Stop::Failed { kind: "budget", text }),
    }
}

/// Sends one call. Each one uses up a slot of the budget, so it is never repeated here.
fn send(url: &str, timeout: f64, limit: usize) -> Reply<Result<Answer, net::Trouble>> {
    let (app, token) = credentials()?;
    let sign_in = format!("{app}:{token}");
    let headers = [("Authorization", sign_in.as_str()), ("Accept", "application/json"), ("User-Agent", "ZienQuant/1.0")];
    Ok(net::send(&net::Call { method: "GET", url, headers: &headers, body: None, timeout, limit, repeatable: false }))
}

/// One call of the gateway, repeated after a pause when it was refused for its rate or the connection dropped. Python renews
/// a rejected token and asks again.
fn get(job: &Job, path: &str, query: &[(&str, String)]) -> Reply<Value> {
    let pairs: Vec<(&str, &str)> = query.iter().map(|(k, v)| (*k, v.as_str())).collect();
    let url = format!("{API}{path}{}{}", if pairs.is_empty() { "" } else { "?" }, net::query(&pairs, ""));
    // Data APIs share one budget with every other ZILLERS process.
    let limits = if path.starts_with("data/") { Some(Limits::parse(job.request)?) } else { None };
    let (mut limited, mut dropped) = (false, 0);
    let mut refused = 0;
    loop {
        credentials()?;
        PACE.wait(&job.timer, 1.1);
        if let Some(limits) = &limits {
            take_slot(job, limits)?;
        }
        let failure = match send(&url, 8.0, 4_000_000)? {
            Ok(Answer { status: 200..300, body }) => match serde_json::from_slice::<Value>(&body) {
                Ok(value) if value["s"] == "ok" => return Ok(value),
                Ok(_) => return refuse("gateway", "FYERS rejected the read-only request"),
                Err(_) => None,
            },
            Ok(Answer { status, .. }) => Some(status),
            Err(_) => None,
        };
        match (failure, &limits) {
            // Every process pauses, then this call tries once more. A second 429 means the daily limit or a block.
            (Some(429), Some(limits)) => {
                cooldown(limits, job.timer.now())?;
                if limited {
                    return refuse("gateway", format!("FYERS HTTP 429 on {path}"));
                }
                limited = true;
            }
            (Some(429), None) if refused < 3 => {
                job.timer.hold_back(5.0 * f64::from(1 << refused));
                refused += 1;
            }
            (Some(status), _) => {
                let kind = if matches!(status, 401 | 403) { "auth" } else { "gateway" };
                return refuse(kind, format!("FYERS HTTP {status} on {path}"));
            }
            // A dropped connection is usually momentary: two more tries.
            (None, _) if dropped < 2 => {
                dropped += 1;
                job.timer.hold_back(2.0 * f64::from(dropped));
            }
            (None, _) => return refuse("gateway", NO_CONNECTION),
        }
    }
}

fn refuse<T>(kind: &'static str, text: impl Into<String>) -> Reply<T> {
    Err(Stop::Failed { kind, text: text.into() })
}

fn quotes(job: &Job) -> Reply<Value> {
    let wanted: Vec<&str> = job.instruments()?.into_iter().map(|(ticker, _)| ticker).collect();
    let values = get(job, "data/quotes", &[("symbols", wanted.join(","))])?;
    let received = job.timer.now();
    let live = job.request.calendar.session(received).open;
    let mut out = serde_json::Map::new();
    for r in list(&values["d"]) {
        let Some(name) = r["n"].as_str().filter(|n| r["s"] == "ok" && wanted.contains(n)) else { continue };
        let v = &r["v"];
        let usable = |key: &str| float(&v[key]).filter(|x| x.is_finite() && *x > 0.0);
        let Some((price, mut stamp)) = usable("lp").zip(usable("tt")) else { continue };
        // `tt` is the trading date, not the time of the last trade. While the market is open the answer is a real-time
        // snapshot, so a stock that has traded today carries the time of the answer. Indices have no volume.
        let traded = v["volume"].as_f64().is_some_and(|n| n > 0.0) || name.ends_with("-INDEX");
        if live && stamp % 86_400.0 == 0.0 && ist(stamp).0 == ist(received).0 && traded {
            stamp = received;
        }
        let row = json!({"price": price, "stamp": stamp, "change": v["chp"], "volume": v["volume"]});
        out.insert(name.to_owned(), row);
    }
    Ok(out.into())
}

fn depth(job: &Job) -> Reply<Value> {
    let symbol = job.text("symbol")?;
    let answer = get(job, "data/depth", &[("symbol", symbol.to_owned()), ("ohlcv_flag", "1".into())])?;
    let row = &answer["d"][symbol];
    let asks = row.get("ask").unwrap_or(&row["asks"]);
    let sides = side(&row["bids"], "volume").zip(side(asks, "volume"));
    let limits = float(&row["lower_ckt"]).zip(float(&row["upper_ckt"]));
    let ((bids, asks), (lower, upper)) = sides.zip(limits).ok_or_else(|| unreadable("FYERS"))?;
    book(&bids, &asks, lower, upper, "FYERS")
}

fn halted(job: &Job) -> Reply<Value> {
    let answer = get(job, "data/marketStatus", &[])?;
    let is = |r: &Value, key: &str, value: &str| r[key].as_str().is_some_and(|t| t.to_uppercase() == value);
    let mut normal = list(&answer["marketStatus"])
        .iter()
        .filter(|r| r["exchange"] == 10 && r["segment"] == 10 && is(r, "market_type", "NORMAL"))
        .peekable();
    Ok(if normal.peek().is_none() { Value::Null } else { normal.any(|r| !is(r, "status", "OPEN")).into() })
}

/// One stretch of price history.
fn candles(job: &Job) -> Reply<Value> {
    let limits = Limits::parse(job.request)?;
    let ask = |key: &str| job.number(key).map(|x| (x as i64).to_string());
    let (from, to) = (ask("start")?, ask("end")?);
    let query = net::query(
        &[
            ("symbol", job.text("symbol")?),
            ("resolution", job.text("resolution")?),
            ("date_format", "0"),
            ("range_from", &from),
            ("range_to", &to),
            ("cont_flag", "1"),
        ],
        "",
    );
    credentials()?;
    take_slot(job, &limits)?;
    HISTORY_PACE.wait(&job.timer, 0.22);
    let body = match send(&format!("{API}data/history?{query}"), 18.0, super::LARGEST)? {
        Ok(Answer { status: 200..300, body }) => body,
        Ok(Answer { status: 401 | 403, .. }) => {
            return refuse("history_auth", "FYERS rejected the access token or the app lacks market-data permission.");
        }
        Ok(Answer { status: 429, .. }) => {
            cooldown(&limits, job.timer.now())?;
            return refuse("history_limit", "FYERS data request limit reached. Wait a moment and try again.");
        }
        Ok(Answer { status, .. }) => {
            return refuse("history", format!("FYERS historical data request failed (HTTP {status})."));
        }
        Err(_) => return refuse("history", "Could not reach the FYERS historical-data service."),
    };
    let Ok(answer) = serde_json::from_slice::<Value>(&body) else {
        return refuse("history", "Could not reach the FYERS historical-data service.");
    };
    if answer["s"] != "ok" {
        return no_candles(&answer);
    }
    Ok(list(&answer["candles"]).iter().filter_map(candle).collect())
}

fn no_candles(answer: &Value) -> Reply<Value> {
    let code = argument((&String::new(), &answer["code"])).1;
    let message = answer["message"].as_str().unwrap_or_default().to_lowercase();
    if ["-300", "-5"].contains(&code.as_str()) && message.contains("symbol") {
        return refuse("history", "FYERS does not recognize this instrument symbol.");
    }
    if message.contains("no data") || message.contains("no_data") || ["-16", "-17"].contains(&code.as_str()) {
        return Ok(json!([]));
    }
    refuse("history", "FYERS could not return historical candles for this range.")
}

fn candle(raw: &Value) -> Option<Value> {
    let raw = raw.as_array().filter(|r| r.len() >= 5)?;
    let (t, o, h) = (super::whole(&raw[0])?, float(&raw[1])?, float(&raw[2])?);
    let mut out = json!({"t": t, "o": o, "h": h, "l": float(&raw[3])?, "c": float(&raw[4])?, "closed": true});
    if let Some(volume) = raw.get(5).filter(|v| !v.is_null()) {
        out["v"] = float(volume)?.into();
    }
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn token_expiry() {
        assert_eq!(expiry("eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjE3NjY1MDAwMDB9.x"), Some(1_766_500_000));
        assert_eq!((expiry("plain"), expiry("a.%%.b"), expiry("")), (None, None, None));
    }

    #[test]
    fn candle_rows() {
        assert_eq!(candle(&json!([60, 1, 2, 0.5, 1.5, 10])).unwrap()["v"], 10.0);
        assert!(candle(&json!([60, 1, 2, 0.5, 1.5, null])).unwrap().get("v").is_none());
        assert!(candle(&json!([60, 1, 2, 0.5])).is_none() && candle(&json!([60, "x", 2, 0.5, 1.5])).is_none());
    }
}
