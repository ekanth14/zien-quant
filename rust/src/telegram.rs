//! The Telegram group bot (`telegram_bot.py`): one pass reads the commands, answers them, and posts alerts, warnings and the
//! daily messages. The place it has reached is saved at the same moments as in Python, so either can go on from there.
//!
//! The bot's token comes from the environment and is part of the address: no error text contains an address.
use rusqlite::{Connection, OptionalExtension};
use serde_json::{Map, Value, json};
use std::collections::HashSet;
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use crate::bars::readonly;
use crate::budget::Timer;
use crate::clock::{at, iso, ist, year_month_day};
use crate::ledger::{self, records};
use crate::listing::{Row, state};
use crate::net::{self, Answer};
use crate::python::{Moment, Num, dumps, truthy};
use crate::{Error, Request, Result, potential};

/// Telegram allows about 20 messages a minute in a group.
const SEND_GAP: f64 = 3.2;
/// Seconds without a sign of life from the running fleet, in the session.
const HEARTBEAT_STALE: f64 = 300.0;
/// Minutes after midnight, IST.
const PICKS_AT: i64 = 9 * 60;
const SUMMARY_AT: i64 = 15 * 60 + 45;

const HELP: &str = "<b>ZILLERS India bot</b> (paper trading research; not investment advice)
/status – fleet, halt, data feed, checks
/pnl – paper account
/positions – open paper positions
/top – top 10 by potential
Admin only: /halt, /pause (no new entries), /resume
Releasing a halt or starting the fleet needs the terminal's admin password.";
const LOGIN_NEEDED: &str = "🔑 <b>FYERS login needed</b>: today's data token has expired. On the laptop run the morning \
script (scripts\\zillers_india_morning.ps1) or python scripts/connect_fyers.py. The fleet picks up the new token automatically.";
const HEARTBEAT_LOST: &str = "⚠️ <b>Fleet heartbeat lost</b> for over 5 minutes during the session. Check the terminal.";

static LAST_SENT: Mutex<Option<Instant>> = Mutex::new(None);

enum Stop {
    /// Telegram did not take a call. The text is safe to show.
    Telegram(String),
    /// The ledger said no.
    Refused(String),
    Core(Error),
}

type Step<T> = std::result::Result<T, Stop>;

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

/// `html.escape(text, quote=False)`.
fn esc(text: &str) -> String {
    text.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;")
}

/// `str(v)`.
fn shown(v: &Value) -> String {
    match v {
        Value::Null => "None".into(),
        Value::Bool(b) => if *b { "True" } else { "False" }.into(),
        Value::String(s) => s.clone(),
        other => dumps(other),
    }
}

/// `v or other`, as text for a message.
fn or<'a>(v: &'a Value, other: &'a str) -> String {
    esc(&if truthy(Some(v)) { shown(v) } else { other.to_owned() })
}

fn cut(text: &str, length: usize) -> &str {
    text.char_indices().nth(length).map_or(text, |(end, _)| &text[..end])
}

/// ₹ with Indian grouping: 1,23,456.78.
fn rupees(v: Option<f64>) -> String {
    let Some(v) = v else { return "—".into() };
    let text = format!("{:.2}", v.abs());
    let (whole, fraction) = text.split_once('.').unwrap_or((&text, "00"));
    let (head, tail) = whole.split_at(whole.len().saturating_sub(3));
    let mut groups: Vec<&str> = head.as_bytes().rchunks(2).rev().map(|g| std::str::from_utf8(g).unwrap_or_default()).collect();
    groups.push(tail);
    format!("{}₹{}.{fraction}", if v < 0.0 { "-" } else { "" }, groups.join(","))
}

fn amount(v: &Value) -> String {
    rupees(v.as_f64())
}

fn percent(v: f64, digits: usize) -> String {
    format!("{:+.digits$}%", v * 100.0)
}

fn number(row: &Value, key: &str) -> Result<f64> {
    Num::of(&row[key]).map(Num::f)
}

struct Bot<'a> {
    request: &'a Request,
    timer: Timer,
    group: i64,
    admins: HashSet<i64>,
    path: PathBuf,
    state: Row,
}

impl<'a> Bot<'a> {
    fn new(request: &'a Request) -> Result<Self> {
        let text = |key: &str| request.body[key].as_str().ok_or_else(|| Error(format!("Request has no {key}")));
        let path = PathBuf::from(text("state")?);
        // A missing or damaged file starts over: the first pass then only notes where the events are.
        let saved = fs::read(&path).ok().and_then(|bytes| serde_json::from_slice(&bytes).ok());
        Ok(Self {
            request,
            timer: Timer::new(request),
            group: request.body["group"].as_i64().ok_or_else(|| Error("Request has no group".into()))?,
            admins: request.body["admins"].as_array().into_iter().flatten().filter_map(Value::as_i64).collect(),
            path,
            state: saved.unwrap_or_default(),
        })
    }

    fn save(&mut self, key: &str, value: Value) -> Result<()> {
        self.state.insert(key.into(), value);
        replace(&self.path, &dumps(&self.state.clone().into()))
    }

    // ------------------------------------------------------------------------------------ Telegram

    fn api(&self, method: &str, parameters: &[(&str, &str)], timeout: f64) -> Step<Value> {
        let token = env::var("INDIA_TELEGRAM_BOT_TOKEN").unwrap_or_default();
        let headers = [("User-Agent", "ZILLERS-India/1"), ("Content-Type", "application/x-www-form-urlencoded")];
        let answer = net::send(&net::Call {
            method: "POST",
            url: &format!("https://api.telegram.org/bot{}/{method}", token.trim()),
            headers: &headers,
            body: Some(&net::query(parameters, "")),
            timeout: timeout + 15.0,
            limit: 2_000_000,
            repeatable: method != "sendMessage",
        });
        let Answer { status, body } =
            answer.map_err(|e| Stop::Telegram(format!("Telegram {method} unreachable ({})", e.name())))?;
        let reply: Option<Value> = serde_json::from_slice(&body).ok();
        let why = |reply: &Option<Value>| {
            let text = reply.as_ref().and_then(|r| r["description"].as_str()).unwrap_or_default();
            cut(text, 120).to_owned()
        };
        if !(200..300).contains(&status) {
            return Err(Stop::Telegram(format!("Telegram {method} failed (HTTP {status}) {}", why(&reply))));
        }
        match reply {
            Some(mut reply) if truthy(reply.get("ok")) => Ok(reply["result"].take()),
            None => Err(Stop::Telegram(format!("Telegram {method} unreachable (JSONDecodeError)"))),
            refused => Err(Stop::Telegram(format!("Telegram {method} refused: {}", why(&refused)))),
        }
    }

    fn send(&self, text: &str) -> Step<()> {
        let mut last = LAST_SENT.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(at) = *last {
            let next = at + Duration::from_secs_f64(SEND_GAP);
            self.timer.wait(next.saturating_duration_since(Instant::now()).as_secs_f64());
        }
        let group = self.group.to_string();
        let message = [
            ("chat_id", group.as_str()),
            ("text", cut(text, 4000)),
            ("parse_mode", "HTML"),
            ("disable_web_page_preview", "true"),
        ];
        let mut attempt = 0;
        loop {
            match self.api("sendMessage", &message, 0.0) {
                Err(Stop::Telegram(why)) if why.contains("429") && attempt < 2 => {
                    attempt += 1;
                    self.timer.hold_back(10.0 * f64::from(attempt));
                }
                other => {
                    other?;
                    break;
                }
            }
        }
        *last = Some(Instant::now());
        Ok(())
    }

    // ------------------------------------------------------------------------------------ what it reads

    fn file(&self, name: &str) -> Result<Value> {
        Ok(state(&self.request.runtime, name)?.into())
    }

    /// One operation of the paper ledger.
    fn ledger(&self, op: &str, more: &Value) -> Step<Value> {
        let mut body = self.request.body["ledger"].as_object().cloned().unwrap_or_default();
        body.insert("op".into(), op.into());
        body.insert("at".into(), Moment::ist(self.timer.now()).iso().into());
        body.extend(more.as_object().into_iter().flatten().map(|(k, v)| (k.clone(), v.clone())));
        let request = Request {
            body: body.into(),
            runtime: self.request.runtime.clone(),
            now: self.timer.now(),
            calendar: self.request.calendar.clone(),
        };
        let text = ledger::call(&request)?;
        let mut reply: Value = serde_json::from_str(&text).map_err(|e| Error(format!("Ledger: {e}")))?;
        match reply["refused"].as_str() {
            Some(why) => Err(Stop::Refused(why.into())),
            None => Ok(reply["value"].take()),
        }
    }

    fn controls(&self) -> Step<Value> {
        self.ledger("controls", &Value::Null)
    }

    fn open_ledger(&self) -> Result<Connection> {
        readonly(Path::new(self.request.body["ledger"]["path"].as_str().unwrap_or_default()))
    }

    fn closed_trade(&self, symbol: &str) -> Step<Option<Value>> {
        let sql = "SELECT data FROM closed WHERE json_extract(data,'$.symbol')=? ORDER BY id DESC LIMIT 1";
        let found: Option<String> = self.open_ledger()?.query_row(sql, [symbol], |r| r.get(0)).optional()?;
        Ok(found.map(|text| serde_json::from_str(&text).map_err(|e| Error(format!("Damaged ledger entry: {e}")))).transpose()?)
    }

    /// (day, minutes after midnight), IST.
    fn clock(&self) -> (i64, i64) {
        let (day, seconds) = ist(self.timer.now());
        (day, seconds as i64 / 60)
    }

    fn trading_day(&self) -> bool {
        self.request.calendar.session(at(self.clock().0, 11 * 60) as f64).open
    }

    fn noted(&self, key: &str, day: &str) -> bool {
        self.state.get(key).and_then(Value::as_str) == Some(day)
    }

    // ------------------------------------------------------------------------------------ what it says

    fn status_text(&self) -> Step<String> {
        let c = self.controls()?;
        let now = self.timer.now();
        let (_, minute) = self.clock();
        let (feed, startup) = (self.file("provider_status.json")?, self.file("startup.json")?);
        let halted = if truthy(c.get("halted")) { format!(" · <b>HALTED</b> {}", or(&c["reason"], "")) } else { String::new() };
        let label = if truthy(feed.get("label")) { &feed["label"] } else { &feed["active"] };
        let status = self.request.calendar.status(now);
        let mut lines = vec![
            format!("<b>ZILLERS India</b> · {status} · {:02}:{:02} IST", minute / 60, minute % 60),
            format!(
                "Fleet: <b>{}</b> ({}){halted}",
                if truthy(c.get("running")) { "RUNNING" } else { "STOPPED" },
                esc(&shown(&c["mode"]))
            ),
            format!("Entries: {}", if truthy(self.file("entries.json")?.get("paused")) { "paused" } else { "allowed" }),
            format!(
                "Data: {} ({})",
                or(label, "not checked"),
                if truthy(feed.get("realtime")) { "real time" } else { "may be delayed" }
            ),
            format!("Checks: {}", esc(&startup.get("verdict").map_or_else(|| "not run".into(), shown))),
        ];
        if let Some(beat) = self.file("fleet.json")?["stamp"].as_f64().filter(|t| *t != 0.0) {
            let ((day, seconds), names) = (ist(beat), "JanFebMarAprMayJunJulAugSepOctNovDec");
            let ((_, month, date), minute) = (year_month_day(day), seconds as i64 / 60);
            let month = &names[(month as usize - 1) * 3..][..3];
            lines.push(format!("Heartbeat: {date:02} {month} {:02}:{:02} IST", minute / 60, minute % 60));
        }
        Ok(lines.join("\n"))
    }

    fn pnl_text(&self, report: &Value) -> Step<String> {
        let today = iso(self.clock().0);
        let days = report["equity"].as_array().map_or(&[][..], Vec::as_slice);
        let day_result = match days.iter().find(|e| e["day"] == *today) {
            Some(day) => number(day, "last")? - number(day, "opening")?,
            None => 0.0,
        };
        let start = number(&self.request.body["ledger"]["risk"], "initial_nav")?;
        let win = report["win_rate"].as_f64().map_or("—".into(), |w| format!("{:.0}%", w * 100.0));
        let nav = number(report, "nav")?;
        Ok(format!(
            "<b>Paper account</b>\nNAV {} ({} since start)\nToday {} · realised all-time {}\n\
             Open positions {} · trades closed today {}\nWin rate {win} · charges paid {}",
            rupees(Some(nav)),
            percent(nav / start - 1.0, 1),
            rupees(Some(day_result)),
            amount(&report["realised"]),
            report["positions"].as_array().map_or(0, Vec::len),
            closed_on(report, &today).count(),
            amount(&report["charges"])
        ))
    }

    fn positions_text(&self) -> Step<String> {
        let positions = self.ledger("positions", &Value::Null)?;
        let positions = positions.as_array().filter(|p| !p.is_empty());
        let Some(positions) = positions else { return Ok("No open paper positions.".into()) };
        let mut lines = vec!["<b>Open paper positions</b>".to_owned()];
        for p in positions {
            let result = (number(p, "mark")? - number(p, "entry")?) * number(p, "qty")?;
            lines.push(format!(
                "{} · {} @ {} → {} ({}) · stop {} · target {} · {}",
                esc(&shown(&p["symbol"])),
                shown(&p["qty"]),
                amount(&p["entry"]),
                amount(&p["mark"]),
                rupees(Some(result)),
                amount(&p["stop"]),
                amount(&p["target"]),
                p.get("strategy").map_or_else(String::new, |s| esc(&shown(s)))
            ));
        }
        Ok(lines.join("\n"))
    }

    fn top_text(&self, count: usize) -> Step<String> {
        let ranking = potential::rank(self.request)?;
        let rows = ranking["rows"].as_array().map_or(&[][..], Vec::as_slice);
        let rows = &rows[..rows.len().min(count)];
        if rows.is_empty() {
            return Ok("The potential ranking is still computing; try again in a minute.".into());
        }
        let controls = self.file("controls.json")?;
        let regime = &controls["regime"];
        let mut lines = vec![format!("<b>Top {} by ZILLERS potential</b> (research ranking, not advice)", rows.len())];
        if let Some(vix) = regime["vix"].as_f64().filter(|v| *v != 0.0) {
            let nifty = if truthy(regime.get("nifty")) { shown(&regime["nifty"]) } else { "—".into() };
            lines.push(format!("India VIX {vix:.1} · NIFTY {nifty}"));
        }
        for (i, r) in rows.iter().enumerate() {
            let near = r["high52"].as_f64().map_or_else(String::new, |h| format!(" · {:.0}% of 52-week high", h * 100.0));
            let score = r["score"].as_f64().unwrap_or(0.0);
            lines.push(format!("{}. {} · score {score:.2}{near}", i + 1, esc(&shown(&r["symbol"]))));
        }
        Ok(lines.join("\n"))
    }

    // ------------------------------------------------------------------------------------ commands

    /// The answer to a command; `None` for one that the bot does not know.
    fn answer(&self, command: &str, user: &Value) -> Step<Option<String>> {
        let name = or(&user["first_name"], "admin");
        let admin = user["id"].as_i64().is_some_and(|id| self.admins.contains(&id));
        Ok(Some(match command {
            "/start" | "/help" => HELP.into(),
            "/status" => self.status_text()?,
            "/pnl" => self.pnl_text(&self.ledger("report", &Value::Null)?)?,
            "/positions" => self.positions_text()?,
            "/top" => self.top_text(10)?,
            "/halt" | "/pause" | "/resume" if !admin => "Only the administrator can do that.".into(),
            "/halt" => {
                self.ledger("control", &json!({"action": "halt", "mode": "PAPER", "generation": null}))?;
                format!("🛑 Halt engaged by {name}. Release it on the terminal with the admin password.")
            }
            "/pause" | "/resume" => {
                let paused = command == "/pause";
                let entries = json!({"paused": paused, "at": self.timer.now(), "by": "telegram"});
                replace(&self.request.runtime.join("india").join("entries.json"), &dumps(&entries))?;
                let done = if paused { "⏸ New entries paused" } else { "▶️ New entries allowed" };
                format!("{done} by {name}. Open positions keep their exits.")
            }
            _ => return Ok(None),
        }))
    }

    /// Other chats and plain messages are ignored.
    fn handle(&self, update: &Value) -> Step<()> {
        let message = if truthy(update.get("message")) { &update["message"] } else { &update["edited_message"] };
        let text = message["text"].as_str().unwrap_or_default().trim();
        if message["chat"]["id"].as_i64() != Some(self.group) || !text.starts_with('/') {
            return Ok(());
        }
        let word = text.split_whitespace().next().unwrap_or_default();
        let command = word.split('@').next().unwrap_or_default().to_lowercase();
        // A command that fails never stops the bot.
        let reply = match self.answer(&command, &message["from"]) {
            Ok(None) => return Ok(()),
            Ok(Some(reply)) => reply,
            Err(Stop::Refused(why)) => format!("Could not do that: {}", esc(cut(&why, 150))),
            Err(_) => "Could not do that: internal error".into(),
        };
        self.send(&reply)
    }

    fn poll(&mut self) -> Step<usize> {
        let offset = self.state.get("offset").and_then(Value::as_i64).unwrap_or(0).to_string();
        let timeout = self.request.body["timeout"].as_i64().unwrap_or(20);
        let (wait, kinds) = (timeout.to_string(), r#"["message", "edited_message"]"#);
        let asked = [("offset", offset.as_str()), ("timeout", wait.as_str()), ("allowed_updates", kinds)];
        let updates = self.api("getUpdates", &asked, timeout as f64)?;
        let updates = updates.as_array().map_or(&[][..], Vec::as_slice);
        for update in updates {
            let id = update["update_id"].as_i64().ok_or_else(|| Error("An update has no number".into()))?;
            self.save("offset", (id + 1).into())?;
            self.handle(update)?;
        }
        Ok(updates.len())
    }

    // ------------------------------------------------------------------------------------ alerts

    /// Posts new trades and safety events. The first pass only notes where the events are.
    fn alerts(&mut self) -> Step<usize> {
        let Some(last) = self.state.get("event_id").and_then(Value::as_i64) else {
            let newest = "SELECT coalesce(max(id),0) FROM events";
            let newest: i64 = self.open_ledger()?.query_row(newest, [], |r| r.get(0))?;
            self.save("event_id", newest.into())?;
            return Ok(0);
        };
        let new = "SELECT id,stamp,kind,symbol,detail FROM events WHERE id>? ORDER BY id LIMIT 200";
        let events = records(&self.open_ledger()?, new, [last])?;
        let mut sent = 0;
        for event in events {
            let event = Value::from(event);
            if event["kind"] == "EntryPaused" {
                let day = event["stamp"].as_str().unwrap_or_default();
                let day = cut(day, 10).to_owned();
                if self.noted("paused_note", &day) {
                    continue; // one note a day, not one for every signal
                }
                self.state.insert("paused_note".into(), day.into());
            }
            if let Some(text) = self.event_text(&event)? {
                self.send(&text)?;
                sent += 1;
            }
            self.save("event_id", event["id"].clone())?;
        }
        Ok(sent)
    }

    fn event_text(&self, event: &Value) -> Step<Option<String>> {
        let detail = event["detail"].as_str().filter(|t| !t.is_empty()).unwrap_or("{}");
        let detail: Value = serde_json::from_str(detail).map_err(|e| Error(format!("Damaged event: {e}")))?;
        let symbol = event["symbol"].as_str().unwrap_or_default();
        let headline = match event["kind"].as_str().unwrap_or_default() {
            "Fill" if detail["side"] == "BUY" => return self.bought(symbol, &detail).map(Some),
            "PositionClosed" => return self.sold(symbol, &detail),
            "HALT" => "🛑 HALT engaged",
            "RELEASE" => "✅ Halt released",
            "START" => "▶️ Paper fleet started",
            "STOP" => "⏹ Paper fleet stopped",
            "SystemAlert" => "⚠️ System alert",
            "EntryPaused" => "⏸ Entry skipped (paused)",
            _ => return Ok(None),
        };
        let mut reason = detail["reason"].clone();
        if event["kind"] == "HALT" && !truthy(Some(&reason)) {
            reason = self.controls()?["reason"].take();
        }
        let about = if symbol.is_empty() { String::new() } else { format!(" · {}", esc(symbol)) };
        let reason = if truthy(Some(&reason)) { format!("\n{}", esc(&shown(&reason))) } else { String::new() };
        Ok(Some(format!("{headline}{about}{reason}")))
    }

    fn bought(&self, symbol: &str, detail: &Value) -> Step<String> {
        // The open position, or the closed trade that it has become since.
        let mut positions = self.ledger("positions", &Value::Null)?;
        let open = positions.as_array_mut().and_then(|all| all.iter_mut().find(|p| p["symbol"] == symbol)).map(Value::take);
        let position = match open {
            Some(position) => position,
            None => self.closed_trade(symbol)?.unwrap_or_default(),
        };
        Ok(format!(
            "🟢 <b>BUY {}</b> (paper) · {} @ {}\nStop {} · target {} · {} · {}",
            esc(symbol),
            shown(&detail["qty"]),
            amount(&detail["price"]),
            amount(&position["stop"]),
            amount(&position["target"]),
            position.get("strategy").map_or_else(String::new, |s| esc(&shown(s))),
            esc(&shown(&detail["product"]))
        ))
    }

    fn sold(&self, symbol: &str, detail: &Value) -> Step<Option<String>> {
        let Some(trade) = self.closed_trade(symbol)? else { return Ok(None) };
        let (net, cost) = (number(&trade, "net")?, number(&trade, "entry")? * number(&trade, "qty")?);
        Ok(Some(format!(
            "{} <b>SELL {}</b> (paper) · {} @ {}\nNet {} ({}) after charges · {}",
            if net > 0.0 { "✅" } else { "🔻" },
            esc(symbol),
            shown(&trade["qty"]),
            amount(&trade["exit"]),
            rupees(Some(net)),
            percent(net / cost.max(1.0), 2),
            detail.get("reason").map_or_else(String::new, |r| esc(&shown(r)))
        )))
    }

    // ------------------------------------------------------------------------------------ warnings

    /// Failed startup checks, an expired FYERS login, and a silent fleet during the session.
    fn health(&mut self) -> Step<usize> {
        let mut sent = 0;
        let startup = self.file("startup.json")?;
        let verdict = &startup["verdict"];
        let known = self.state.get("verdict").unwrap_or(&Value::Null);
        if truthy(Some(verdict)) && !truthy(startup.get("running")) && verdict != known {
            let text = shown(verdict);
            if !text.to_lowercase().contains("passed") {
                self.send(&format!("⚠️ <b>System checks</b>: {}", esc(&text)))?;
                sent += 1;
            }
            self.save("verdict", verdict.clone())?;
        }
        let (day, minute) = self.clock();
        let today = iso(day);
        if self.trading_day() && (7 * 60..16 * 60).contains(&minute) && !self.noted("token_note", &today) {
            // One reminder a day: the login is renewed in a browser on the laptop. Python reads the time from .env.
            if self.request.body["token_expiry"].as_f64().is_some_and(|t| t <= self.timer.now() + 1800.0) {
                self.send(LOGIN_NEEDED)?;
                self.save("token_note", today.into())?;
                sent += 1;
            }
        }
        let controls = self.controls()?;
        let beat = self.file("fleet.json")?["stamp"].as_f64().unwrap_or(0.0);
        let silent = self.request.calendar.session(self.timer.now()).open && self.timer.now() - beat > HEARTBEAT_STALE;
        let running = truthy(controls.get("running"));
        let stale = running && silent;
        let warned = truthy(self.state.get("stale"));
        if stale && !warned {
            self.send(HEARTBEAT_LOST)?;
            sent += 1;
        }
        if stale != warned {
            self.save("stale", if running { stale.into() } else { controls["running"].clone() })?;
        }
        Ok(sent)
    }

    /// Morning picks and the daily summary, on days with a session.
    fn scheduled(&mut self) -> Step<usize> {
        let (day, minute) = self.clock();
        let today = iso(day);
        if !self.trading_day() {
            return Ok(0);
        }
        let mut sent = 0;
        if (PICKS_AT..15 * 60).contains(&minute) && !self.noted("picks_day", &today) {
            self.send(&format!("🌅 <b>Morning picks</b>\n{}\nPaper research only.", self.top_text(5)?))?;
            self.save("picks_day", today.clone().into())?;
            sent += 1;
        }
        if minute >= SUMMARY_AT && !self.noted("summary_day", &today) {
            let report = self.ledger("report", &Value::Null)?;
            let mut ends: Option<(&Value, &Value)> = None;
            for trade in closed_on(&report, &today) {
                let (best, worst) = ends.unwrap_or((trade, trade));
                let net = number(trade, "net")?;
                let best = if net > number(best, "net")? { trade } else { best };
                ends = Some((best, if net < number(worst, "net")? { trade } else { worst }));
            }
            let trades = match ends {
                Some((best, worst)) => {
                    let one = |t: &Value| format!("{} {}", esc(&shown(&t["symbol"])), amount(&t["net"]));
                    format!("Best: {} · worst: {}", one(best), one(worst))
                }
                None => "No trades closed today.".into(),
            };
            let (account, positions) = (self.pnl_text(&report)?, self.positions_text()?);
            self.send(&format!("📊 <b>Daily summary</b>\n{account}\n{trades}\n{positions}"))?;
            self.save("summary_day", today.into())?;
            sent += 1;
        }
        Ok(sent)
    }

    fn pass(&mut self) -> Step<Value> {
        Ok(json!([self.poll()?, self.alerts()?, self.health()?, self.scheduled()?]))
    }
}

fn closed_on<'a>(report: &'a Value, day: &'a str) -> impl Iterator<Item = &'a Value> {
    let trades = report["trades"].as_array().into_iter().flatten();
    trades.filter(move |t| t["closed"].as_str().is_some_and(|at| cut(at, 10) == day))
}

/// Writes a file as a whole: a reader sees the old or the new text.
fn replace(path: &Path, text: &str) -> Result<()> {
    let failed = |e: std::io::Error| Error(format!("{}: {}", path.file_name().unwrap_or_default().display(), e.kind()));
    if let Some(folder) = path.parent() {
        fs::create_dir_all(folder).map_err(failed)?;
    }
    let new = path.with_extension("rust.tmp");
    fs::write(&new, text).map_err(failed)?;
    fs::rename(&new, path).map_err(failed)
}

/// `pass` answers with the number of commands, alerts, warnings and daily messages; `say` sends one text.
pub fn call(request: &Request) -> Result<Value> {
    let mut bot = Bot::new(request)?;
    let done = match request.body["op"].as_str() {
        Some("pass") => bot.pass(),
        Some("say") => bot.send(request.body["text"].as_str().unwrap_or_default()).map(|()| Value::Null),
        other => return Err(Error(format!("Unknown Telegram operation {other:?}"))),
    };
    let mut out = Map::new();
    match done {
        Ok(value) => out.insert("value".into(), value),
        Err(Stop::Telegram(text) | Stop::Refused(text)) => out.insert("failed".into(), text.into()),
        Err(Stop::Core(e)) => return Err(e),
    };
    if request.body["waiting"].is_number() {
        out.insert("held_back".into(), json!(*bot.timer.held_back.borrow())); // for the tests
    }
    Ok(out.into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn money_and_text() {
        for (v, text) in [
            (1_234_567.891, "₹12,34,567.89"),
            (-950.0, "-₹950.00"),
            (0.0, "₹0.00"),
            (1000.0, "₹1,000.00"),
            (99_999.0, "₹99,999.00"),
            (100_000.0, "₹1,00,000.00"),
            (1e9, "₹1,00,00,00,000.00"),
        ] {
            assert_eq!(rupees(Some(v)), text);
        }
        assert_eq!((rupees(None), percent(0.01234, 2), percent(-0.5, 1)), ("—".into(), "+1.23%".into(), "-50.0%".into()));
        assert_eq!(esc("M&M <b>"), "M&amp;M &lt;b&gt;");
        assert_eq!((cut("₹12", 2), cut("ab", 5)), ("₹1", "ab"));
        assert_eq!((shown(&json!(26000.0)), shown(&Value::Null)), ("26000.0".into(), "None".into()));
    }
}
