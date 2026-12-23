//! HTTPS through WinHTTP, the client that is part of Windows: it brings TLS, the certificates and the proxy settings, and keeps
//! connections open between calls. Elsewhere Python makes the calls.
use std::env;
use std::fmt::Write;

#[cfg_attr(not(windows), allow(dead_code))] // only Windows has a client
pub struct Call<'a> {
    pub method: &'a str,
    pub url: &'a str,
    pub headers: &'a [(&'a str, &'a str)],
    pub body: Option<&'a str>,
    /// Seconds without progress before the call is given up.
    pub timeout: f64,
    /// The largest answer to accept, in bytes.
    pub limit: usize,
    /// Nothing is lost by sending it twice: a connection that the server has closed in the meantime is opened again.
    pub repeatable: bool,
}

pub struct Answer {
    pub status: u16,
    pub body: Vec<u8>,
}

#[cfg_attr(not(windows), allow(dead_code))] // only Windows has a client
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Trouble {
    Timeout,
    Unreachable,
    TooLarge,
}

impl Trouble {
    /// What Python calls it.
    pub fn name(self) -> &'static str {
        match self {
            Self::Timeout => "TimeoutError",
            Self::Unreachable => "URLError",
            Self::TooLarge => "OverflowError",
        }
    }
}

/// Characters that never need escaping in an address.
fn plain(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b"_.-~".contains(&b)
}

/// `urllib.parse.quote(text, safe)`.
pub fn quote(text: &str, safe: &str) -> String {
    let mut out = String::new();
    for b in text.bytes() {
        if plain(b) || safe.as_bytes().contains(&b) {
            out.push(b as char);
        } else {
            let _ = write!(out, "%{b:02X}");
        }
    }
    out
}

/// `urllib.parse.urlencode(pairs, safe=safe)`.
pub fn query(pairs: &[(&str, &str)], safe: &str) -> String {
    let part = |text: &str| quote(text, &format!("{safe} ")).replace(' ', "+");
    pairs.iter().map(|(k, v)| format!("{}={}", part(k), part(v))).collect::<Vec<_>>().join("&")
}

/// Where a call really goes: (secure, host, port, path). Tests send every call to a stand-in on this computer.
fn target(url: &str, stand_in: Option<&str>) -> Option<(bool, String, u16, String)> {
    let rest = url.strip_prefix("https://")?;
    let (host, path) = rest.split_once('/').unwrap_or((rest, ""));
    let Some(stand_in) = stand_in else { return Some((true, host.into(), 443, format!("/{path}"))) };
    let port = stand_in.strip_prefix("http://127.0.0.1:")?.parse().ok()?;
    Some((false, "127.0.0.1".into(), port, format!("/{host}/{path}")))
}

pub fn send(call: &Call) -> Result<Answer, Trouble> {
    let stand_in = env::var("INDIA_FAKE_NETWORK").ok().filter(|v| !v.is_empty());
    let (secure, host, port, path) = target(call.url, stand_in.as_deref()).ok_or(Trouble::Unreachable)?;
    let mut headers = String::new();
    for (name, value) in call.headers {
        if value.chars().any(char::is_control) {
            return Err(Trouble::Unreachable); // a line break would start another header
        }
        let _ = write!(headers, "{name}: {value}\r\n");
    }
    system::send(call, secure, &host, port, &path, &headers)
}

#[cfg(not(windows))]
mod system {
    use super::{Answer, Call, Trouble};

    pub fn send(_: &Call, _: bool, _: &str, _: u16, _: &str, _: &str) -> Result<Answer, Trouble> {
        Err(Trouble::Unreachable)
    }
}

#[cfg(windows)]
mod system {
    use super::{Answer, Call, Trouble};
    use std::ffi::{c_int, c_void};
    use std::ptr::{null, null_mut};
    use std::sync::OnceLock;

    type Raw = *mut c_void;

    #[link(name = "winhttp")]
    unsafe extern "system" {
        fn WinHttpOpen(agent: *const u16, access: u32, proxy: *const u16, bypass: *const u16, flags: u32) -> Raw;
        fn WinHttpConnect(session: Raw, server: *const u16, port: u16, reserved: u32) -> Raw;
        fn WinHttpOpenRequest(
            connection: Raw,
            verb: *const u16,
            path: *const u16,
            version: *const u16,
            referrer: *const u16,
            accept: *const *const u16,
            flags: u32,
        ) -> Raw;
        fn WinHttpSetOption(handle: Raw, option: u32, value: *const c_void, size: u32) -> c_int;
        fn WinHttpSetTimeouts(handle: Raw, resolve: c_int, connect: c_int, send: c_int, receive: c_int) -> c_int;
        fn WinHttpSendRequest(
            request: Raw,
            headers: *const u16,
            headers_length: u32,
            body: *const c_void,
            body_length: u32,
            total_length: u32,
            context: usize,
        ) -> c_int;
        fn WinHttpReceiveResponse(request: Raw, reserved: *mut c_void) -> c_int;
        fn WinHttpQueryHeaders(
            request: Raw,
            level: u32,
            name: *const u16,
            buffer: *mut c_void,
            length: *mut u32,
            index: *mut u32,
        ) -> c_int;
        fn WinHttpReadData(request: Raw, buffer: *mut c_void, size: u32, read: *mut u32) -> c_int;
        fn WinHttpCloseHandle(handle: Raw) -> c_int;
    }

    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetLastError() -> u32;
    }

    const AUTOMATIC_PROXY: u32 = 4;
    const FLAG_SECURE: u32 = 0x0080_0000;
    const FLAGS_KEEP_ADDRESS: u32 = 0x40 | 0x80; // the address is escaped already
    const OPTION_DISABLE_FEATURE: u32 = 63;
    const OPTION_SECURE_PROTOCOLS: u32 = 84;
    const OPTION_DECOMPRESSION: u32 = 118;
    /// No cookies, no redirects (a key must not reach another host) and no Windows sign-in to a server that asks for one.
    const NO_COOKIES_REDIRECTS_SIGN_IN: u32 = 1 | 2 | 4;
    const TLS_1_2_AND_1_3: u32 = 0x800 | 0x2000;
    const TLS_1_2: u32 = 0x800;
    const GZIP_AND_DEFLATE: u32 = 1 | 2;
    const STATUS_CODE_AS_NUMBER: u32 = 19 | 0x2000_0000;
    const ERROR_TIMEOUT: u32 = 12_002;
    const ERROR_CONNECTION: u32 = 12_030;

    struct Handle(Raw);

    // SAFETY: WinHTTP handles may be used from any thread.
    unsafe impl Send for Handle {}
    unsafe impl Sync for Handle {}

    impl Handle {
        fn new(raw: Raw) -> Result<Self, u32> {
            if raw.is_null() { Err(last_error()) } else { Ok(Self(raw)) }
        }

        fn set(&self, option: u32, value: u32) -> bool {
            // SAFETY: these options take a 32-bit number, which outlives the call.
            unsafe { WinHttpSetOption(self.0, option, (&raw const value).cast(), 4) != 0 }
        }
    }

    impl Drop for Handle {
        fn drop(&mut self) {
            // SAFETY: the handle is valid and closed only here.
            unsafe { WinHttpCloseHandle(self.0) };
        }
    }

    fn last_error() -> u32 {
        // SAFETY: no conditions.
        unsafe { GetLastError() }
    }

    fn check(done: c_int) -> Result<(), u32> {
        if done == 0 { Err(last_error()) } else { Ok(()) }
    }

    fn wide(text: &str) -> Vec<u16> {
        text.encode_utf16().chain([0]).collect()
    }

    /// One session for the process, so that connections are reused.
    fn session() -> Result<&'static Handle, u32> {
        static SESSION: OnceLock<Option<Handle>> = OnceLock::new();
        let open = || {
            // SAFETY: null stands for "not given".
            let session = Handle::new(unsafe { WinHttpOpen(null(), AUTOMATIC_PROXY, null(), null(), 0) }).ok()?;
            if !session.set(OPTION_SECURE_PROTOCOLS, TLS_1_2_AND_1_3) && !session.set(OPTION_SECURE_PROTOCOLS, TLS_1_2) {
                return None;
            }
            session.set(OPTION_DECOMPRESSION, GZIP_AND_DEFLATE); // without it answers simply arrive uncompressed
            Some(session)
        };
        SESSION.get_or_init(open).as_ref().ok_or(0)
    }

    enum Stop {
        Code(u32),
        TooLarge,
    }

    impl From<u32> for Stop {
        fn from(code: u32) -> Self {
            Self::Code(code)
        }
    }

    pub fn send(call: &Call, secure: bool, host: &str, port: u16, path: &str, headers: &str) -> Result<Answer, Trouble> {
        let mut again = call.repeatable;
        loop {
            match attempt(call, secure, host, port, path, headers) {
                Ok(answer) => return Ok(answer),
                Err(Stop::Code(ERROR_CONNECTION)) if again => again = false,
                Err(Stop::Code(ERROR_TIMEOUT)) => return Err(Trouble::Timeout),
                Err(Stop::Code(_)) => return Err(Trouble::Unreachable),
                Err(Stop::TooLarge) => return Err(Trouble::TooLarge),
            }
        }
    }

    fn attempt(call: &Call, secure: bool, host: &str, port: u16, path: &str, headers: &str) -> Result<Answer, Stop> {
        let (host, verb, path, headers) = (wide(host), wide(call.method), wide(path), wide(headers));
        let body = call.body.unwrap_or_default().as_bytes();
        let flags = FLAGS_KEEP_ADDRESS | if secure { FLAG_SECURE } else { 0 };
        let wait = (call.timeout * 1000.0) as c_int;
        // SAFETY: every text is NUL-terminated and, like the body, outlives the calls. The connection handle is dropped after
        // the request handle, and the session is never closed.
        unsafe {
            let connection = Handle::new(WinHttpConnect(session()?.0, host.as_ptr(), port, 0))?;
            let raw = WinHttpOpenRequest(connection.0, verb.as_ptr(), path.as_ptr(), null(), null(), null(), flags);
            let request = Handle::new(raw)?;
            if !request.set(OPTION_DISABLE_FEATURE, NO_COOKIES_REDIRECTS_SIGN_IN) {
                return Err(Stop::Code(last_error()));
            }
            check(WinHttpSetTimeouts(request.0, wait, wait, wait, wait))?;
            let (text, length) = (headers.as_ptr(), headers.len() as u32 - 1);
            let size = body.len() as u32;
            check(WinHttpSendRequest(request.0, text, length, body.as_ptr().cast(), size, size, 0))?;
            check(WinHttpReceiveResponse(request.0, null_mut()))?;
            let (mut status, mut length) = (0u32, 4u32);
            let number = (&raw mut status).cast();
            check(WinHttpQueryHeaders(request.0, STATUS_CODE_AS_NUMBER, null(), number, &raw mut length, null_mut()))?;
            let mut answer = Vec::new();
            let mut part = vec![0u8; 65_536];
            loop {
                let mut read = 0u32;
                check(WinHttpReadData(request.0, part.as_mut_ptr().cast(), part.len() as u32, &raw mut read))?;
                if read == 0 {
                    return Ok(Answer { status: status as u16, body: answer });
                }
                answer.extend_from_slice(&part[..read as usize]);
                if answer.len() > call.limit {
                    return Err(Stop::TooLarge);
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn addresses() {
        assert_eq!(quote("NSE_EQ|INE009A01021", ""), "NSE_EQ%7CINE009A01021");
        assert_eq!(quote("^NSEI M&M ₹", "^._"), "^NSEI%20M%26M%20%E2%82%B9");
        assert_eq!(query(&[("symbols", "NSE:M&M-EQ,A"), ("a b", "1+1")], ""), "symbols=NSE%3AM%26M-EQ%2CA&a+b=1%2B1");
        assert_eq!(query(&[("k", "A|1,B")], "|,"), "k=A|1,B");
    }

    /// Needs the internet: cargo test -- --ignored certificates
    #[test]
    #[ignore]
    #[cfg(windows)]
    fn certificates() {
        let get = |url: &str| {
            let call = Call { method: "GET", url, headers: &[], body: None, timeout: 15.0, limit: 1_000_000, repeatable: true };
            send(&call).map(|a| a.status)
        };
        assert_eq!(get("https://example.com/"), Ok(200));
        for host in ["expired", "wrong.host", "self-signed", "untrusted-root"] {
            assert_eq!(get(&format!("https://{host}.badssl.com/")), Err(Trouble::Unreachable), "{host}");
        }
    }

    #[test]
    fn a_stand_in_must_be_this_computer() {
        let url = "https://api.dhan.co/v2/profile?a=1";
        assert_eq!(target(url, None), Some((true, "api.dhan.co".into(), 443, "/v2/profile?a=1".into())));
        let local = target(url, Some("http://127.0.0.1:8123"));
        assert_eq!(local, Some((false, "127.0.0.1".into(), 8123, "/api.dhan.co/v2/profile?a=1".into())));
        for other in ["http://example.com:80", "https://127.0.0.1:1", "http://127.0.0.1:1@example.com", "http://127.0.0.1"] {
            assert_eq!(target(url, Some(other)), None, "{other}");
        }
        assert_eq!(target("http://api.dhan.co/", None), None); // never without TLS
    }
}
