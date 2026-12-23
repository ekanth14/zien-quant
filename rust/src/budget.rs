//! The FYERS call budget that every ZILLERS process shares (`fyers_budget.py`), and the clock that broker calls wait by.
use rusqlite::{Connection, TransactionBehavior, params};
use serde_json::{Value, json};
use std::cell::{Cell, RefCell};
use std::path::{Path, PathBuf};
use std::thread::sleep;
use std::time::{Duration, Instant};

use crate::clock::{at, ist};
use crate::listing::{number, text};
use crate::{Error, Request, Result};

/// Runs on from the moment of the request. Tests let pauses pass at once: `"waiting": 0`.
pub struct Timer {
    start: f64,
    began: Instant,
    waiting: f64,
    skipped: Cell<f64>,
    /// How long a call held back after a refusal or a dropped connection.
    pub held_back: RefCell<Vec<f64>>,
}

impl Timer {
    pub fn new(request: &Request) -> Self {
        let waiting = request.body["waiting"].as_f64().unwrap_or(1.0);
        Self { start: request.now, began: Instant::now(), waiting, skipped: Cell::new(0.0), held_back: RefCell::default() }
    }

    pub fn now(&self) -> f64 {
        self.start + self.began.elapsed().as_secs_f64() + self.skipped.get()
    }

    pub fn wait(&self, seconds: f64) {
        if seconds > 0.0 {
            sleep(Duration::from_secs_f64(seconds * self.waiting));
            self.skipped.set(self.skipped.get() + seconds * (1.0 - self.waiting));
        }
    }

    pub fn hold_back(&self, seconds: f64) {
        self.held_back.borrow_mut().push(seconds);
        self.wait(seconds);
    }
}

/// The limits of `fyers_budget.py`, as the calling process has set them.
pub struct Limits {
    path: PathBuf,
    per_second: usize,
    per_minute: f64,
    per_day: i64,
    spacing: f64,
    min_cap: f64,
    cooldown: f64,
    share: f64,
    reserve: i64,
}

impl Limits {
    pub fn parse(request: &Request) -> Result<Self> {
        let row = request.body["budget"].as_object().ok_or_else(|| Error("Request has no budget".into()))?;
        let get = |key: &str| number(row, key).ok_or_else(|| Error(format!("The budget has no {key}")));
        Ok(Self {
            path: text(row, "path").into(),
            per_second: get("per_second")? as usize,
            per_minute: get("per_minute")?,
            per_day: get("per_day")? as i64,
            spacing: get("spacing")?,
            min_cap: get("min_cap")?,
            cooldown: get("cooldown")?,
            share: get("share")?,
            reserve: get("reserve")? as i64,
        })
    }
}

/// Opens a small database that several processes use. They take turns: a write waits up to 30 seconds.
pub fn shared(path: &Path, tables: &str) -> Result<Connection> {
    if let Some(folder) = path.parent() {
        std::fs::create_dir_all(folder).map_err(|e| Error(format!("Runtime folder: {e}")))?;
    }
    let db = Connection::open(path)?;
    db.busy_timeout(Duration::from_secs(30))?;
    db.execute_batch(tables)?;
    Ok(db)
}

fn open(limits: &Limits) -> Result<Connection> {
    shared(
        &limits.path,
        "CREATE TABLE IF NOT EXISTS calls(t REAL NOT NULL);
         CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY, v REAL);",
    )
}

fn day_start(now: f64) -> f64 {
    at(ist(now).0, 0) as f64
}

fn state(db: &Connection, key: &str) -> Result<f64> {
    match db.query_row("SELECT v FROM state WHERE k=?", [key], |r| r.get(0)) {
        Err(rusqlite::Error::QueryReturnedNoRows) => Ok(0.0),
        other => Ok(other?),
    }
}

/// Today's calls a minute: fewer once FYERS has answered 429 today.
fn cap(db: &Connection, limits: &Limits, today: f64) -> Result<f64> {
    if state(db, "cap_day")? == today { Ok(state(db, "cap")?.trunc()) } else { Ok(limits.per_minute) }
}

pub enum Slot {
    /// The call is recorded; it is today's nth.
    Taken(i64),
    Wait(f64),
    /// Today's budget is used up.
    Spent(i64),
}

fn slot(limits: &Limits, now: f64) -> Result<Slot> {
    let mut db = open(limits)?;
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let today = day_start(now);
    tx.execute("DELETE FROM calls WHERE t<?", [today])?;
    let count: i64 = tx.query_row("SELECT COUNT(*) FROM calls", [], |r| r.get(0))?;
    if count >= limits.per_day - limits.reserve {
        return Ok(Slot::Spent(count));
    }
    let minute: Vec<f64> = {
        let mut query = tx.prepare("SELECT t FROM calls WHERE t>? ORDER BY t")?;
        query.query_map([now - 60.0], |r| r.get(0))?.collect::<rusqlite::Result<_>>()?
    };
    let mut wait = state(&tx, "cooldown_until")? - now;
    let cap = (cap(&tx, limits, today)? * limits.share).trunc().max(1.0);
    if minute.len() >= cap as usize {
        wait = wait.max(minute[minute.len() - cap as usize] + 60.0 - now);
    }
    if let Some(last) = minute.last() {
        wait = wait.max(last + limits.spacing.max(60.0 / cap) - now); // evenly spread: never a burst within the minute
    }
    let second: Vec<f64> = minute.iter().copied().filter(|t| *t > now - 1.0).collect();
    if second.len() >= limits.per_second {
        wait = wait.max(second[second.len() - limits.per_second] + 1.0 - now);
    }
    if wait > 0.0 {
        return Ok(Slot::Wait(wait));
    }
    tx.execute("INSERT INTO calls VALUES(?)", [now])?;
    tx.commit()?;
    Ok(Slot::Taken(count + 1))
}

/// Waits for a free slot and takes it. The inner error is a text for the user: no call may be made now.
pub fn acquire(timer: &Timer, limits: &Limits) -> Result<std::result::Result<i64, String>> {
    let mut waited = 0.0;
    loop {
        match slot(limits, timer.now())? {
            Slot::Taken(count) => return Ok(Ok(count)),
            Slot::Spent(count) => {
                let count = grouped(count);
                return Ok(Err(format!("FYERS daily data budget used ({count} calls today); it resets at midnight IST")));
            }
            Slot::Wait(wait) if waited + wait > 180.0 => {
                return Ok(Err(format!("FYERS data budget busy: the next slot is {wait:.0} s away")));
            }
            Slot::Wait(wait) => {
                timer.wait(wait + 0.05);
                waited += wait + 0.05;
            }
        }
    }
}

/// `f"{n:,}"`.
fn grouped(n: i64) -> String {
    let digits = n.to_string();
    let parts: Vec<&str> = digits.as_bytes().rchunks(3).rev().map(|p| std::str::from_utf8(p).unwrap_or_default()).collect();
    parts.join(",")
}

/// FYERS answered 429: every process pauses, and the pace drops for the rest of the day. Returns today's count of 429s.
pub fn cooldown(limits: &Limits, now: f64) -> Result<i64> {
    let mut db = open(limits)?;
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let today = day_start(now);
    let hits = if state(&tx, "hits_day")? == today { state(&tx, "hits")? } else { 0.0 } + 1.0;
    let recent: i64 = tx.query_row("SELECT COUNT(*) FROM calls WHERE t>?", [now - 60.0], |r| r.get(0))?;
    let cap = limits.min_cap.max(cap(&tx, limits, today)?.min((recent as f64 * 0.6).trunc()));
    let changes =
        [("cooldown_until", now + limits.cooldown), ("hits_day", today), ("hits", hits), ("cap_day", today), ("cap", cap)];
    for (key, value) in changes {
        tx.execute("INSERT OR REPLACE INTO state VALUES(?,?)", params![key, value])?;
    }
    tx.commit()?;
    Ok(hits as i64)
}

/// One step at the moment of the request, to compare with Python.
pub fn call(request: &Request) -> Result<Value> {
    let limits = Limits::parse(request)?;
    match request.body["op"].as_str() {
        Some("slot") => Ok(match slot(&limits, request.now)? {
            Slot::Taken(count) => json!({"taken": count}),
            Slot::Wait(wait) => json!({"wait": wait}),
            Slot::Spent(count) => json!({"spent": count}),
        }),
        Some("cooldown") => Ok(cooldown(&limits, request.now)?.into()),
        other => Err(Error(format!("Unknown budget operation {other:?}"))),
    }
}
