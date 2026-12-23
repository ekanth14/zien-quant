//! Closed, validated candles from the archive, adjusted for splits and bonuses the series still needs.
use rusqlite::{Connection, OpenFlags, params};
use serde_json::{Map, Value, json};
use std::collections::BTreeMap;
use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use crate::clock::{Calendar, at, day_of, ist, parse_day, weekday};
use crate::stats::py_sum;
use crate::{Error, Result};

const DAILY: i64 = 1440;
const WEEKLY: i64 = 10_080;
const FINAL: i64 = 15 * 60 + 45; // a daily bar counts from 15:45, after the closing auction

#[derive(Clone)]
pub struct Bar {
    pub t: i64,
    pub o: f64,
    pub h: f64,
    pub l: f64,
    pub c: f64,
    pub v: f64,
    pub source: Arc<str>,
    /// Set once corporate actions were considered.
    pub dividend_ex: Option<bool>,
}

impl Bar {
    pub fn json(&self) -> Value {
        let mut out = json!({"t": self.t, "o": self.o, "h": self.h, "l": self.l, "c": self.c, "v": self.v,
                             "source": &*self.source, "closed": true});
        if let Some(ex) = self.dividend_ex {
            out["dividend_ex"] = ex.into();
        }
        out
    }
}

pub fn readonly(path: &Path) -> Result<Connection> {
    let db = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX)?;
    db.busy_timeout(Duration::from_secs(5))?;
    db.execute_batch("BEGIN")?; // one view of the prices, and one file lock, for the life of the connection
    Ok(db)
}

pub fn interval_minutes(name: &str) -> Result<i64> {
    Ok(match name {
        "1m" => 1,
        "5m" => 5,
        "15m" => 15,
        "1h" => 60,
        "1d" => DAILY,
        "1wk" => WEEKLY,
        _ => return Err(Error(format!("Unknown interval {name}"))),
    })
}

fn closed_records(db: &Connection, symbol: &str, tf: i64, now: f64, limit: i64) -> Result<Vec<Bar>> {
    let mut query = db.prepare_cached(
        "SELECT ts,o,h,l,c,v,source FROM candles WHERE symbol=? AND timeframe=? AND ts<? ORDER BY ts DESC LIMIT ?",
    )?;
    let mut rows = query.query(params![symbol, tf, now, limit])?;
    let mut out: Vec<Bar> = Vec::new();
    let mut source: Arc<str> = "".into();
    while let Some(r) = rows.next()? {
        let text = r.get_ref(6)?.as_str_or_null()?.unwrap_or_default();
        if *source != *text {
            source = text.into();
        }
        let bar = Bar {
            t: r.get(0)?,
            o: r.get(1)?,
            h: r.get(2)?,
            l: r.get(3)?,
            c: r.get(4)?,
            v: r.get(5)?,
            source: source.clone(),
            dividend_ex: None,
        };
        let end = if tf >= DAILY { at(day_of(bar.t), FINAL) } else { bar.t + tf * 60 };
        let sane = [bar.o, bar.h, bar.l, bar.c, bar.v].iter().all(|x| x.is_finite())
            && 0.0 < bar.l
            && bar.l <= bar.o.min(bar.c)
            && bar.o.max(bar.c) <= bar.h
            && bar.v >= 0.0;
        if end as f64 <= now && sane {
            out.push(bar);
        }
    }
    out.reverse();
    Ok(out)
}

fn merge(group: &[Bar], source: &Arc<str>) -> Bar {
    Bar {
        t: group[0].t,
        o: group[0].o,
        h: group.iter().map(|b| b.h).fold(f64::MIN, f64::max),
        l: group.iter().map(|b| b.l).fold(f64::MAX, f64::min),
        c: group[group.len() - 1].c,
        v: py_sum(group.iter().map(|b| b.v)),
        source: source.clone(),
        dividend_ex: None,
    }
}

/// Larger bars on the session grid, only from complete runs of smaller bars of one source.
fn consolidate(bars: &[Bar], from: i64, to: i64, now: f64, calendar: &Calendar) -> Vec<Bar> {
    let start_of = |bar: &Bar| {
        let s = calendar.session(bar.t as f64);
        let opening = at(s.day, s.start);
        let elapsed = bar.t - opening;
        if !s.open || elapsed % (from * 60) != 0 {
            return None;
        }
        let start = opening + elapsed / (to * 60) * to * 60;
        let end = start + to * 60;
        (end as f64 <= now && calendar.session((end - 1) as f64).open).then_some(start)
    };
    let mut groups: BTreeMap<i64, Vec<Bar>> = BTreeMap::new();
    for bar in bars {
        if let Some(start) = start_of(bar) {
            groups.entry(start).or_default().push(bar.clone());
        }
    }
    groups
        .into_iter()
        .filter(|(start, g)| {
            g.iter().map(|b| b.t).eq((0..to / from).map(|i| start + i * from * 60)) && g.iter().all(|b| b.source == g[0].source)
        })
        .map(|(_, g)| merge(&g, &g[0].source))
        .collect()
}

pub struct Action {
    day: i64,
    dividend: bool,
    /// Shares after the event per share before it, for splits and bonuses.
    ratio: Option<f64>,
}

impl Action {
    pub fn parse_all(events: &Value) -> Result<Vec<Self>> {
        let one = |e: &Value| {
            let kind = e["kind"].as_str().unwrap_or_default();
            let ratio = match kind {
                "split" | "bonus" => Some(e["ratio"].as_f64().ok_or_else(|| Error("Corporate action without a ratio".into()))?),
                _ => None,
            };
            Ok(Self { day: parse_day(e["date"].as_str().unwrap_or_default())?, dividend: kind == "dividend", ratio })
        };
        events.as_array().into_iter().flatten().map(one).collect()
    }
}

/// Splits and bonuses the prices do not contain yet, judged by the jump at the ex-date. Dividends pass through.
fn effective<'a>(bars: &[Bar], actions: &'a [Action]) -> Vec<&'a Action> {
    let needed = |a: &Action| {
        let Some(ratio) = a.ratio else { return true };
        let after = bars.partition_point(|b| day_of(b.t) < a.day);
        if after == 0 || after == bars.len() {
            return false; // every bar is on one side of the ex-date: one price basis
        }
        let jump = bars[after - 1].c / bars[after].o;
        let (to_ratio, to_one) = ((jump / ratio).ln().abs(), jump.ln().abs());
        to_ratio < 0.1 && to_ratio < to_one
    };
    actions.iter().filter(|a| needed(a)).collect()
}

fn adjust(bars: Vec<Bar>, mut events: Vec<&Action>, today: i64) -> Result<Vec<Bar>> {
    events.retain(|a| a.day <= today);
    events.sort_by_key(|a| a.day);
    let mut out = Vec::with_capacity(bars.len());
    for mut b in bars {
        let day = day_of(b.t);
        if day > today {
            continue;
        }
        let ratio: f64 = events.iter().filter(|a| day < a.day).filter_map(|a| a.ratio).product();
        if !ratio.is_finite() || ratio <= 0.0 {
            return Err(Error("Invalid corporate-action ratio".into()));
        }
        for price in [&mut b.o, &mut b.h, &mut b.l, &mut b.c] {
            *price /= ratio;
        }
        b.v *= ratio;
        b.dividend_ex = Some(events.iter().any(|a| a.dividend && a.day == day));
        out.push(b);
    }
    Ok(out)
}

/// The price archive as it stood at one moment.
pub struct Archive<'a> {
    pub db: Connection,
    pub now: f64,
    pub calendar: &'a Calendar,
}

impl Archive<'_> {
    /// The newest `limit` closed bars of one interval.
    pub fn candles(&self, symbol: &str, interval: &str, actions: &[Action], limit: i64) -> Result<Vec<Bar>> {
        let (db, now, tf) = (&self.db, self.now, interval_minutes(interval)?);
        let mut bars = closed_records(db, symbol, tf.min(DAILY), now, limit)?;
        if (5..DAILY).contains(&tf) {
            // Fill only gaps in native history, using complete smaller bars of one source.
            let base = if tf == 5 { 1 } else { 5 };
            let small = closed_records(db, symbol, base, now, limit * (tf / base))?;
            let mut merged: BTreeMap<i64, Bar> =
                consolidate(&small, base, tf, now, self.calendar).into_iter().map(|b| (b.t, b)).collect();
            merged.extend(bars.into_iter().map(|b| (b.t, b)));
            let extra = merged.len().saturating_sub(limit as usize);
            bars = merged.into_values().skip(extra).collect();
        }
        if !actions.is_empty() {
            let events = effective(&bars, actions);
            bars = adjust(bars, events, ist(now).0)?;
        }
        if tf == WEEKLY {
            let monday = |b: &Bar| day_of(b.t) - weekday(day_of(b.t));
            bars = bars
                .chunk_by(|a, b| monday(a) == monday(b))
                .filter(|week| now >= at(monday(&week[0]) + 4, FINAL) as f64)
                .map(|week| merge(week, &week[week.len() - 1].source))
                .collect();
        }
        Ok(bars)
    }
}

/// Corporate actions by symbol, from corporate_actions.json.
pub fn actions_for(all: &Map<String, Value>, symbol: &str) -> Result<Vec<Action>> {
    Action::parse_all(all.get(symbol).map_or(&Value::Null, |a| &a["events"]))
}
