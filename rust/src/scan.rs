//! Ranks liquid cash-equity candidates and keeps every exclusion with its reasons.
use serde_json::{Value, json};

use crate::bars::{Archive, Bar, actions_for, readonly};
use crate::clock::{day_of, iso};
use crate::listing::{Row, markets, number, object, state, text};
use crate::stats::{ema, mean, median, pstdev, rsi, sma};
use crate::{Error, Request, Result, parallel};

const WEIGHTS: [(&str, f64); 4] = [("momentum", 0.45), ("week", 0.25), ("log_turnover", 0.20), ("atr_pct", -0.10)];

struct Settings {
    min_turnover: f64,
    min_price: f64,
    max_spread: f64,
    min_depth: f64,
    vix: f64,
    breadth: f64,
    exclude: Vec<String>,
}

impl Settings {
    fn parse(cfg: &Value) -> Result<Self> {
        let get = |key: &str| cfg[key].as_f64().ok_or_else(|| Error(format!("Scanner setting {key} is missing")));
        Ok(Self {
            min_turnover: get("min_turnover")?,
            min_price: get("min_price")?,
            max_spread: get("max_spread")?,
            min_depth: get("min_depth")?,
            vix: get("vix")?,
            breadth: get("breadth")?,
            exclude: cfg["exclude"].as_array().into_iter().flatten().filter_map(|s| s.as_str().map(str::to_owned)).collect(),
        })
    }
}

/// The dates a scan is judged against.
struct Dates {
    last_close: Option<i64>,
    reference: Option<String>,
}

fn atr(bars: &[Bar]) -> Option<f64> {
    let first = bars.first().map(|b| b.h - b.l);
    let rest = bars.windows(2).map(|w| {
        let (previous, b) = (w[0].c, &w[1]);
        (b.h - b.l).max((b.h - previous).abs()).max((b.l - previous).abs())
    });
    sma(&first.into_iter().chain(rest).collect::<Vec<_>>(), 14)
}

fn closes(bars: &[Bar]) -> Vec<f64> {
    bars.iter().map(|b| b.c).collect()
}

fn short_term(bars: &[Bar]) -> bool {
    let c = closes(bars);
    let numbers = || Some((ema(&c, 20)?, ema(&c, 50)?, rsi(&c, 14)?, atr(bars)? / c.last()?));
    bars.len() >= 50
        && numbers().is_some_and(|(fast, slow, strength, range)| {
            fast > slow && (40.0..=72.0).contains(&strength) && (0.001..=0.025).contains(&range)
        })
}

fn factors(
    cfg: &Settings,
    dates: &Dates,
    item: &Row,
    bars: &[Bar],
    micro: &Row,
    nifty_return: Option<f64>,
    intraday: &[Bar],
) -> Row {
    let mut reasons: Vec<String> = Vec::new();
    let mut because = |yes: bool, reason: &str| {
        if yes {
            reasons.push(reason.into());
        }
    };
    let mut row = item.clone();
    row.insert("tier".into(), Value::Null);
    row.insert("score".into(), Value::Null);
    row.insert("reasons".into(), Value::Null); // keeps Python's key order; filled in below
    because(cfg.exclude.iter().any(|s| s == text(item, "symbol")), "operator_excluded");
    because(text(item, "series") != "EQ", "trade_to_trade");
    because(text(item, "kind") == "fund", "fund_outside_stock_universe");
    let c = closes(bars);
    let n = c.len();
    let averages = if n >= 200 { ema(&c, 50).zip(ema(&c, 200)).zip(rsi(&c, 14)).zip(atr(bars)) } else { None };
    let Some((((m50, m200), strength), range)) = averages else {
        because(true, "insufficient_history");
        row.insert("reasons".into(), reasons.into());
        return row;
    };
    let price = c[n - 1];
    because(Some(day_of(bars[n - 1].t)) != dates.last_close, "stale_daily_history");
    let turnover = median(&bars[n - 20..].iter().map(|b| b.v * b.c).collect::<Vec<_>>());
    because(turnover < cfg.min_turnover || price < cfg.min_price, "illiquid");
    let day = price / c[n - 2] - 1.0;
    because(day > 0.15, "spike_1d");
    because(day <= -0.05 || number(micro, "hour_return").unwrap_or(0.0) <= -0.02, "free_fall");
    let session = micro.get("session_date").and_then(Value::as_str);
    because(dates.reference.is_none() || session != dates.reference.as_deref(), "current_market_controls_unavailable");
    for key in ["surveillance", "circuit_locked"] {
        match micro.get(key) {
            None | Some(Value::Null) => because(true, &format!("{key}_unknown")),
            Some(flag) => because(truthy(flag), key),
        }
    }
    let spread = number(micro, "spread");
    because(spread.is_none(), "spread_unknown");
    because(spread.is_some_and(|v| v < 0.0 || v > cfg.max_spread), "wide_spread");
    let depth = number(micro, "depth");
    because(depth.is_none(), "depth_unknown");
    because(depth.is_some_and(|v| v < cfg.min_depth), "thin_book");
    because(micro.get("event_risk").is_some_and(truthy), "event_risk");

    let high = bars[n.saturating_sub(252)..].iter().map(|b| b.h).fold(f64::MIN, f64::max);
    let trend = price > m50 && m50 > m200 && (45.0..=78.0).contains(&strength) && price / high >= 0.75;
    let relative = nifty_return.map(|nifty| price / c[n - 64] - 1.0 - nifty);
    let tier = if trend && relative.is_some_and(|r| r > 0.0) {
        "TREND"
    } else if short_term(intraday) {
        "SHORT_TERM"
    } else {
        "POTENTIAL"
    };
    for (key, value) in [
        ("tier", json!(tier)),
        ("reasons", json!(reasons)),
        ("momentum", json!(c[n - 22] / c[n - 64] - 1.0)),
        ("week", json!(price / c[n - 6] - 1.0)),
        ("log_turnover", json!(turnover.max(1.0).ln())),
        ("atr_pct", json!(range / price)),
        ("relative", json!(relative)),
        ("delivery_pct", micro.get("delivery_pct").cloned().unwrap_or_default()),
        ("sector_strength", micro.get("sector_strength").cloned().unwrap_or_default()),
    ] {
        row.insert(key.into(), value);
    }
    row
}

/// Python's idea of a true value.
fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64() != Some(0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

fn eligible(row: &Row) -> bool {
    !row.get("reasons").is_some_and(truthy)
}

/// Whether the market is too weak for new positions; `None` when the regime data is incomplete.
fn risk_off(cfg: &Settings, regime: &Row) -> Option<bool> {
    let read = |key| number(regime, key);
    let (nifty, average, vix, breadth) = (read("nifty")?, read("sma50")?, read("vix")?, read("breadth")?);
    Some((nifty < average && vix > cfg.vix) || breadth < cfg.breadth)
}

fn rank(cfg: &Settings, mut rows: Vec<Row>, regime: &Row) -> Value {
    let risk_off = risk_off(cfg, regime);
    let pool: Vec<usize> = (0..rows.len()).filter(|&i| number(&rows[i], "momentum").is_some() && eligible(&rows[i])).collect();
    let mut scores = vec![0.0; pool.len()];
    for (key, weight) in WEIGHTS {
        let values: Vec<f64> = pool.iter().filter_map(|&i| number(&rows[i], key)).collect();
        let spread = if values.len() < 2 { 0.0 } else { pstdev(&values) };
        if spread != 0.0 {
            let center = mean(&values);
            for (score, value) in scores.iter_mut().zip(values) {
                *score += weight * (value - center) / spread;
            }
        }
    }
    for (&i, score) in pool.iter().zip(scores) {
        let row = &mut rows[i];
        row.insert("score".into(), json!(score));
        let reason = match risk_off {
            None => Some("regime_unavailable"),
            Some(true) if text(row, "tier") != "TREND" => Some("risk_off"),
            _ => None,
        };
        if let Some(reason) = reason {
            row.insert("reasons".into(), json!([reason]));
        }
    }
    let score = |r: &Row| number(r, "score").unwrap_or(0.0);
    rows.sort_by(|a, b| {
        (!eligible(a))
            .cmp(&!eligible(b))
            .then(score(b).total_cmp(&score(a)))
            .then_with(|| text(a, "symbol").cmp(text(b, "symbol")))
    });
    json!({"risk_off": risk_off, "rows": rows})
}

pub fn scan(request: &Request) -> Result<Value> {
    let cfg = Settings::parse(&request.body["scanner"])?;
    let (now, calendar) = (request.now, &request.calendar);
    let reference = calendar.reference_day(now).map(iso);
    let dates = Dates { last_close: calendar.last_close_date(now), reference };
    let controls = state(&request.runtime, "controls.json")?;
    let session = controls.get("session_date").cloned().unwrap_or_default();
    let current = dates.reference.is_some() && session.as_str() == dates.reference.as_deref();
    let regime = if current { object(&controls, "regime") } else { Row::new() };
    let nifty_return = number(&regime, "nifty_return_63");
    let per_symbol = object(&controls, "symbols");
    let actions = state(&request.runtime, "corporate_actions.json")?;

    let mut items = markets(request)?;
    let ranked = |r: &Row| r.get("universe_rank").is_some_and(truthy);
    if items.iter().any(ranked) {
        items.retain(ranked); // scan the top-N universe once it exists
    }
    let path = request.candles();
    let open = || if path.exists() { Ok(Some(Archive { db: readonly(&path)?, now, calendar })) } else { Ok(None) };
    let rows = parallel(&items, open, |archive, item| {
        let symbol = text(item, "symbol");
        let mut micro = object(&per_symbol, symbol);
        micro.insert("session_date".into(), session.clone());
        let (mut daily, mut intraday) = (Vec::new(), Vec::new());
        // Only instruments with an observed daily close can produce daily factors.
        if let Some(archive) = archive.as_ref().filter(|_| item.get("as_of").is_some_and(truthy)) {
            let events = actions_for(&actions, symbol)?;
            daily = archive.candles(symbol, "1d", &events, 260)?;
            daily.drain(..daily.len().saturating_sub(252));
            if dates.reference.is_some() && daily.last().is_some_and(|b| Some(day_of(b.t)) == dates.last_close) {
                intraday = archive.candles(symbol, "15m", &events, 60)?;
            }
        }
        Ok(factors(&cfg, &dates, item, &daily, &micro, nifty_return, &intraday))
    })?;
    Ok(rank(&cfg, rows, &regime))
}
