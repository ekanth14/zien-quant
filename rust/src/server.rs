//! The terminal's web server, on 127.0.0.1 only. It answers pages, their files and the routes that need nothing but the archive
//! and the ledger. Everything else (sign-in, every change, research) goes to `Handler` in `__main__.py`: Python fetches such a
//! request with `zillers_next` and answers it with `zillers_answer`. So the rules for signing in and for changes exist once.
use serde_json::{Map, Value, json};
use std::collections::{HashMap, VecDeque};
use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::{Ipv4Addr, Shutdown, TcpListener, TcpStream};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{Sender, channel};
use std::sync::{Arc, Condvar, LazyLock, Mutex, MutexGuard};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use crate::clock::Calendar;
use crate::listing::{self, read_state};
use crate::python::truthy;
use crate::{Error, Request, Result, ledger, potential, scan};

const MAX_HEAD: u64 = 65_536;
const MAX_HEADERS: usize = 100;
/// The largest request that `do_POST` accepts.
const MAX_BODY: usize = 8192;
/// How long a browser may take to send its request.
const PATIENCE: Duration = Duration::from_secs(30);
/// Seconds that these are shown before new ones are made, as in service.py and potential.py.
const MARKETS_AGE: f64 = 60.0;
/// Stocks the fleet watches unless the admin chose a number, as in `service.WATCHED`.
const WATCHED: u64 = 20;
const SCAN_AGE: f64 = 75.0;
const RANKING_AGE: f64 = 1800.0;

static SERVERS: LazyLock<Mutex<HashMap<u64, Server>>> = LazyLock::new(Mutex::default);
static NUMBERS: AtomicU64 = AtomicU64::new(1);

struct Server {
    shared: Arc<Shared>,
    accepting: JoinHandle<()>,
}

/// What Python may change while the server runs.
struct Live {
    /// The request that carried it: folders and settings.
    body: Value,
    runtime: PathBuf,
    calendar: Calendar,
    state: PathBuf,
    /// When each sign-in ends.
    sessions: HashMap<String, Instant>,
}

impl Live {
    fn read(request: &Request) -> Result<Self> {
        let sessions = request.body["sessions"].as_object().into_iter().flatten();
        let left = |v: &Value| Duration::try_from_secs_f64(v.as_f64().unwrap_or(0.0)).unwrap_or_default();
        Ok(Self {
            body: json!({"scanner": request.body["scanner"]}),
            runtime: request.runtime.clone(),
            calendar: request.calendar.clone(),
            state: text(&request.body, "state")?.into(),
            sessions: sessions.map(|(token, v)| (token.clone(), Instant::now() + left(v))).collect(),
        })
    }
}

type Kept<T> = Mutex<Option<(f64, Arc<T>)>>;

struct Shared {
    port: u16,
    assets: PathBuf,
    /// Path to file name.
    pages: HashMap<String, String>,
    /// File name ending to content type.
    types: HashMap<String, String>,
    /// Sent with every answer.
    headers: Vec<(String, String)>,
    /// The fields of a request to the ledger; null without a ledger.
    ledger: Value,
    /// What potential.py adds to a ranking.
    about_ranking: Map<String, Value>,
    live: Mutex<Live>,
    closed: AtomicBool,
    waiting: Mutex<VecDeque<String>>,
    arrived: Condvar,
    answers: Mutex<HashMap<u64, Sender<Reply>>>,
    markets: Kept<String>,
    scan: Kept<String>,
    ranking: Kept<Map<String, Value>>,
}

struct Reply {
    status: u16,
    mime: String,
    cookie: Option<String>,
    location: Option<String>,
    body: Vec<u8>,
}

impl Reply {
    fn json(status: u16, body: String) -> Self {
        Self { status, mime: "application/json".into(), cookie: None, location: None, body: body.into_bytes() }
    }

    fn error(status: u16, text: &str) -> Self {
        Self::json(status, json!({ "error": text }).to_string())
    }
}

struct Http {
    method: String,
    target: String,
    headers: Vec<(String, String)>,
    body: Vec<u8>,
}

impl Http {
    fn header(&self, name: &str) -> Option<&str> {
        self.headers.iter().find(|(key, _)| key.eq_ignore_ascii_case(name)).map(|(_, value)| value.as_str())
    }

    fn cookies(&self) -> impl Iterator<Item = (&str, &str)> {
        let sent = self.headers.iter().filter(|(key, _)| key.eq_ignore_ascii_case("Cookie"));
        sent.flat_map(|(_, value)| value.split(';')).filter_map(|pair| pair.trim().split_once('='))
    }
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

fn text<'a>(body: &'a Value, key: &str) -> Result<&'a str> {
    body[key].as_str().ok_or_else(|| Error(format!("Request has no {key}")))
}

fn texts(body: &Value, key: &str) -> HashMap<String, String> {
    let pairs = body[key].as_object().into_iter().flatten();
    pairs.filter_map(|(k, v)| Some((k.clone(), v.as_str()?.to_owned()))).collect()
}

fn time() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs_f64()
}

/// The kept value while `fresh(when it was made)`, else a new one: made once, while the others wait for it.
fn kept<T>(slot: &Kept<T>, fresh: impl Fn(f64) -> bool, make: impl FnOnce() -> Result<T>) -> Result<Arc<T>> {
    let mut slot = lock(slot);
    if let Some((_, value)) = slot.as_ref().filter(|(at, _)| fresh(*at)) {
        return Ok(value.clone());
    }
    let (now, value) = (time(), Arc::new(make()?));
    *slot = Some((now, value.clone()));
    Ok(value)
}

/// Made in this stretch of `seconds`, like Python's `lru_cache` on `time.time() // seconds`.
fn same_stretch(seconds: f64) -> impl Fn(f64) -> bool {
    let now = (time() / seconds).floor();
    move |at| (at / seconds).floor() >= now
}

/// Two JSON objects, neither of them empty, as one.
fn joined(a: &str, b: &Value) -> String {
    format!("{},{}", &a[..a.len() - 1], &b.to_string()[1..])
}

// -------------------------------------------------------------------------------------------- one request

/// Bytes as text, one character for each: Python turns it back into the same bytes.
fn latin(bytes: &[u8]) -> String {
    bytes.iter().map(|b| *b as char).collect()
}

/// The request, or the status that refuses it. `None` when the browser sent nothing.
fn receive(stream: &TcpStream) -> io::Result<Option<std::result::Result<Http, u16>>> {
    stream.set_read_timeout(Some(PATIENCE))?;
    stream.set_write_timeout(Some(PATIENCE))?;
    let mut reader = BufReader::new(stream.take(MAX_HEAD + MAX_BODY as u64));
    let (mut read, mut lines) = (0, Vec::new());
    loop {
        let mut line = Vec::new();
        read += reader.read_until(b'\n', &mut line)? as u64;
        if line.last() != Some(&b'\n') {
            return Ok((read > 0).then_some(Err(if read >= MAX_HEAD { 431 } else { 400 })));
        }
        line.truncate(line.len() - if line.ends_with(b"\r\n") { 2 } else { 1 });
        if read > MAX_HEAD || lines.len() > MAX_HEADERS {
            return Ok(Some(Err(431)));
        }
        if line.is_empty() {
            break;
        }
        lines.push(latin(&line));
    }
    Ok(Some(match head(&lines) {
        None => Err(400),
        Some(mut http) => {
            // Python refuses any other length without looking at the body.
            let length = http.header("Content-Length").and_then(|n| n.parse().ok()).filter(|n| *n <= MAX_BODY);
            http.body.resize(length.unwrap_or(0), 0);
            reader.read_exact(&mut http.body)?;
            Ok(http)
        }
    }))
}

fn head(lines: &[String]) -> Option<Http> {
    let (first, rest) = lines.split_first()?;
    let words: Vec<&str> = first.split(' ').collect();
    let [method, target, version] = words[..] else { return None };
    let sound = target.starts_with('/') && target.bytes().all(|b| b.is_ascii_graphic() && b != b'#');
    if !sound || !version.starts_with("HTTP/1.") {
        return None;
    }
    let name = |c: char| c.is_ascii_alphanumeric() || "!#$%&'*+-.^_`|~".contains(c);
    let headers = rest.iter().map(|line| {
        let (key, value) = line.split_once(':').filter(|(key, _)| !key.is_empty() && key.chars().all(name))?;
        Some((key.to_owned(), value.trim_matches([' ', '\t']).to_owned()))
    });
    Some(Http {
        method: method.into(),
        target: format!("/{}", target.trim_start_matches('/')),
        headers: headers.collect::<Option<_>>()?,
        body: Vec::new(),
    })
}

fn status_text(status: u16) -> &'static str {
    match status {
        200 => "OK",
        202 => "Accepted",
        400 => "Bad Request",
        401 => "Unauthorized",
        403 => "Forbidden",
        404 => "Not Found",
        409 => "Conflict",
        422 => "Unprocessable Entity",
        429 => "Too Many Requests",
        431 => "Request Header Fields Too Large",
        500 => "Internal Server Error",
        501 => "Not Implemented",
        _ => "Status",
    }
}

impl Shared {
    fn write(&self, stream: &mut &TcpStream, reply: &Reply) -> io::Result<()> {
        let mut head = format!("HTTP/1.1 {} {}\r\n", reply.status, status_text(reply.status));
        let (length, close) = (reply.body.len().to_string(), "close".to_owned());
        let own = [("Content-Type", &reply.mime), ("Content-Length", &length), ("Connection", &close)];
        let own = own.into_iter().chain(reply.cookie.iter().map(|c| ("Set-Cookie", c)));
        let own = own.chain(reply.location.iter().map(|l| ("Location", l)));
        for (key, value) in own.chain(self.headers.iter().map(|(k, v)| (k.as_str(), v))) {
            if value.chars().any(char::is_control) {
                return Err(io::Error::other("A header with a control character"));
            }
            head += &format!("{key}: {value}\r\n");
        }
        stream.write_all(&[head.as_bytes(), b"\r\n", &reply.body].concat())?;
        // Take what is left of the request: closing with unread data would cut off the answer on Windows.
        stream.shutdown(Shutdown::Write)?;
        stream.set_read_timeout(Some(Duration::from_millis(250)))?;
        io::copy(&mut stream.take(MAX_HEAD), &mut io::sink()).map(|_| ())
    }

    fn serve(&self, stream: &TcpStream) -> io::Result<()> {
        let reply = match receive(stream)? {
            None => return Ok(()),
            Some(Err(status)) => Some(Reply::error(status, "Request not understood")),
            Some(Ok(http)) => self.reply(&http),
        };
        // Without an answer (the terminal is closing) the connection just ends.
        reply.map_or(Ok(()), |reply| self.write(&mut &*stream, &reply))
    }

    fn reply(&self, http: &Http) -> Option<Reply> {
        let (get, port) = (http.method == "GET", self.port);
        if !get && http.method != "POST" {
            return Some(Reply::error(501, "Unsupported method"));
        }
        if !http.header("Host").is_some_and(|h| h == format!("127.0.0.1:{port}") || h == format!("localhost:{port}")) {
            return Some(Reply::error(403, if get { "Loopback host required" } else { "Use the local terminal" }));
        }
        let own = if get { catch_unwind(AssertUnwindSafe(|| self.own(http))).ok().flatten() } else { None };
        own.or_else(|| self.ask_python(http))
    }

    // ---------------------------------------------------------------------------------------- without Python

    /// The answer to a GET that needs no Python. A route that fails here is left to Python too.
    fn own(&self, http: &Http) -> Option<Reply> {
        let (path, query) = http.target.split_once('?').unwrap_or((&http.target, ""));
        let path = path.trim_end_matches('/');
        let path = if path.is_empty() { "/" } else { path };
        if let Some(page) = self.pages.get(path) {
            let body = std::fs::read(self.assets.join(page)).ok()?;
            return Some(Reply { mime: "text/html; charset=utf-8".into(), body, ..Reply::json(200, String::new()) });
        }
        if path.starts_with("/invite/") {
            return None;
        }
        if !path.starts_with("/api/") {
            return Some(self.asset(path).unwrap_or_else(|| Reply::error(404, "Not found")));
        }
        let signed = self.signed(http);
        // Viewers, and sign-ins kept from before a restart, are known to Python only.
        let known = |name| http.cookies().any(|(key, _)| key == name);
        if !signed
            && ["/api/status", "/api/pnl", "/api/bots"].contains(&path)
            && (known("india_viewer") || known("india_session"))
        {
            return None;
        }
        self.data(path, query, signed).ok().flatten()
    }

    /// Only real files inside static/, with a known type.
    fn asset(&self, path: &str) -> Option<Reply> {
        let name = path.strip_prefix('/')?;
        let mime = self.types.get(&name[name.rfind('.')?..])?;
        let plain = |part: &str| {
            let sound = |b: u8| b.is_ascii_alphanumeric() || b"._-".contains(&b);
            !part.starts_with('.') && !part.is_empty() && part.bytes().all(sound)
        };
        if !name.split('/').all(plain) {
            return None;
        }
        let file = self.assets.join(name).canonicalize().ok()?;
        if !file.starts_with(&self.assets) || !file.is_file() {
            return None;
        }
        Some(Reply { mime: mime.clone(), body: std::fs::read(file).ok()?, ..Reply::json(200, String::new()) })
    }

    fn signed(&self, http: &Http) -> bool {
        let live = lock(&self.live);
        http.cookies()
            .any(|(key, token)| key == "india_session" && live.sessions.get(token).is_some_and(|end| *end > Instant::now()))
    }

    fn request(&self, more: Value) -> Request {
        let live = lock(&self.live);
        let mut body = live.body.clone();
        if let (Value::Object(body), Value::Object(more)) = (&mut body, more) {
            body.extend(more);
        }
        Request { body, runtime: live.runtime.clone(), now: time(), calendar: live.calendar.clone() }
    }

    fn file(&self, name: &str) -> Result<Value> {
        let folder = lock(&self.live).state.clone();
        Ok(read_state(&folder, name)?.into())
    }

    /// One reading operation of the paper ledger, as JSON text.
    fn ledger(&self, op: &str) -> Result<String> {
        let mut fields = self.ledger.clone();
        fields["op"] = op.into();
        let reply = ledger::call(&self.request(fields))?;
        let value = reply.strip_prefix("{\"value\":").and_then(|v| v.strip_suffix('}'));
        value.map(str::to_owned).ok_or_else(|| Error("The ledger refused".into()))
    }

    fn controls(&self) -> Result<Value> {
        serde_json::from_str(&self.ledger("controls")?).map_err(|e| Error(format!("Ledger: {e}")))
    }

    fn data(&self, path: &str, query: &str, signed: bool) -> Result<Option<Reply>> {
        let limit = query.strip_prefix("limit=").filter(|n| path == "/api/potential" && n.len() < 9);
        let limit = limit.and_then(|n| n.bytes().all(|b| b.is_ascii_digit()).then(|| n.parse::<usize>().ok())?);
        if !query.is_empty() && limit.is_none() {
            return Ok(None); // Python reads and checks parameters
        }
        let ledger = ["/api/status", "/api/live/controls", "/api/scanner", "/api/pnl", "/api/bots"];
        if self.ledger.is_null() && ledger.contains(&path) {
            return Ok(None);
        }
        let flag = |row: &Value, key: &str| truthy(row.get(key));
        Ok(Some(Reply::json(
            200,
            match path {
                "/api/status" => {
                    let (c, request) = (self.controls()?, self.request(Value::Null));
                    let (now, calendar) = (request.now, &request.calendar);
                    json!({"mode": c["mode"], "running": flag(&c, "running"), "halted": flag(&c, "halted"), "reason": c["reason"],
                           "beat": self.file("fleet.json")?.get("stamp"), "session": calendar.describe(now),
                           "next_event": calendar.next_event(now), "authenticated": signed, "viewer": null})
                    .to_string()
                }
                "/api/live/controls" => {
                    let (c, watch, entries) = (self.controls()?, self.file("watchlist.json")?, self.file("entries.json")?);
                    let or = |key: &str, other: Value| watch.get(key).cloned().unwrap_or(other);
                    json!({"paused": flag(&entries, "paused"), "pinned": or("pinned", json!([])), "picks": or("picks", json!(WATCHED)),
                           "running": flag(&c, "running"), "halted": flag(&c, "halted")})
                    .to_string()
                }
                "/api/markets" => self.markets()?.to_string(),
                "/api/scanner" => {
                    let c = self.controls()?;
                    let more =
                        json!({"mode": c["mode"], "running": flag(&c, "running"), "rotation": self.file("rotation.json")?});
                    joined(&self.scan()?, &more)
                }
                "/api/potential" => {
                    let ranking = self.ranking()?;
                    let rows = ranking["rows"].as_array().map_or(&[][..], Vec::as_slice);
                    let rows = &rows[..rows.len().min(limit.unwrap_or(200).clamp(1, 2000))];
                    let about: Map<String, Value> =
                        ranking.iter().filter(|(k, _)| *k != "rows").map(|(k, v)| (k.clone(), v.clone())).collect();
                    joined(&Value::Object(about).to_string(), &json!({ "rows": rows }))
                }
                "/api/pnl" | "/api/bots" if !signed => {
                    return Ok(Some(Reply::error(401, "Sign in to view your paper account")));
                }
                "/api/pnl" => self.ledger("report")?,
                "/api/bots" => format!("{{\"rows\":{}}}", self.ledger("bots")?),
                _ => return Ok(None),
            },
        )))
    }

    fn markets(&self) -> Result<Arc<String>> {
        kept(&self.markets, same_stretch(MARKETS_AGE), || {
            let mut rows = json!(listing::markets(&self.request(Value::Null))?);
            rows.as_array_mut().into_iter().for_each(|rows| rows.retain(|r| r["series"] == "EQ"));
            Ok(json!({ "rows": rows }).to_string())
        })
    }

    fn scan(&self) -> Result<Arc<String>> {
        kept(&self.scan, same_stretch(SCAN_AGE), || {
            let mut found = scan::scan(&self.request(Value::Null))?;
            if found.get("picks").is_none() {
                let rows = found["rows"].as_array().into_iter().flatten();
                let clear = rows.filter(|r| r["reasons"].as_array().is_some_and(Vec::is_empty));
                found["picks"] = clear.take(5).cloned().collect();
            }
            Ok(found.to_string())
        })
    }

    fn ranking(&self) -> Result<Arc<Map<String, Value>>> {
        let now = time();
        kept(
            &self.ranking,
            |at| now - at < RANKING_AGE,
            || {
                let mut ranking = self.about_ranking.clone();
                ranking.insert("as_of".into(), now.into());
                if let Value::Object(found) = potential::rank(&self.request(Value::Null))? {
                    ranking.extend(found);
                }
                Ok(ranking)
            },
        )
    }

    // ---------------------------------------------------------------------------------------- with Python

    /// `None` when the terminal closes before Python has answered.
    fn ask_python(&self, http: &Http) -> Option<Reply> {
        let number = NUMBERS.fetch_add(1, Ordering::Relaxed);
        let call = json!({"request": number, "method": http.method, "target": http.target, "headers": http.headers,
                          "body": latin(&http.body)});
        let (sender, answer) = channel();
        lock(&self.answers).insert(number, sender);
        lock(&self.waiting).push_back(call.to_string());
        self.arrived.notify_one();
        if self.closed.load(Ordering::SeqCst) {
            lock(&self.answers).clear(); // it may have closed just before this request was added
        }
        answer.recv().ok()
    }
}

fn shared(id: u64) -> Option<Arc<Shared>> {
    lock(&SERVERS).get(&id).map(|server| server.shared.clone())
}

/// The next request for Python; `None` when none came in time.
pub fn next(id: u64, wait: Duration) -> Option<String> {
    let closed = || Some(json!({"closed": true}).to_string());
    let Some(shared) = shared(id) else { return closed() };
    let idle = |calls: &mut VecDeque<String>| calls.is_empty() && !shared.closed.load(Ordering::SeqCst);
    let (mut calls, _) = shared.arrived.wait_timeout_while(lock(&shared.waiting), wait, idle).unwrap_or_else(|e| e.into_inner());
    if shared.closed.load(Ordering::SeqCst) { closed() } else { calls.pop_front() }
}

/// Python's answer to a request. False when nobody waits for it any more.
pub fn answer(head: &str, body: &[u8]) -> Result<bool> {
    let head: Value = serde_json::from_str(head).map_err(|e| Error(format!("Answer: {e}")))?;
    let number = |key: &str| head[key].as_u64().ok_or_else(|| Error(format!("Answer has no {key}")));
    let optional = |key: &str| head[key].as_str().map(str::to_owned);
    let reply = Reply {
        status: u16::try_from(number("status")?).unwrap_or(500),
        mime: text(&head, "mime")?.into(),
        cookie: optional("cookie"),
        location: optional("location"),
        body: body.to_vec(),
    };
    let (Some(shared), request) = (shared(number("id")?), number("request")?) else { return Ok(false) };
    let waiting = lock(&shared.answers).remove(&request);
    Ok(waiting.is_some_and(|sender| sender.send(reply).is_ok()))
}

// -------------------------------------------------------------------------------------------- start and end

fn accept(listener: &TcpListener, shared: &Arc<Shared>) {
    while !shared.closed.load(Ordering::SeqCst) {
        let Ok((stream, _)) = listener.accept() else {
            thread::sleep(Duration::from_millis(50));
            continue;
        };
        let shared = shared.clone();
        // A browser that leaves early is no error, and without a thread the connection just closes.
        let _ = thread::Builder::new().name("zillers-web".into()).spawn(move || {
            let _ = catch_unwind(AssertUnwindSafe(|| shared.serve(&stream)));
        });
    }
}

fn open(request: &Request) -> Result<Value> {
    let body = &request.body;
    let port = body["port"].as_u64().and_then(|p| u16::try_from(p).ok()).ok_or_else(|| Error("Not a port".into()))?;
    let assets = text(body, "assets")?;
    let headers = body["headers"].as_array().into_iter().flatten();
    let assets = Path::new(assets).canonicalize().map_err(|e| Error(format!("{assets}: {}", e.kind())))?;
    // The standard library asks Windows for the port alone, so a second program cannot share it.
    let listener = match TcpListener::bind((Ipv4Addr::LOCALHOST, port)) {
        Ok(listener) => listener,
        Err(e) if e.kind() == io::ErrorKind::AddrInUse => return Ok(json!({"failed": "in use"})),
        Err(e) if e.kind() == io::ErrorKind::PermissionDenied => return Ok(json!({"failed": "not allowed"})),
        Err(e) => return Err(Error(format!("Port {port}: {e}"))),
    };
    let port = listener.local_addr().map_err(|e| Error(format!("Port {port}: {e}")))?.port();
    let shared = Arc::new(Shared {
        port,
        assets,
        pages: texts(body, "pages"),
        types: texts(body, "types"),
        headers: headers.filter_map(|h| Some((h[0].as_str()?.into(), h[1].as_str()?.into()))).collect(),
        ledger: body["ledger"].clone(),
        about_ranking: body["ranking"].as_object().cloned().unwrap_or_default(),
        live: Mutex::new(Live::read(request)?),
        closed: AtomicBool::new(false),
        waiting: Mutex::default(),
        arrived: Condvar::new(),
        answers: Mutex::default(),
        markets: Mutex::default(),
        scan: Mutex::default(),
        ranking: Mutex::default(),
    });
    let id = NUMBERS.fetch_add(1, Ordering::Relaxed);
    let accepting = {
        let shared = shared.clone();
        thread::Builder::new().name("zillers-web-port".into()).spawn(move || accept(&listener, &shared))
    };
    let accepting = accepting.map_err(|e| Error(format!("No thread for the web server: {e}")))?;
    lock(&SERVERS).insert(id, Server { shared, accepting });
    Ok(json!({"id": id, "port": port}))
}

fn close(id: u64) {
    let Some(Server { shared, accepting }) = lock(&SERVERS).remove(&id) else { return };
    shared.closed.store(true, Ordering::SeqCst);
    drop(lock(&shared.waiting)); // whoever is about to wait has seen `closed` by now
    shared.arrived.notify_all();
    lock(&shared.answers).clear();
    let _ = TcpStream::connect((Ipv4Addr::LOCALHOST, shared.port)); // wakes `accept`
    let _ = accepting.join();
}

pub fn call(request: &Request) -> Result<Value> {
    let id = request.body["id"].as_u64();
    match (request.body["op"].as_str(), id) {
        (Some("open"), _) => open(request),
        (Some("configure"), Some(id)) => {
            let new = Live::read(request)?;
            Ok(shared(id).map(|shared| *lock(&shared.live) = new).is_some().into())
        }
        (Some("close"), Some(id)) => {
            close(id);
            Ok(Value::Null)
        }
        other => Err(Error(format!("Unknown server operation {other:?}"))),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn parse(text: &str) -> Option<Http> {
        head(&text.lines().map(str::to_owned).collect::<Vec<_>>())
    }

    #[test]
    fn requests() {
        let http = parse("GET //live?a=1 HTTP/1.1\nHost:  localhost:1 \nCookie: a=b").unwrap();
        assert_eq!((http.method.as_str(), http.target.as_str()), ("GET", "/live?a=1"));
        assert_eq!((http.header("host"), http.header("Origin")), (Some("localhost:1"), None));
        for bad in [
            "",
            "GET /",
            "GET  / HTTP/1.1",
            "GET / HTTP/2",
            "GET live HTTP/1.1",
            "GET http://127.0.0.1/ HTTP/1.1",
            "GET /é HTTP/1.1",
            "GET /#a HTTP/1.1",
            "GET / HTTP/1.1\nHost",
            "GET / HTTP/1.1\nHost : a",
            "GET / HTTP/1.1\nHost: a\n folded",
        ] {
            assert!(parse(bad).is_none(), "{bad}");
        }
    }

    #[test]
    fn objects_join() {
        assert_eq!(joined(r#"{"a":1}"#, &json!({"b": 2})), r#"{"a":1,"b":2}"#);
    }
}
