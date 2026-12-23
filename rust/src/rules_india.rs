//! `india_rules.py` and `research_rules.py`: long-only daily and intraday rules, decided at a bar's close.
use serde_json::Value;
use std::collections::{HashMap, HashSet};

use crate::clock::{Calendar, day_of, iso, month_length, parse_day, weekday, year_month_day};
use crate::indicators::{Bars, below, hold, sma, sma_from_first};
use crate::series::{mean, quantile, std, sum, var};
use crate::stats::{py_round, py_sum};
use crate::{Error, Result};

pub type Position = (&'static str, &'static str, Vec<bool>);

/// What the daily rules know besides the stock's own bars.
#[derive(Default)]
pub struct Context {
    /// Close by day.
    pub nifty: HashMap<i64, f64>,
    pub sector: HashMap<i64, f64>,
    pub delivery: HashMap<i64, f64>,
    pub results: Vec<Quarter>,
}

pub struct Quarter {
    published: Option<f64>,
    period_end: String,
    revenue: Option<f64>,
    profit: Option<f64>,
}

impl Context {
    pub fn parse(v: &Value) -> Result<Self> {
        let closes = |key: &str| -> Result<HashMap<i64, f64>> {
            let bad = || Error(format!("The {key} context is damaged"));
            let rows = v[key].as_array().into_iter().flatten();
            rows.map(|b| Ok((day_of(b["t"].as_f64().ok_or_else(bad)? as i64), b["c"].as_f64().ok_or_else(bad)?))).collect()
        };
        let days = v["delivery"].as_object().into_iter().flatten();
        let quarters = v["results"].as_array().into_iter().flatten();
        Ok(Self {
            nifty: closes("nifty")?,
            sector: closes("sector")?,
            delivery: days
                .filter_map(|(d, x)| Some((d, x.as_f64()?)))
                .map(|(d, x)| Ok((parse_day(d)?, x)))
                .collect::<Result<_>>()?,
            results: quarters
                .map(|r| Quarter {
                    published: r["published"].as_f64(),
                    period_end: r["period_end"].as_str().unwrap_or_default().into(),
                    revenue: r["revenue"].as_f64(),
                    profit: r["profit"].as_f64(),
                })
                .collect(),
        })
    }
}

/// Another series' close on each bar's day. A missing day carries the last known close forward.
pub fn align(days: &[i64], other: &HashMap<i64, f64>) -> Vec<f64> {
    let mut last = f64::NAN;
    days.iter()
        .map(|d| {
            last = other.get(d).copied().unwrap_or(last);
            last
        })
        .collect()
}

/// Daily log returns of a stock and of the index; NaN where either has none.
pub struct Returns {
    own: Vec<f64>,
    market: Vec<f64>,
}

impl Returns {
    pub fn new(close: &[f64], index: &[f64]) -> Self {
        let known = |x: f64| !x.is_nan() && x != 0.0;
        let mut out = Self { own: vec![f64::NAN; close.len()], market: vec![f64::NAN; close.len()] };
        for i in 1..close.len() {
            if close[i - 1] > 0.0 && known(index[i]) && known(index[i - 1]) {
                out.own[i] = (close[i] / close[i - 1]).ln();
                out.market[i] = (index[i] / index[i - 1]).ln();
            }
        }
        out
    }

    /// t-statistic of the returns NIFTY does not explain, from 252 to 21 sessions ago. The line through the market's
    /// returns is fitted on up to 756 sessions. NaN without enough history.
    pub fn residual_momentum(&self, i: usize) -> f64 {
        if i < 505 {
            return f64::NAN;
        }
        let window = (i + 1).saturating_sub(756).max(1)..=i;
        let pairs = self.own[window.clone()].iter().zip(&self.market[window]);
        let (y, x): (Vec<f64>, Vec<f64>) = pairs.filter(|(a, b)| !a.is_nan() && !b.is_nan()).unzip();
        if (x.len() as f64) < 504.0 * 0.8 {
            return f64::NAN;
        }
        let spread = var(&x, 0);
        if spread <= 0.0 {
            return f64::NAN;
        }
        let (mx, my) = (mean(&x), mean(&y));
        let products: Vec<f64> = x.iter().zip(&y).map(|(a, b)| (a - mx) * (b - my)).collect();
        let beta = mean(&products) / spread;
        let alpha = my - beta * mx;
        let scored = i - 251..i - 20;
        let pairs = self.own[scored.clone()].iter().zip(&self.market[scored]);
        let rest: Vec<f64> = pairs.map(|(r, m)| r - (alpha + beta * m)).filter(|r| !r.is_nan()).collect();
        let sd = if rest.len() > 20 { std(&rest, 1) } else { 0.0 };
        if sd > 0.0 { sum(&rest) / (sd * (rest.len() as f64).sqrt()) } else { f64::NAN }
    }
}

pub fn log_returns(close: &[f64]) -> Vec<f64> {
    (0..close.len()).map(|i| if i > 0 && close[i - 1] > 0.0 { (close[i] / close[i - 1]).ln() } else { 0.0 }).collect()
}

/// Mean of the 6- and 12-month returns per unit of yearly volatility.
pub fn momentum_score(close: &[f64], logs: &[f64], i: usize) -> f64 {
    if i < 252 {
        return f64::NAN;
    }
    let sd = std(&logs[i - 251..=i], 1) * 252f64.sqrt();
    if sd > 0.0 { ((close[i] / close[i - 126] - 1.0) / sd + (close[i] / close[i - 252] - 1.0) / sd) / 2.0 } else { f64::NAN }
}

/// Share of the last three years in which 252-day volatility was no higher than now.
fn volatility_percentile(logs: &[f64]) -> Vec<f64> {
    const N: usize = 252;
    let n = logs.len();
    let vol: Vec<f64> = (0..n).map(|i| if i >= N { std(&logs[i + 1 - N..=i], 1) } else { f64::NAN }).collect();
    let share = |i: usize| {
        let past = &vol[N.max(i.saturating_sub(756))..=i];
        if past.len() >= 120 { past.iter().filter(|v| **v <= vol[i]).count() as f64 / past.len() as f64 } else { f64::NAN }
    };
    (0..n).map(|i| if i >= N + 120 { share(i) } else { f64::NAN }).collect()
}

pub fn daily(b: &Bars, ctx: &Context) -> Vec<Position> {
    let (n, c) = (b.len(), &b.c);
    let (s50, s200) = (sma(c, 50), sma(c, 200));
    let index = align(&b.day, &ctx.nifty);
    let index_average = sma_from_first(&index, 200);
    let market_up = |i: usize| index[i] > index_average[i];
    let returns = Returns::new(c, &index);
    let residual: Vec<f64> = (0..n).map(|i| returns.residual_momentum(i)).collect();
    let logs = log_returns(c);
    let score: Vec<f64> = (0..n).map(|i| momentum_score(c, &logs, i)).collect();
    let calm = volatility_percentile(&logs);
    let delivery: Vec<f64> = b.day.iter().map(|d| ctx.delivery.get(d).copied().unwrap_or(f64::NAN)).collect();
    let accumulated = |i: usize| {
        if delivery[i].is_nan() || i < 20 {
            return false;
        }
        let past: Vec<f64> = delivery[i - 20..i].iter().copied().filter(|d| !d.is_nan()).collect();
        past.len() >= 10
            && delivery[i] >= py_sum(past.iter().copied()) / past.len() as f64 + 10.0
            && c[i] > c[i - 1]
            && c[i] > s50[i]
    };
    let sector = if ctx.nifty.is_empty() { vec![f64::NAN; n] } else { align(&b.day, &ctx.sector) };
    let sector_average = sma_from_first(&sector, 50);
    let lead = |i: usize| if i < 63 { f64::NAN } else { sector[i] / sector[i - 63] - index[i] / index[i - 63] };
    let turn = |d: &i64| {
        let (year, month, day) = year_month_day(*d);
        day > month_length(year, month) - 5 || day < 3
    };
    vec![
        (
            "in_resid_mom",
            "Residual momentum vs NIFTY",
            hold(n, 0, |i| residual[i] > 1.0 && market_up(i), |i, _| below(residual[i], 0.0) || !market_up(i)),
        ),
        (
            "in_mom_score",
            "NIFTY200 Momentum-style score",
            hold(n, 0, |i| score[i] > 1.0 && c[i] > s200[i], |i, _| below(score[i], 0.25) || below(c[i], s200[i])),
        ),
        (
            "in_low_vol",
            "Low volatility regime",
            hold(n, 0, |i| calm[i] < 0.3 && c[i] > s200[i], |i, _| below(0.7, calm[i]) || below(c[i], s200[i])),
        ),
        ("in_delivery_accum", "Delivery % accumulation", hold(n, 0, accumulated, |i, held| held >= 10 || below(c[i], s50[i]))),
        (
            "in_sector_rs",
            "Sector relative strength",
            hold(
                n,
                0,
                |i| lead(i) > 0.0 && sector[i] > sector_average[i] && c[i] > s50[i],
                |i, _| lead(i).is_nan() || lead(i) <= 0.0 || below(c[i], s50[i]),
            ),
        ),
        ("in_tom", "Turn of month", b.day.iter().map(turn).collect()),
    ]
}

/// Gap rules on the first bar of a session, flat before the 15:15 square-off.
pub fn intraday(b: &Bars, step: i64) -> Vec<Position> {
    let n = b.len();
    let (mut go, mut fade) = (vec![false; n], vec![false; n]);
    let mut state = (false, false);
    for i in 0..n {
        if i == 0 || b.day[i] != b.day[i - 1] {
            let gap = if i > 0 { b.o[i] / b.c[i - 1] - 1.0 } else { f64::NAN };
            let green = b.c[i] > b.o[i];
            state = (gap >= 0.01 && green, gap <= -0.015 && green);
        }
        if b.minute[i] + 2 * step > 15 * 60 + 15 {
            state = (false, false);
        }
        (go[i], fade[i]) = state;
    }
    vec![("in_gap_go", "Gap and go (first bar)", go), ("in_gap_fade", "Gap-down reversal (first bar)", fade)]
}

/// Return from 252 to 21 sessions ago.
fn past_year(c: &[f64], i: usize) -> f64 {
    if i >= 252 { c[i - 21] / c[i - 252] - 1.0 } else { f64::NAN }
}

/// "Frog in the pan": momentum that built up through many small rises.
fn steady_momentum(c: &[f64]) -> Vec<bool> {
    let discreteness = |i: usize| {
        if i < 252 {
            return f64::NAN;
        }
        let steps: Vec<f64> = (i - 251..=i - 21).map(|j| c[j] / c[j - 1] - 1.0).collect();
        let share = |hit: fn(&&f64) -> bool| steps.iter().filter(hit).count() as f64 / steps.len() as f64;
        let year = past_year(c, i);
        let sign = if year > 0.0 {
            1.0
        } else if year < 0.0 {
            -1.0
        } else {
            0.0
        };
        sign * (share(|r| **r < 0.0) - share(|r| **r > 0.0))
    };
    hold(
        c.len(),
        0,
        |i| past_year(c, i) > 0.10 && discreteness(i) <= -0.08,
        |i, held| below(past_year(c, i), 0.0) || discreteness(i) > 0.0 || held >= 63,
    )
}

fn risk_managed_momentum(c: &[f64]) -> Vec<bool> {
    let n = c.len();
    let s200 = sma(c, 200);
    let steps: Vec<f64> = (0..n).map(|i| if i > 0 && c[i - 1] > 0.0 { c[i] / c[i - 1] - 1.0 } else { 0.0 }).collect();
    let vol: Vec<f64> = (0..n).map(|i| if i >= 21 { std(&steps[i - 20..=i], 1) } else { f64::NAN }).collect();
    let calm = |i: usize, q: f64| {
        let past = &vol[i.saturating_sub(251).max(21.min(i))..=i];
        past.len() >= 120 && vol[i] <= quantile(past, q)
    };
    hold(
        n,
        0,
        |i| past_year(c, i) > 0.0 && c[i] > s200[i] && calm(i, 0.8),
        |i, _| below(past_year(c, i), 0.0) || below(c[i], s200[i]) || !calm(i, 0.9),
    )
}

fn short_term_reversal(c: &[f64]) -> Vec<bool> {
    let n = c.len();
    let s200 = sma(c, 200);
    let week: Vec<f64> = (0..n).map(|i| if i >= 5 { c[i] / c[i - 5] - 1.0 } else { f64::NAN }).collect();
    let z = |i: usize| {
        if i < 252 {
            return 0.0;
        }
        let past = &week[(i - 251).max(5)..i];
        let sd = if past.len() > 50 { std(past, 1) } else { 0.0 };
        if sd > 0.0 { (week[i] - mean(past)) / sd } else { 0.0 }
    };
    hold(n, 0, |i| z(i) < -2.0 && c[i] > s200[i], |i, held| held >= 5 || week[i] > 0.0)
}

/// In the market for the last session before an exchange holiday.
fn pre_holiday(days: &[i64], nifty: &HashMap<i64, f64>, calendar: &Calendar) -> Vec<bool> {
    let mut closed: HashSet<i64> = calendar.holidays.clone();
    if let (true, Some(first), Some(last)) = (nifty.len() > 20, nifty.keys().min(), nifty.keys().max()) {
        closed.extend((*first..*last).filter(|d| weekday(*d) < 5 && !nifty.contains_key(d)));
    }
    let next = |d: i64, skip: &dyn Fn(i64) -> bool| (d + 1..).find(|d| !skip(*d)).unwrap_or(d);
    days.iter()
        .map(|d| {
            let session = next(*d, &|d| weekday(d) >= 5 || closed.contains(&d));
            closed.contains(&next(session, &|d| weekday(d) >= 5))
        })
        .collect()
}

/// Growth over the same quarter a year earlier, from the results that were public at `when`.
fn growth(results: &[Quarter], when: f64) -> Result<Option<(f64, f64)>> {
    let public: Vec<&Quarter> = results.iter().filter(|r| r.published.is_some_and(|p| p <= when)).collect();
    let Some(last) = public.last() else { return Ok(None) };
    let (year, month, day) = year_month_day(parse_day(&last.period_end)?);
    let before = iso(parse_day(&format!("{:04}-{month:02}-{day:02}", year - 1))?);
    let Some(prior) = public.iter().rev().find(|r| r.period_end == before) else { return Ok(None) };
    let rate = |now: Option<f64>, then: Option<f64>| match (now, then) {
        (Some(a), Some(b)) if b > 0.0 => py_round(a / b - 1.0, 6),
        _ => 0.0,
    };
    Ok(Some((rate(last.profit, prior.profit), rate(last.revenue, prior.revenue))))
}

/// Post-earnings drift: strong growth that the market confirmed on the first session after publication.
fn earnings_drift(b: &Bars, results: &[Quarter]) -> Result<Vec<bool>> {
    let mut entries = HashSet::new();
    for published in results.iter().filter_map(|r| r.published) {
        let i = b.t.partition_point(|t| (*t as f64) < published);
        if i == 0 || i >= b.len() {
            continue;
        }
        let (profit, revenue) = growth(results, published)?.unwrap_or_default();
        if profit >= 0.15 && revenue > 0.0 && b.c[i] / b.c[i - 1] - 1.0 >= 0.01 {
            entries.insert(i);
        }
    }
    Ok(hold(b.len(), 0, |i| entries.contains(&i), |_, held| held >= 40))
}

pub fn research_daily(b: &Bars, ctx: &Context, calendar: &Calendar) -> Result<Vec<Position>> {
    Ok(vec![
        ("rs_fip_mom", "Frog-in-the-pan momentum", steady_momentum(&b.c)),
        ("rs_rm_mom", "Risk-managed momentum", risk_managed_momentum(&b.c)),
        ("rs_st_reversal", "Short-term reversal (up-trend)", short_term_reversal(&b.c)),
        ("rs_pre_holiday", "Pre-holiday session", pre_holiday(&b.day, &ctx.nifty, calendar)),
        ("rs_pead", "Post-earnings drift (point-in-time results)", earnings_drift(b, &ctx.results)?),
    ])
}

/// First-hour momentum on 15-minute bars: up 0.3% by 10:15 and above the open at 14:00, held until the square-off.
pub fn research_intraday(b: &Bars, flat_by: i64) -> Vec<Position> {
    const STEP: i64 = 15;
    let mut out = vec![false; b.len()];
    let (mut previous, mut open, mut first_hour, mut held) = (f64::NAN, f64::NAN, f64::NAN, false);
    for i in 0..b.len() {
        if i == 0 || b.day[i] != b.day[i - 1] {
            previous = if i > 0 { b.c[i - 1] } else { f64::NAN };
            (open, first_hour, held) = (b.o[i], f64::NAN, false);
        }
        if b.minute[i] + STEP == 10 * 60 + 15 && !previous.is_nan() {
            first_hour = b.c[i] / previous - 1.0;
        }
        if b.minute[i] == 14 * 60 - STEP && first_hour >= 0.003 && b.c[i] > open {
            held = true;
        }
        if b.minute[i] + 2 * STEP > flat_by {
            held = false;
        }
        out[i] = held;
    }
    vec![("rs_intraday_mom", "First-hour intraday momentum", out)]
}
