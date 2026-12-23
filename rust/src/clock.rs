//! Indian Standard Time and NSE sessions. Days are counted from 1970-01-01 and times of day are minutes after midnight.
use serde_json::{Value, json};
use std::collections::{HashMap, HashSet};

use crate::{Error, Result};

const IST: f64 = 19_800.0;
const DAY: f64 = 86_400.0;

/// Day number and seconds after midnight, IST.
pub fn ist(ts: f64) -> (i64, f64) {
    let local = ts + IST;
    let day = (local / DAY).floor();
    (day as i64, local - day * DAY)
}

pub fn day_of(ts: i64) -> i64 {
    (ts + IST as i64).div_euclid(DAY as i64)
}

/// Unix time of a minute of the day, IST.
pub fn at(day: i64, minute: i64) -> i64 {
    day * DAY as i64 - IST as i64 + minute * 60
}

/// 0 is Monday.
pub fn weekday(day: i64) -> i64 {
    (day + 3).rem_euclid(7)
}

pub fn year_month_day(day: i64) -> (i64, i64, i64) {
    let z = day + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    (yoe + era * 400 + i64::from(month <= 2), month, doy - (153 * mp + 2) / 5 + 1)
}

pub fn month_length(year: i64, month: i64) -> i64 {
    match month {
        2 if year % 4 == 0 && (year % 100 != 0 || year % 400 == 0) => 29,
        2 => 28,
        4 | 6 | 9 | 11 => 30,
        _ => 31,
    }
}

pub fn iso(day: i64) -> String {
    let (y, m, d) = year_month_day(day);
    format!("{y:04}-{m:02}-{d:02}")
}

pub fn parse_day(text: &str) -> Result<i64> {
    let bad = || Error(format!("Not a date: {text}"));
    let parts: Vec<i64> = text.split('-').map(|p| p.parse().map_err(|_| bad())).collect::<Result<_>>()?;
    let [y, m, d] = parts[..] else { return Err(bad()) };
    let year = if m <= 2 { y - 1 } else { y };
    let era = year.div_euclid(400);
    let yoe = year.rem_euclid(400);
    let doy = (153 * (if m > 2 { m - 3 } else { m + 9 }) + 2) / 5 + d - 1;
    let day = era * 146_097 + yoe * 365 + yoe / 4 - yoe / 100 + doy - 719_468;
    if iso(day) == text { Ok(day) } else { Err(bad()) }
}

fn minutes(v: &Value) -> Result<i64> {
    v.as_str()
        .and_then(|t| t.split_once(':'))
        .and_then(|(h, m)| Some(h.parse::<i64>().ok()? * 60 + m.parse::<i64>().ok()?))
        .ok_or_else(|| Error(format!("Not a time of day: {v}")))
}

#[derive(Clone, Copy)]
pub struct Hours {
    pre: i64,
    pub start: i64,
    pub end: i64,
}

impl Hours {
    fn parse(v: &Value) -> Result<Self> {
        Ok(Self { pre: minutes(&v[0])?, start: minutes(&v[1])?, end: minutes(&v[2])? })
    }
}

pub struct Session {
    pub day: i64,
    /// The exchange opens the cash market on this day.
    pub trades: bool,
    /// The continuous market is open at this moment.
    pub open: bool,
    /// Opening and closing minute; only meaningful when `trades`.
    pub start: i64,
    pub end: i64,
}

#[derive(Clone)]
pub struct Calendar {
    years: HashSet<i64>,
    pub holidays: HashSet<i64>,
    special: HashMap<i64, Hours>,
    regular: Hours,
    /// Between these days the continuous market of closing-auction shares ended early. Since 7 December 2026 it ends at 15:30 for
    /// all of them, and the auction follows until 15:40.
    cas: std::ops::RangeInclusive<i64>,
    cas_close: i64,
    /// Last minute for opening an intraday position, and the minute from which it is closed.
    pub mis_cutoff: i64,
    pub mis_flat: i64,
}

impl Calendar {
    pub fn parse(cfg: &Value) -> Result<Self> {
        let list = |key: &str| cfg[key].as_array().ok_or_else(|| Error(format!("Calendar has no {key}")));
        let text = |v: &Value| v.as_str().map(str::to_owned).ok_or_else(|| Error(format!("Not a date: {v}")));
        Ok(Self {
            years: list("years")?.iter().filter_map(Value::as_i64).collect(),
            holidays: list("holidays")?.iter().map(|d| parse_day(&text(d)?)).collect::<Result<_>>()?,
            special: cfg["special"]
                .as_object()
                .into_iter()
                .flatten()
                .map(|(d, h)| Ok((parse_day(d)?, Hours::parse(h)?)))
                .collect::<Result<_>>()?,
            regular: Hours::parse(&cfg["regular"])?,
            cas: parse_day(&text(&cfg["cas_from"])?)?..=parse_day(&text(&cfg["cas_to"])?)?,
            cas_close: minutes(&cfg["cas_close"])?,
            mis_cutoff: minutes(&cfg["mis_cutoff"])?,
            mis_flat: minutes(&cfg["mis_flat"])?,
        })
    }

    pub fn knows(&self, day: i64) -> bool {
        self.years.contains(&year_month_day(day).0)
    }

    /// The exchange opens the cash market on this day.
    pub fn trades(&self, day: i64) -> bool {
        self.knows(day) && (self.special.contains_key(&day) || (weekday(day) < 5 && !self.holidays.contains(&day)))
    }

    /// Published hours, before the closing auction shortens them.
    pub fn hours(&self, day: i64) -> Hours {
        *self.special.get(&day).unwrap_or(&self.regular)
    }

    pub fn session(&self, ts: f64) -> Session {
        let (day, secs) = ist(ts);
        let (trades, mut hours) = (self.trades(day), self.hours(day));
        if self.cas.contains(&day) {
            hours.end = hours.end.min(self.cas_close); // the earlier continuous-market close
        }
        let minute = (secs / 60.0) as i64;
        let open = trades && hours.start <= minute && minute < hours.end;
        Session { day, trades, open, start: hours.start, end: hours.end }
    }

    /// The state of the market in a word.
    pub fn status(&self, ts: f64) -> &'static str {
        let (session, minute) = (self.session(ts), (ist(ts).1 / 60.0) as i64);
        match session.day {
            day if !self.knows(day) => "Calendar unavailable",
            _ if session.open => "Open",
            day if session.trades && (self.hours(day).pre..session.start).contains(&minute) => "Pre-open",
            day if !session.trades && self.holidays.contains(&day) => "Holiday",
            _ => "Closed",
        }
    }

    /// The session at this moment as `market.session` describes it.
    pub fn describe(&self, ts: f64) -> Value {
        let (s, minute) = (self.session(ts), (ist(ts).1 / 60.0) as i64);
        let clock = |minute: i64| s.trades.then(|| format!("{:02}:{:02}", minute / 60, minute % 60));
        json!({"status": self.status(ts), "date": iso(s.day), "open": clock(s.start), "close": clock(s.end),
               "mis_entry": s.open && minute < self.mis_cutoff, "square_off": s.open && minute >= self.mis_flat})
    }

    /// The next opening or closing within 16 days; null without one.
    pub fn next_event(&self, ts: f64) -> Value {
        let days = (0..16).map(|ahead| self.session(at(ist(ts).0 + ahead, 0) as f64)).filter(|s| s.trades);
        let mut events = days.flat_map(|s| [("Opens", at(s.day, s.start)), ("Closes", at(s.day, s.end))]);
        events.find(|(_, at)| *at as f64 > ts).map_or(Value::Null, |(label, at)| json!({"label": label, "at": at as f64}))
    }

    /// The newest session whose daily bar is final.
    pub fn last_close_date(&self, now: f64) -> Option<i64> {
        let (today, secs) = ist(now);
        let first = if secs < (15 * 60 + 45) as f64 * 60.0 { today - 1 } else { today };
        (0..15).map(|back| first - back).find(|day| self.session(at(*day, 0) as f64).trades)
    }

    /// The session the scanner's market controls must belong to.
    pub fn reference_day(&self, now: f64) -> Option<i64> {
        let s = self.session(now);
        if s.open { Some(s.day) } else { self.last_close_date(now) }
    }
}

#[cfg(test)]
pub fn sample() -> Calendar {
    Calendar::parse(&serde_json::json!({
        "years": [2026], "holidays": ["2026-12-25"], "regular": ["09:00", "09:15", "15:30"],
        "special": {"2026-11-08": ["14:05", "14:20", "15:30"]}, "cas_close": "15:15", "cas_from": "2026-08-03",
        "cas_to": "2026-12-06",
        "mis_cutoff": "14:45", "mis_flat": "15:00"
    }))
    .unwrap()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn open(day: &str, hour: i64, minute: i64) -> bool {
        sample().session(at(parse_day(day).unwrap(), hour * 60 + minute) as f64).open
    }

    #[test]
    fn dates_round_trip() {
        for day in ["1970-01-01", "2024-02-29", "2026-12-31", "2027-01-01"] {
            assert_eq!(iso(parse_day(day).unwrap()), day);
        }
        assert!(parse_day("2026-02-30").is_err() && parse_day("today").is_err());
        assert_eq!(weekday(parse_day("2026-12-21").unwrap()), 0);
        assert_eq!((month_length(2024, 2), month_length(2100, 2), month_length(2026, 12)), (29, 28, 31));
    }

    #[test]
    fn sessions() {
        assert!(open("2026-12-01", 9, 15) && !open("2026-12-01", 9, 14));
        assert!(open("2026-12-01", 15, 14) && !open("2026-12-01", 15, 15)); // closing auction from August
        assert!(open("2026-12-07", 15, 29) && !open("2026-12-07", 15, 30)); // the auction moved behind the close
        assert!(open("2026-07-31", 15, 29) && !open("2026-07-31", 15, 30));
        assert!(!open("2026-12-25", 11, 0) && !open("2026-12-05", 11, 0)); // holiday, Saturday
        assert!(open("2026-11-08", 14, 20) && !open("2026-11-08", 11, 0)); // Sunday special session
        assert!(!open("2025-12-01", 11, 0)); // no calendar for that year
    }

    #[test]
    fn words() {
        let word = |day: &str, h: i64, m: i64| sample().status(at(parse_day(day).unwrap(), h * 60 + m) as f64);
        assert_eq!(
            (word("2026-12-01", 8, 59), word("2026-12-01", 9, 0), word("2026-12-01", 9, 15)),
            ("Closed", "Pre-open", "Open")
        );
        assert_eq!((word("2026-12-01", 15, 15), word("2026-12-25", 10, 0)), ("Closed", "Holiday"));
        assert_eq!((word("2025-12-01", 10, 0), word("2026-12-05", 10, 0)), ("Calendar unavailable", "Closed"));
    }

    #[test]
    fn last_close() {
        let cal = sample();
        let last = |day: &str, h: i64, m: i64| cal.last_close_date(at(parse_day(day).unwrap(), h * 60 + m) as f64).map(iso);
        assert_eq!(last("2026-12-01", 15, 45).as_deref(), Some("2026-12-01"));
        assert_eq!(last("2026-12-01", 15, 44).as_deref(), Some("2026-11-30"));
        assert_eq!(last("2026-12-27", 12, 0).as_deref(), Some("2026-12-24")); // weekend after a Friday holiday
        assert_eq!(last("2025-06-02", 12, 0), None);
    }
}
