//! ZILLERS India core. Python calls it through `india_terminal/rustcore.py`: JSON in, JSON out.
//! It writes to the paper ledger (`ledger.rs`), the call budgets that the brokers' connections share (`budget.rs`,
//! `brokers/dhan.rs`) and the bot's own notes (`telegram.rs`). Every other database is opened read-only.
use serde_json::{Value, json};
use std::any::Any;
use std::ffi::{CStr, CString, c_char, c_int};
use std::fmt;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::PathBuf;
use std::ptr;
use std::slice;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::thread;
use std::time::Duration;

mod bars;
mod bigplayer;
mod brokers;
mod budget;
mod clock;
mod crypto;
mod execution;
mod experiments;
mod fleet;
mod gate;
mod indicators;
mod intraday;
mod lab;
mod ledger;
mod limits;
mod listing;
mod momentum;
mod money;
mod net;
mod orderbook;
mod peakwatch;
mod potential;
mod python;
mod radar;
mod report;
mod rules;
mod rules_india;
mod rules_popular;
mod scan;
mod series;
mod server;
mod stats;
mod swing;
mod swing_model;
mod swing_rules;
mod telegram;
mod validation;
mod wallets;

/// Raised with every change to a request, a response or a rule. `rustcore.py` refuses any other version.
const VERSION: c_int = 13;

#[derive(Debug)]
pub struct Error(String);

pub type Result<T> = std::result::Result<T, Error>;

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str(&self.0)
    }
}

impl From<rusqlite::Error> for Error {
    fn from(e: rusqlite::Error) -> Self {
        Self(format!("Database: {e}"))
    }
}

impl From<rusqlite::types::FromSqlError> for Error {
    fn from(e: rusqlite::types::FromSqlError) -> Self {
        Self(format!("Database: {e}"))
    }
}

pub struct Request {
    body: Value,
    runtime: PathBuf,
    now: f64,
    calendar: clock::Calendar,
}

impl Request {
    fn parse(text: &str) -> Result<Self> {
        let body: Value = serde_json::from_str(text).map_err(|e| Error(format!("Request: {e}")))?;
        Ok(Self {
            runtime: body["runtime"].as_str().ok_or_else(|| Error("Request has no runtime folder".into()))?.into(),
            now: body["now"].as_f64().ok_or_else(|| Error("Request has no time".into()))?,
            calendar: clock::Calendar::parse(&body["calendar"])?,
            body,
        })
    }

    fn candles(&self) -> PathBuf {
        self.runtime.join("candles.db")
    }
}

/// Runs `work` over `items` on several threads, each with its own `open()` resource. Keeps the order; the first error wins.
fn parallel<T: Sync, R: Send, S>(
    items: &[T],
    open: impl Fn() -> Result<S> + Sync,
    work: impl Fn(&mut S, &T) -> Result<R> + Sync,
) -> Result<Vec<R>> {
    let next = AtomicUsize::new(0);
    let threads = thread::available_parallelism().map_or(1, |n| n.get().min(8)).min(items.len());
    let worker = || -> Result<Vec<(usize, R)>> {
        let (mut resource, mut out) = (open()?, Vec::new());
        loop {
            let i = next.fetch_add(1, Ordering::Relaxed);
            let Some(item) = items.get(i) else { return Ok(out) };
            out.push((i, work(&mut resource, item)?));
        }
    };
    let mut done = Vec::with_capacity(items.len());
    thread::scope(|scope| -> Result<()> {
        let running: Vec<_> = (0..threads).map(|_| scope.spawn(worker)).collect();
        for thread in running {
            done.extend(thread.join().map_err(|panic| Error(reason(&*panic)))??);
        }
        Ok(())
    })?;
    done.sort_unstable_by_key(|(i, _)| *i);
    Ok(done.into_iter().map(|(_, r)| r).collect())
}

fn candles(request: &Request) -> Result<Value> {
    let field = |key: &str| request.body[key].as_str().ok_or_else(|| Error(format!("Request has no {key}")));
    let limit = request.body["limit"].as_i64().unwrap_or(4000);
    let path = request.candles();
    if !path.exists() {
        return Ok(json!([]));
    }
    let actions = listing::state(&request.runtime, "corporate_actions.json")?;
    let archive = bars::Archive { db: bars::readonly(&path)?, now: request.now, calendar: &request.calendar };
    let symbol = field("symbol")?;
    let found = archive.candles(symbol, field("interval")?, &bars::actions_for(&actions, symbol)?, limit)?;
    Ok(found.iter().map(bars::Bar::json).collect())
}

/// The answer as JSON text.
fn answer(text: &str) -> Result<String> {
    let request = Request::parse(text)?;
    let value = match request.body["fn"].as_str() {
        Some("ledger") => return ledger::call(&request),
        Some("markets") => Ok(json!(listing::markets(&request)?)),
        Some("scan") => scan::scan(&request),
        Some("candles") => candles(&request),
        Some("potential") => potential::rank(&request),
        Some("momentum") => momentum::rank(&request),
        Some("radar") => radar::scan(&request),
        Some("experiment_levels") => experiments::levels(&request),
        Some("peaks") => peakwatch::cards(&request),
        Some("signals") => lab::signals(&request),
        Some("lab") => lab::run(&request),
        Some("swing") => swing::study(&request),
        Some("limits") => gate::check(&request),
        Some("broker") => brokers::call(&request),
        Some("telegram") => telegram::call(&request),
        Some("server") => server::call(&request),
        Some("budget") => budget::call(&request),
        Some("fleet_signal") => fleet::signal(&request),
        Some("intraday_orders") => intraday::orders(&request),
        Some("proposal") => fleet::proposal(&request),
        Some("correlation") => fleet::correlation(&request),
        other => Err(Error(format!("Unknown function {other:?}"))),
    };
    Ok(value?.to_string())
}

fn reason(panic: &(dyn Any + Send)) -> String {
    let text = panic.downcast_ref::<String>().map(String::as_str).or_else(|| panic.downcast_ref::<&str>().copied());
    format!("Internal error: {}", text.unwrap_or("unknown"))
}

#[unsafe(no_mangle)]
pub extern "C" fn zillers_version() -> c_int {
    VERSION
}

/// Answers `{"fn": ..., ...}` with `{"ok": ...}` or `{"error": "..."}`. Free the result with `zillers_free`.
///
/// # Safety
/// `request` must be a valid, NUL-terminated string that stays unchanged during the call.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zillers_call(request: *const c_char) -> *mut c_char {
    // SAFETY: guaranteed by the caller.
    let text = unsafe { CStr::from_ptr(request) }.to_str().map_err(|_| Error("Request is not UTF-8".into()));
    let result = catch_unwind(AssertUnwindSafe(|| answer(text?))).unwrap_or_else(|panic| Err(Error(reason(&*panic))));
    let body = match result {
        Ok(value) => format!("{{\"ok\":{value}}}"),
        Err(e) => json!({ "error": e.to_string() }).to_string(),
    };
    // JSON escapes NUL inside strings, so the text cannot contain one.
    CString::new(body).unwrap_or_default().into_raw()
}

/// The next request that a web server of this library has for Python, as JSON, or null when none comes within `wait` ms.
/// Free it with `zillers_free`.
#[unsafe(no_mangle)]
pub extern "C" fn zillers_next(server: u64, wait: u32) -> *mut c_char {
    let next = catch_unwind(|| server::next(server, Duration::from_millis(wait.into()))).ok().flatten();
    next.map_or(ptr::null_mut(), |text| CString::new(text).unwrap_or_default().into_raw())
}

/// Python's answer to such a request. 1 when it was passed on, 0 when nobody waits for it.
///
/// # Safety
/// `head` must be a valid, NUL-terminated string and `body` must point to `length` bytes; both stay unchanged during the call.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zillers_answer(head: *const c_char, body: *const u8, length: usize) -> c_int {
    // SAFETY: guaranteed by the caller.
    let (head, body) = unsafe { (CStr::from_ptr(head), slice::from_raw_parts(body, length)) };
    let passed = catch_unwind(|| server::answer(head.to_str().unwrap_or_default(), body)).ok().and_then(Result::ok);
    c_int::from(passed.unwrap_or(false))
}

/// # Safety
/// `text` must come from `zillers_call` or `zillers_next` and must not be used again.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zillers_free(text: *mut c_char) {
    if !text.is_null() {
        // SAFETY: both functions made this pointer with `CString::into_raw`.
        drop(unsafe { CString::from_raw(text) });
    }
}
