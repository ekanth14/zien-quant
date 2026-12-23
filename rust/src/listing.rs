//! The NSE instrument list with its last daily close, exchange report, market controls and quote.
use rusqlite::types::ValueRef;
use rusqlite::{Connection, params};
use serde_json::{Map, Value, json};
use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::Path;

use crate::bars::readonly;
use crate::clock::{at, ist};
use crate::{Error, Request, Result, parallel};

pub type Row = Map<String, Value>;

const YEAR: usize = 252;

pub fn text<'a>(row: &'a Row, key: &str) -> &'a str {
    row.get(key).and_then(Value::as_str).unwrap_or_default()
}

pub fn number(row: &Row, key: &str) -> Option<f64> {
    row.get(key).and_then(Value::as_f64)
}

/// A state file as an object: empty when the file does not exist, an error when it is damaged.
pub fn state(runtime: &Path, name: &str) -> Result<Row> {
    read_state(&runtime.join("india"), name)
}

pub fn read_state(folder: &Path, name: &str) -> Result<Row> {
    match fs::read(folder.join(name)) {
        Ok(bytes) => match serde_json::from_slice(&bytes) {
            Ok(Value::Object(map)) => Ok(map),
            _ => Err(Error(format!("{name} is damaged"))),
        },
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(Row::new()),
        Err(e) => Err(Error(format!("{name}: {e}"))),
    }
}

pub fn object(row: &Row, key: &str) -> Row {
    row.get(key).and_then(Value::as_object).cloned().unwrap_or_default()
}

fn csv_fields(line: &str) -> Vec<String> {
    let (mut fields, mut field, mut quoted) = (Vec::new(), String::new(), false);
    let mut chars = line.chars().peekable();
    while let Some(c) = chars.next() {
        match c {
            '"' if quoted && chars.peek() == Some(&'"') => field.extend(chars.next()),
            '"' if quoted => quoted = false,
            '"' if field.is_empty() => quoted = true,
            ',' if !quoted => fields.push(std::mem::take(&mut field)),
            _ => field.push(c),
        }
    }
    fields.push(field);
    fields
}

/// FYERS's symbol file has no header and its columns have moved over time, so the ticker cell is the anchor.
fn read_master(content: &str) -> Result<Vec<(String, Row)>> {
    let mut out = Vec::new();
    for line in content.lines() {
        let row = csv_fields(line);
        let Some(anchor) = row.iter().position(|f| f.trim().to_uppercase().starts_with("NSE:")) else { continue };
        let kind = match row.get(2).map(|f| f.trim()) {
            Some("0") => "equity",
            Some("9") => "fund",
            Some("10") => "index",
            Some(_) => continue,
            None => return Err(Error("Unrecognized symbol master".into())),
        };
        let ticker = row[anchor].trim().to_uppercase();
        let mut short = row.get(anchor + 4).map(|f| f.trim().to_uppercase()).unwrap_or_default();
        if short.is_empty() {
            short = ticker["NSE:".len()..].split('-').next().unwrap_or_default().into();
        }
        let name = if row[1].trim().is_empty() { short.as_str() } else { row[1].trim() };
        let Value::Object(item) =
            json!({"symbol": short, "name": name, "series": "EQ", "sector": null, "isin": null, "kind": kind})
        else {
            unreachable!()
        };
        out.push((ticker, item));
    }
    if out.is_empty() { Err(Error("Unrecognized symbol master".into())) } else { Ok(out) }
}

fn stocks(path: &Path) -> Result<Vec<Row>> {
    const COLUMNS: [&str; 5] = ["symbol", "name", "series", "sector", "isin"];
    let db = readonly(path)?;
    let mut query =
        db.prepare("SELECT symbol,name,series,sector,isin FROM stocks WHERE exchange IN ('NSE','NSE/BSE') ORDER BY symbol")?;
    let mut rows = query.query([])?;
    let mut out = Vec::new();
    while let Some(r) = rows.next()? {
        let mut item = Row::new();
        for (i, key) in COLUMNS.iter().enumerate() {
            let value = match r.get_ref(i)? {
                ValueRef::Null => Value::Null,
                other => other.as_str().map_err(|_| Error(format!("stock_master.db: {key} is not text")))?.into(),
            };
            item.insert((*key).into(), value);
        }
        out.push(item);
    }
    Ok(out)
}

pub fn instruments(runtime: &Path) -> Result<Vec<Row>> {
    let master = runtime.join("stock_master.db");
    let mut rows = if master.exists() { stocks(&master)? } else { Vec::new() };
    let csv = runtime.join("fyers_nse_cm.csv");
    if csv.exists() {
        let mut known: HashSet<String> =
            rows.iter().filter(|r| text(r, "series") == "EQ").map(|r| text(r, "symbol").into()).collect();
        let only_funds = !rows.is_empty();
        let content = fs::read_to_string(&csv).map_err(|e| Error(format!("fyers_nse_cm.csv: {e}")))?;
        for (ticker, item) in read_master(&content)? {
            if (!only_funds || text(&item, "kind") == "fund")
                && ticker.ends_with("-EQ")
                && known.insert(text(&item, "symbol").into())
            {
                rows.push(item);
            }
        }
    }
    // The top-N universe may list stocks the older masters lack: add them as NSE EQ.
    let listed = state(runtime, "universe.json").unwrap_or_default();
    let known: HashMap<String, usize> = rows.iter().enumerate().map(|(i, r)| (text(r, "symbol").into(), i)).collect();
    for u in listed.get("symbols").and_then(Value::as_array).into_iter().flatten() {
        match known.get(u["symbol"].as_str().unwrap_or_default()) {
            Some(&i) => {
                rows[i].insert("series".into(), "EQ".into()); // the latest NSE report outranks an older master's series
            }
            None => {
                let Value::Object(item) =
                    json!({"symbol": u["symbol"], "name": u["symbol"], "series": "EQ", "sector": null, "isin": null})
                else {
                    unreachable!()
                };
                rows.push(item);
            }
        }
    }
    rows.sort_by(|a, b| text(a, "symbol").cmp(text(b, "symbol")));
    Ok(rows)
}

/// Adds the last close before `midnight` and the 52-week range. A stock without history keeps no price.
fn last_close(db: &Connection, item: &mut Row, midnight: i64) -> Result<()> {
    let mut query = db.prepare_cached(
        "SELECT ts,h,l,c,v,source FROM candles WHERE symbol=? AND timeframe=1440 AND ts<? ORDER BY ts DESC LIMIT 252",
    )?;
    let mut rows = query.query(params![text(item, "symbol"), midnight])?;
    let (mut count, mut high, mut low, mut previous) = (0, f64::MIN, f64::MAX, None);
    let mut last: Option<(i64, f64, f64, Option<String>)> = None;
    while let Some(r) = rows.next()? {
        let close: f64 = r.get(3)?;
        high = high.max(r.get(1)?);
        low = low.min(r.get(2)?);
        match count {
            0 => last = Some((r.get(0)?, close, r.get(4)?, r.get(5)?)),
            1 => previous = Some(close),
            _ => {}
        }
        count += 1;
    }
    let Some((ts, close, volume, source)) = last else { return Ok(()) };
    let full = count >= YEAR - 4;
    for (key, value) in [
        ("price", json!(close)),
        ("change", json!(previous.map(|p| close / p - 1.0))),
        ("turnover", json!(close * volume)),
        ("high52", json!(full.then_some(high))),
        ("low52", json!(full.then_some(low))),
        ("as_of", json!(ts)),
        ("source", json!(source)),
    ] {
        item.insert(key.into(), value);
    }
    Ok(())
}

pub fn directory(request: &Request) -> Result<Vec<Row>> {
    let rows = instruments(&request.runtime)?;
    let path = request.candles();
    if !path.exists() {
        return Ok(rows);
    }
    let midnight = at(ist(request.now).0, 0);
    parallel(
        &rows,
        || readonly(&path),
        |db, item| {
            let mut item = item.clone();
            last_close(db, &mut item, midnight)?;
            Ok(item)
        },
    )
}

/// The Markets list.
pub fn markets(request: &Request) -> Result<Vec<Row>> {
    let read = |name| state(&request.runtime, name);
    let mut rows = directory(request)?;
    let (controls, exchange, quotes) = (read("controls.json")?, read("exchange.json")?, read("quotes.json")?);
    let (reference, universe) = (read("membership.json")?, read("universe.json")?);
    let current = text(&controls, "session_date") >= text(&exchange, "session_date");
    let snap = if current { object(&controls, "symbols") } else { Row::new() };
    let public = object(&exchange, "symbols");
    let members: Vec<(String, HashSet<String>)> = object(&reference, "members")
        .into_iter()
        .map(|(key, list)| (key, list.as_array().into_iter().flatten().filter_map(|s| s.as_str().map(str::to_owned)).collect()))
        .collect();
    let ranks: HashMap<&str, &Value> = universe
        .get("symbols")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(|u| Some((u["symbol"].as_str()?, &u["rank"])))
        .collect();
    let date = reference.get("date").cloned().unwrap_or_default();
    for r in &mut rows {
        let symbol = text(r, "symbol").to_owned();
        r.insert("universe_rank".into(), ranks.get(symbol.as_str()).map_or(Value::Null, |v| (*v).clone()));
        for (key, symbols) in &members {
            r.insert(key.clone(), symbols.contains(&symbol).into());
        }
        r.insert("membership_date".into(), date.clone());
        if let Some(report) = public.get(&symbol).and_then(Value::as_object) {
            let newer = number(report, "as_of").unwrap_or(0.0) >= number(r, "as_of").unwrap_or(0.0);
            if text(report, "series") == text(r, "series") && newer {
                r.extend(report.clone());
            }
        }
        if let Some(control) = snap.get(&symbol).and_then(Value::as_object) {
            r.extend(control.clone());
        }
        let Some(quote) = quotes.get(&symbol).and_then(Value::as_object) else { continue };
        let stamp = number(quote, "stamp").unwrap_or(0.0);
        if text(r, "series") == "EQ" && stamp != 0.0 && stamp >= number(r, "as_of").unwrap_or(0.0) {
            let provider = quote.get("provider").and_then(Value::as_str).unwrap_or("Provider");
            r.insert("price".into(), quote.get("price").cloned().unwrap_or_default());
            r.insert("as_of".into(), quote["stamp"].clone());
            r.insert("source".into(), format!("{provider} quote").into());
            r.insert("change".into(), json!(number(quote, "change").map(|c| c / 100.0)));
        }
    }
    Ok(rows)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn symbol_master() {
        let rows = read_master(
            "1,\"A, \"\"B\"\" LTD\",0,x,,NSE:AB-EQ,10,10,1,AB,1\n2,,9,x,NSE:GOLD-EQ,1,1,1\n3,F,14,x,NSE:F-FUT\nheader\n",
        )
        .unwrap();
        assert_eq!(rows.len(), 2);
        assert_eq!(
            (rows[0].0.as_str(), text(&rows[0].1, "name"), text(&rows[0].1, "symbol")),
            ("NSE:AB-EQ", "A, \"B\" LTD", "AB")
        );
        assert_eq!((text(&rows[1].1, "name"), text(&rows[1].1, "kind")), ("GOLD", "fund"));
        assert!(read_master("nothing here").is_err());
    }
}
