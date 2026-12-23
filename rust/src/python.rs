//! What Python would compute and write: whole and decimal numbers, `sum`, truth, `json.dumps` and ISO times. The ledger
//! uses it, so that Rust and Python leave the same text in the database.
use serde_json::{Number, Value};
use std::ops::{Add, Mul, Sub};

use crate::clock::{iso, parse_day, year_month_day};
use crate::{Error, Result};

/// A Python number: `100` and `100.0` are equal but are written differently.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Num {
    Int(i64),
    Float(f64),
}

impl Num {
    pub fn of(v: &Value) -> Result<Self> {
        match v {
            Value::Number(n) if n.is_f64() => n.as_f64().map(Self::Float),
            Value::Number(n) => n.as_i64().map(Self::Int),
            _ => None,
        }
        .ok_or_else(|| Error(format!("Not a number: {v}")))
    }

    pub fn f(self) -> f64 {
        match self {
            Self::Int(n) => n as f64,
            Self::Float(x) => x,
        }
    }

    pub fn json(self) -> Value {
        match self {
            Self::Int(n) => n.into(),
            Self::Float(x) => x.into(),
        }
    }

    fn with(self, other: Self, whole: fn(i64, i64) -> Option<i64>, decimal: fn(f64, f64) -> f64) -> Self {
        match (self, other) {
            (Self::Int(a), Self::Int(b)) => Self::Int(whole(a, b).expect("a whole number is too large")),
            _ => Self::Float(decimal(self.f(), other.f())),
        }
    }

    /// Python 3.12's `sum`: whole numbers stay whole; from the first decimal on, rounding errors are carried along.
    pub fn sum(values: impl IntoIterator<Item = Self>) -> Self {
        let mut values = values.into_iter();
        let mut whole = Self::Int(0);
        for value in values.by_ref() {
            whole = whole + value;
            if matches!(value, Self::Float(_)) {
                break;
            }
        }
        let Self::Float(mut total) = whole else { return whole };
        let mut lost = 0.0;
        for value in values {
            let x = value.f();
            let next = total + x;
            if matches!(value, Self::Float(_)) {
                lost += if total.abs() >= x.abs() { (total - next) + x } else { (x - next) + total };
            }
            total = next;
        }
        Self::Float(if lost != 0.0 && lost.is_finite() { total + lost } else { total })
    }
}

impl Add for Num {
    type Output = Self;
    fn add(self, other: Self) -> Self {
        self.with(other, i64::checked_add, |a, b| a + b)
    }
}

impl Sub for Num {
    type Output = Self;
    fn sub(self, other: Self) -> Self {
        self.with(other, i64::checked_sub, |a, b| a - b)
    }
}

impl Mul for Num {
    type Output = Self;
    fn mul(self, other: Self) -> Self {
        self.with(other, i64::checked_mul, |a, b| a * b)
    }
}

/// `bool(v)`; a missing key counts as `None`.
pub fn truthy(v: Option<&Value>) -> bool {
    match v {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64() != Some(0.0),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
    }
}

/// `repr(x)` of a float: the shortest digits that read back as `x`, with an exponent below 1e-4 and from 1e16.
fn write_float(out: &mut String, x: f64) {
    let shortest = format!("{x:e}");
    // Two equally short numbers can be equally near to x. Python takes the even one, which is what rounding to that length does.
    let length = shortest.bytes().take_while(|b| *b != b'e').filter(u8::is_ascii_digit).count();
    let rounded = format!("{x:.*e}", length - 1);
    let text = if rounded.parse() == Ok(x) { rounded } else { shortest };
    let (mantissa, exponent) = text.split_once('e').expect("an exponent");
    let exponent: i32 = exponent.parse().expect("a whole exponent");
    if !(-4..16).contains(&exponent) {
        let sign = if exponent < 0 { '-' } else { '+' };
        out.push_str(&format!("{mantissa}e{sign}{:02}", exponent.abs()));
        return;
    }
    let digits: String = mantissa.chars().filter(char::is_ascii_digit).collect();
    if mantissa.starts_with('-') {
        out.push('-');
    }
    if exponent < 0 {
        out.push_str(&format!("0.{}{digits}", "0".repeat(exponent.unsigned_abs() as usize - 1)));
        return;
    }
    let whole = exponent as usize + 1;
    let padded = format!("{digits:0<width$}", width = whole + 1);
    out.push_str(&format!("{}.{}", &padded[..whole], &padded[whole..]));
}

fn write_text(out: &mut String, text: &str) {
    out.push('"');
    for c in text.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            ' '..='~' => out.push(c),
            _ => c.encode_utf16(&mut [0; 2]).iter().for_each(|unit| out.push_str(&format!("\\u{unit:04x}"))),
        }
    }
    out.push('"');
}

fn write_number(out: &mut String, n: &Number) {
    match n.as_f64() {
        Some(x) if n.is_f64() => write_float(out, x),
        _ => out.push_str(&n.to_string()),
    }
}

fn write(out: &mut String, v: &Value) {
    match v {
        Value::Null => out.push_str("null"),
        Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Value::Number(n) => write_number(out, n),
        Value::String(s) => write_text(out, s),
        Value::Array(items) => {
            out.push('[');
            for (i, item) in items.iter().enumerate() {
                out.push_str(if i > 0 { ", " } else { "" });
                write(out, item);
            }
            out.push(']');
        }
        Value::Object(map) => {
            out.push('{');
            for (i, (key, item)) in map.iter().enumerate() {
                out.push_str(if i > 0 { ", " } else { "" });
                write_text(out, key);
                out.push_str(": ");
                write(out, item);
            }
            out.push('}');
        }
    }
}

/// `json.dumps(v)`.
pub fn dumps(v: &Value) -> String {
    let mut out = String::new();
    write(&mut out, v);
    out
}

const SECOND: i64 = 1_000_000;
const DAY: i64 = 86_400 * SECOND;

/// A `datetime` with a time zone.
#[derive(Clone, Copy, PartialEq)]
pub struct Moment {
    /// Microseconds since 1970 on the local clock, and how far that clock is ahead of UTC.
    local: i64,
    ahead: i64,
}

impl Moment {
    /// `datetime.fromtimestamp(ts, IST)`.
    pub fn ist(ts: f64) -> Self {
        let ahead = 19_800 * SECOND;
        Self { local: (ts * SECOND as f64).round_ties_even() as i64 + ahead, ahead }
    }

    /// Reads what `datetime.isoformat()` writes. A time without a zone is an error.
    pub fn parse(text: &str) -> Result<Self> {
        let read = || -> Option<Self> {
            let (date, time) = text.split_once('T')?;
            let split = time.find(['+', '-'])?;
            let ((clock, zone), sign) = (time.split_at(split), if time[split..].starts_with('-') { -1 } else { 1 });
            let (clock, fraction) = clock.split_once('.').unwrap_or((clock, "0"));
            let parts = |t: &str| t.split(':').map(|p| p.parse::<i64>().ok()).collect::<Option<Vec<i64>>>();
            let (clock, zone) = (parts(clock)?, parts(&zone[1..])?);
            let (&[h, m, s], &[zone_h, zone_m]) = (&clock[..], &zone[..]) else { return None };
            let micros = fraction.parse::<i64>().ok()? * 10i64.pow(6u32.checked_sub(fraction.len() as u32)?);
            let ahead = sign * (zone_h * 60 + zone_m) * 60 * SECOND;
            let whole = (h * 3600 + m * 60 + s) * SECOND + micros;
            Some(Self { local: parse_day(date).ok()? * DAY + whole, ahead })
        };
        read().ok_or_else(|| Error(format!("Not a time with a zone: {text}")))
    }

    /// `timestamp()`.
    pub fn unix(self) -> f64 {
        (self.local - self.ahead) as f64 / SECOND as f64
    }

    /// Seconds since `earlier`.
    pub fn since(self, earlier: Self) -> f64 {
        ((self.local - self.ahead) - (earlier.local - earlier.ahead)) as f64 / SECOND as f64
    }

    /// The local date.
    pub fn day(self) -> i64 {
        self.local.div_euclid(DAY)
    }

    pub fn plus_days(self, days: i64) -> Self {
        Self { local: self.local + days * DAY, ..self }
    }

    pub fn plus_minutes(self, minutes: i64) -> Self {
        Self { local: self.local + minutes * 60 * SECOND, ..self }
    }

    /// The same local date at a minute after midnight.
    pub fn at_minute(self, minute: i64) -> Self {
        Self { local: self.day() * DAY + minute * 60 * SECOND, ..self }
    }

    /// `isoformat()`.
    pub fn iso(self) -> String {
        let time = self.local.rem_euclid(DAY);
        let (seconds, micros, zone) = (time / SECOND, time % SECOND, self.ahead / SECOND / 60);
        let fraction = if micros > 0 { format!(".{micros:06}") } else { String::new() };
        let sign = if zone < 0 { '-' } else { '+' };
        format!(
            "{}T{:02}:{:02}:{:02}{fraction}{sign}{:02}:{:02}",
            iso(self.day()),
            seconds / 3600,
            seconds / 60 % 60,
            seconds % 60,
            zone.abs() / 60,
            zone.abs() % 60
        )
    }

    /// `strftime("%G-W%V")`: the ISO year and week, which belong to the week's Thursday.
    pub fn week(self) -> String {
        let thursday = self.day() - (self.day() + 3).rem_euclid(7) + 3;
        let year = year_month_day(thursday).0;
        let first = parse_day(&format!("{year:04}-01-01")).unwrap_or(thursday);
        format!("{year:04}-W{:02}", (thursday - first) / 7 + 1)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn numbers_keep_their_kind() {
        let sum = |v: Value| Num::sum(v.as_array().unwrap().iter().map(|x| Num::of(x).unwrap()));
        assert_eq!((sum(json!([])), sum(json!([1, 2])), sum(json!([1, 0.5]))), (Num::Int(0), Num::Int(3), Num::Float(1.5)));
        assert_eq!(sum(json!([0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1])), Num::Float(1.0));
        assert_eq!((Num::Int(2) - Num::Int(5)) * Num::Float(1.0), Num::Float(-3.0));
        assert!(Num::of(&json!("1")).is_err() && Num::of(&json!(true)).is_err());
    }

    #[test]
    fn text_as_python_writes_it() {
        let v =
            json!({"a": [1, 1.0, -0.0, 1e-5, 0.0001, 1e16, 123456789012345.6, 1.5e300, null, true], "é\u{7f}😀\"\\\n\u{1}": {}});
        let python = r#"{"a": [1, 1.0, -0.0, 1e-05, 0.0001, 1e+16, 123456789012345.6, 1.5e+300, null, true], "\u00e9\u007f\ud83d\ude00\"\\\n\u0001": {}}"#;
        assert_eq!(dumps(&v), python);
        // The first is exactly ...21.25: it lies between the two shortest ways to write it.
        let floats = json!([1125899906842621.2, 9007199254740993.0, 0.1, 100.0, 1234.5, 9999999999999998.0, 5e-324, 0.00012]);
        assert_eq!(
            dumps(&floats),
            "[1125899906842621.2, 9007199254740992.0, 0.1, 100.0, 1234.5, 9999999999999998.0, 5e-324, 0.00012]"
        );
    }

    #[test]
    fn times() {
        for text in ["2026-12-01T10:30:00+05:30", "2026-12-01T10:30:00.000120+05:30", "2026-12-31T23:59:59.999999-04:00"] {
            assert_eq!(Moment::parse(text).unwrap().iso(), text);
        }
        for text in ["2026-12-01T10:30:00", "2026-12-01", "soon", "2026-13-01T10:30:00+05:30"] {
            assert!(Moment::parse(text).is_err(), "{text}");
        }
        let now = Moment::parse("2026-12-01T10:30:00+05:30").unwrap();
        assert_eq!((now.unix(), now.since(Moment::parse("2026-12-01T04:00:00+00:00").unwrap())), (1_796_101_200.0, 3600.0));
        assert_eq!(now.plus_days(31).at_minute(900).iso(), "2027-01-01T15:00:00+05:30");
        let week = |day: &str| Moment::parse(&format!("{day}T00:00:00+05:30")).unwrap().week();
        assert_eq!(
            [week("2026-12-31"), week("2027-01-03"), week("2027-01-04"), week("2024-12-30")],
            ["2026-W53", "2026-W53", "2027-W01", "2025-W01"]
        );
    }

    #[test]
    fn truth() {
        for v in [json!(null), json!(0), json!(0.0), json!(""), json!([]), json!({}), json!(false)] {
            assert!(!truthy(Some(&v)), "{v}");
        }
        assert!(!truthy(None) && truthy(Some(&json!("0"))) && truthy(Some(&json!([0]))) && truthy(Some(&json!(-1))));
    }
}
