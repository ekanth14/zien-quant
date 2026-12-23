//! The Swing Lab study (`swing_lab.py`): every rule with every exit on every stock, how each did against the universe,
//! and what the candidate system has open or is waiting for today.
use serde_json::{Map, Value, json};
use std::cmp::Ordering;
use std::collections::{BTreeMap, HashMap};

use crate::bars::{Archive, actions_for, readonly};
use crate::clock::{iso, year_month_day};
use crate::indicators::{Bars, highest, lowest};
use crate::listing::state;
use crate::potential::NIFTY;
use crate::series::{mean, sum};
use crate::stats::py_sum;
use crate::swing_model::{self, Levels, Priced};
use crate::swing_rules::{CANDIDATE_RULE, Features, RULES, Regime};
use crate::{Error, Request, Result, parallel};

const HISTORY: i64 = 1500;
/// Bars a stock needs, and the first bar a signal may fire on.
const MIN_BARS: usize = 250;
const START: usize = 200;
/// A daily move above this percentage is a bad print or a split that was not adjusted for.
const BAD_MOVE: f64 = 35.0;
/// The widest stop, as a share of the entry price.
const MAX_RISK: f64 = 0.25;
const RECENT_BARS: usize = 15;
const SHOWN: usize = 60;

#[derive(PartialEq)]
enum Leave {
    Trail,
    BelowEma,
    Target(f64),
    Time,
    AboveSma,
}

struct Exit {
    key: &'static str,
    name: &'static str,
    /// Sessions until the position is closed anyway.
    hold: usize,
    leave: Leave,
}

const EXITS: [Exit; 7] = [
    Exit { key: "trail3", name: "3-ATR trailing stop", hold: 120, leave: Leave::Trail },
    Exit { key: "ema20", name: "close under the 20 EMA", hold: 120, leave: Leave::BelowEma },
    Exit { key: "rr2_20", name: "2R target or 20 sessions", hold: 20, leave: Leave::Target(2.0) },
    Exit { key: "rr3_40", name: "3R target or 40 sessions", hold: 40, leave: Leave::Target(3.0) },
    Exit { key: "time5", name: "5 sessions", hold: 5, leave: Leave::Time },
    Exit { key: "time10", name: "10 sessions", hold: 10, leave: Leave::Time },
    Exit { key: "mr5", name: "close above the 5 SMA", hold: 10, leave: Leave::AboveSma },
];
const CANDIDATE_EXIT: &str = "rr3_40";

#[derive(Clone, Copy, PartialEq)]
pub enum Status {
    /// Fired on the last bar: to be bought at the next open.
    Signal,
    Open,
    Closed,
}

pub struct Trade {
    pub stock: usize,
    pub status: Status,
    pub entry: f64,
    pub stop: f64,
    target: Option<f64>,
    /// Bars of the entry and of the exit; both the signal bar for a `Signal`.
    pub first: usize,
    pub last: usize,
    pub gross: f64,
    pub net: f64,
    r: f64,
    /// Percent of the entry price at risk.
    pub risk: f64,
    why: &'static str,
    pub market_up: bool,
    pub strength: Option<f64>,
}

fn finite(x: f64) -> Option<f64> {
    x.is_finite().then_some(x)
}

/// Walks one purchase at `first`'s open to its end. `None` as the reason when the bars end first.
fn follow(f: &Features, first: usize, stop: f64, exit: &Exit) -> (usize, f64, Option<&'static str>) {
    let (b, entry) = (f.b, f.b.o[first]);
    let risk = entry - stop;
    let target = if let Leave::Target(times) = exit.leave { entry + times * risk } else { f64::INFINITY };
    let (mut level, mut peak) = (stop, entry);
    for j in first..b.len().min(first + exit.hold) {
        let later = j > first;
        if later && b.o[j] <= level {
            return (j, b.o[j], Some("gap stop"));
        }
        if b.l[j] <= level {
            return (j, level, Some("stop"));
        }
        if b.h[j] >= target {
            return (j, if later { target.max(b.o[j]) } else { target }, Some("target"));
        }
        let signal = match exit.leave {
            Leave::AboveSma => b.c[j] > f.sma5[j],
            Leave::BelowEma => later && b.c[j] < f.ema20[j],
            _ => false,
        };
        if signal {
            return (j, b.c[j], Some("signal"));
        }
        if exit.leave == Leave::Trail {
            peak = peak.max(b.c[j]);
            if peak >= entry + risk {
                level = level.max(entry);
            }
            level = level.max(peak - 3.0 * f.atr[j]);
        }
    }
    if b.len() < first + exit.hold {
        return (b.len() - 1, b.c[b.len() - 1], None);
    }
    let last = first + exit.hold - 1;
    (last, b.c[last], Some("time"))
}

/// Every trade of one exit from a rule's signals `(bar, stop)`, one at a time.
fn walk(f: &Features, stock: usize, signals: &[(usize, f64)], exit: &Exit, cost: f64) -> Vec<Trade> {
    let (b, n) = (f.b, f.b.len());
    let bad = |from: usize, to: usize| f.move_pct[from..=to].iter().any(|m| m.abs() > BAD_MOVE);
    let mut out = Vec::new();
    let mut free = 0;
    for (i, stop) in signals.iter().copied().filter(|(_, stop)| stop.is_finite()) {
        if i < free {
            continue;
        }
        let first = (i + 1).min(n - 1);
        let entry = if i + 1 == n { b.c[i] } else { b.o[first] };
        let risk = entry - stop;
        if risk <= 0.0 || risk / entry > MAX_RISK {
            continue;
        }
        let target = if let Leave::Target(times) = exit.leave { Some(entry + times * risk) } else { None };
        let (market_up, strength) = (f.market_up[i], finite(f.strength[i]));
        let open = Trade {
            stock,
            entry,
            stop,
            target,
            first,
            market_up,
            strength,
            status: Status::Signal,
            last: first,
            gross: 0.0,
            net: 0.0,
            r: 0.0,
            risk: risk / entry * 100.0,
            why: "",
        };
        if i + 1 == n {
            out.push(open);
            continue;
        }
        if bad(i.saturating_sub(5), first) {
            continue;
        }
        let (last, price, why) = follow(f, first, stop, exit);
        if bad(first, last) {
            continue;
        }
        free = last + 1;
        let gross = price / entry - 1.0;
        out.push(Trade {
            status: if why.is_some() { Status::Closed } else { Status::Open },
            last,
            gross: gross * 100.0,
            net: (gross - cost) * 100.0,
            r: (gross - cost) * entry / risk,
            why: why.unwrap_or("open"),
            ..open
        });
    }
    out
}

/// A closed trade as the scorecards need it.
struct Closed {
    day: i64,
    out: i64,
    gross: f64,
    net: f64,
    r: f64,
    days: f64,
}

/// A row of today's radar and the number it is sorted by.
type Ranked = (f64, Value);

#[derive(Default)]
struct Radar {
    forming: Vec<Ranked>,
    signals: Vec<Ranked>,
    open: Vec<Ranked>,
    recent: Vec<Ranked>,
}

/// What the study keeps of one stock.
#[derive(Default)]
struct Studied {
    /// Daily returns by session, without the bad moves.
    returns: Vec<(i64, f64)>,
    last_session: Option<i64>,
    open: usize,
    closed: Vec<((usize, usize), Closed)>,
    candidates: Vec<Trade>,
    /// Kept only for stocks the candidate system traded.
    prices: Option<Bars>,
    radar: Radar,
}

struct Study<'a> {
    symbols: &'a [String],
    sectors: &'a Map<String, Value>,
    ranks: HashMap<&'a str, &'a Value>,
    regime: Regime,
    cost: f64,
}

impl Study<'_> {
    fn stock(&self, stock: usize, bars: Bars) -> Studied {
        let n = bars.len();
        let change = |k: usize| bars.c[k] / bars.c[k - 1] - 1.0;
        let mut out = Studied {
            returns: (1..n).map(|k| (bars.day[k], change(k))).filter(|(_, r)| r.abs() * 100.0 <= BAD_MOVE).collect(),
            ..Default::default()
        };
        if n < MIN_BARS {
            return out;
        }
        out.last_session = Some(bars.day[n - 1]);
        let f = Features::new(&bars, &self.regime);
        for (r, rule) in RULES.iter().enumerate() {
            let signals: Vec<(usize, f64)> = (START..n)
                .map(|i| (i, (rule.check)(&f, i)))
                .filter(|(_, (fired, _))| *fired)
                .map(|(i, (_, stop))| (i, stop))
                .collect();
            for (e, exit) in EXITS.iter().enumerate().filter(|(_, exit)| rule.reverts || exit.leave != Leave::AboveSma) {
                let candidate = rule.name == CANDIDATE_RULE && exit.key == CANDIDATE_EXIT;
                for t in walk(&f, stock, &signals, exit, self.cost) {
                    match t.status {
                        Status::Open => out.open += 1,
                        Status::Closed => out.closed.push((
                            (r, e),
                            Closed {
                                day: bars.day[t.first],
                                out: bars.day[t.last],
                                gross: t.gross,
                                net: t.net,
                                r: t.r,
                                days: (t.last - t.first + 1) as f64,
                            },
                        )),
                        Status::Signal => {}
                    }
                    if candidate {
                        self.show(&mut out.radar, &t, &bars);
                        if t.status != Status::Signal {
                            out.candidates.push(t);
                        }
                    }
                }
            }
        }
        out.radar.forming.extend(self.setup(&f, stock));
        if !out.candidates.is_empty() {
            out.prices = Some(bars);
        }
        out
    }

    fn named(&self, stock: usize, mut row: Value) -> Value {
        let symbol = &self.symbols[stock];
        row["sym"] = symbol.as_str().into();
        row["sector"] = self.sectors.get(symbol).cloned().unwrap_or_default();
        row["rank"] = self.ranks.get(symbol.as_str()).copied().cloned().unwrap_or_default();
        row
    }

    fn show(&self, radar: &mut Radar, t: &Trade, b: &Bars) {
        let n = b.len();
        let traded = |v: Value| if t.status == Status::Signal { Value::Null } else { v };
        let status = match t.status {
            Status::Signal => "SIGNAL",
            Status::Open => "OPEN",
            Status::Closed => "CLOSED",
        };
        let mut row = json!({
            "sym": null, "entry": t.entry, "stop": t.stop, "target": t.target, "rs63": t.strength, "mkt_up": t.market_up,
            "status": status, "t_in": traded(b.t[t.first].into()), "t_out": traded(b.t[t.last].into()), "exit": CANDIDATE_EXIT,
            "net": traded(t.net.into()), "R": traded(t.r.into()), "days": traded((t.last - t.first + 1).into()),
            "why": traded(t.why.into()),
        });
        let (list, key) = match t.status {
            Status::Signal => {
                row["t_sig"] = b.t[n - 1].into();
                (&mut radar.signals, -strength_or_last(t.strength))
            }
            Status::Open if t.market_up => {
                row["last"] = b.c[n - 1].into();
                row["unreal"] = ((b.c[n - 1] / t.entry - 1.0) * 100.0).into();
                (&mut radar.open, -b.t[t.first] as f64)
            }
            Status::Closed if t.last + RECENT_BARS >= n => (&mut radar.recent, -b.t[t.last] as f64),
            _ => return,
        };
        list.push((key, self.named(t.stock, row)));
    }

    /// The candidate's setup when the last close stands tight near its high and waits for the trigger.
    fn setup(&self, f: &Features, stock: usize) -> Option<Ranked> {
        let (b, i) = (f.b, f.b.len() - 1);
        let (close, range, high52) = (b.c[i], f.atr[i], f.high252[i]);
        let (high, low) = (highest(&b.h[i - 9..=i]), lowest(&b.l[i - 9..=i]));
        if !(f.uptrend(i) && close >= 0.92 * high52 && high - low < 3.6 * range) {
            return None;
        }
        let (trigger, stop) = (high + 0.05, low - 0.3 * range);
        let risk = trigger - stop;
        let distance = (trigger / close - 1.0) * 100.0;
        let row = json!({
            "close": close, "atr_pct": range / close * 100.0, "rs63": finite(f.strength[i]),
            "from_high": (close / high52 - 1.0) * 100.0, "trend": true, "tight": true, "near_high": true,
            "mkt_up": f.market_up[i], "t": b.t[i], "state": "FORMING", "trigger": trigger, "stop": stop,
            "target": trigger + 3.0 * risk, "risk_pct": risk / trigger * 100.0, "dist_pct": distance,
            "vol_need": finite(1.3 * f.volume[i]),
        });
        Some((distance, self.named(stock, row)))
    }
}

/// For sorting the strongest first: an unknown strength comes last, and so does exactly 0, as in Python.
pub fn strength_or_last(strength: Option<f64>) -> f64 {
    strength.filter(|s| *s != 0.0).unwrap_or(-1e9)
}

fn average(v: &[f64]) -> Option<f64> {
    let known: Vec<f64> = v.iter().copied().filter(|x| x.is_finite()).collect();
    (!known.is_empty()).then(|| mean(&known))
}

/// One exit's scorecard. The last third of all entry days, from `cut` on, is out-of-sample.
struct Score {
    row: Value,
    count: usize,
    net: Option<f64>,
    excess: Option<f64>,
    oos_excess: Option<f64>,
}

fn score(exit: &Exit, trades: &[&Closed], universe: &Levels, cut: i64) -> Score {
    let column = |f: fn(&Closed) -> f64| trades.iter().map(|t| f(t)).collect::<Vec<_>>();
    let level = |day: i64| universe.at(day).unwrap_or(f64::NAN);
    let excess: Vec<f64> = trades.iter().map(|t| t.gross - (level(t.out) / level(t.day - 1) - 1.0) * 100.0).collect();
    let net = column(|t| t.net);
    let part = |v: &[f64], late: bool| {
        average(&v.iter().zip(trades).filter(|(_, t)| (t.day >= cut) == late).map(|(x, _)| *x).collect::<Vec<_>>())
    };
    let mut years: BTreeMap<i64, Vec<f64>> = BTreeMap::new();
    for t in trades {
        years.entry(year_month_day(t.day).0).or_default().push(t.net);
    }
    let years: Vec<(i64, f64)> = years.into_iter().map(|(year, v)| (year, mean(&v))).collect();
    let (count, average_net, average_excess, oos_excess) = (trades.len(), average(&net), average(&excess), part(&excess, true));
    let row = json!({
        "exit": exit.key, "exit_name": exit.name, "n": count,
        "win": net.iter().filter(|r| **r > 0.0).count() as f64 / count as f64 * 100.0, "net": average_net,
        "R": average(&column(|t| t.r)), "days": average(&column(|t| t.days)), "excess": average_excess,
        "is_net": part(&net, false), "oos_net": part(&net, true), "oos_excess": oos_excess,
        "n_oos": trades.iter().filter(|t| t.day >= cut).count(),
        "years": years.iter().map(|(year, r)| (year.to_string(), json!(r))).collect::<Map<_, _>>(),
        "years_up": years.iter().filter(|(_, r)| *r > 0.0).count(), "total_R": sum(&column(|t| t.r)),
    });
    Score { row, count, net: average_net, excess: average_excess, oos_excess }
}

/// Every rule with its exits, the best of them by excess return, and whether the rule still works.
fn summarize(closed: &[Vec<Closed>], universe: &Levels) -> (Vec<Value>, Option<i64>) {
    let mut days: Vec<i64> = closed.iter().flatten().map(|t| t.day).collect();
    days.sort_unstable();
    let Some(cut) = days.get(days.len() * 2 / 3).copied() else { return (Vec::new(), None) };
    let mut rules: Vec<(bool, f64, Value)> = Vec::with_capacity(RULES.len());
    for (r, rule) in RULES.iter().enumerate() {
        let kind = if rule.reverts { "mr" } else { "trend" };
        let mut scores = Vec::new();
        for (e, exit) in EXITS.iter().enumerate() {
            let trades: Vec<&Closed> = closed[r * EXITS.len() + e].iter().collect();
            if !trades.is_empty() {
                scores.push(score(exit, &trades, universe, cut));
            }
        }
        let enough = scores.iter().any(|s| s.count >= 20);
        let mut best: Option<&Score> = None;
        for s in scores.iter().filter(|s| !enough || s.count >= 20) {
            if best.is_none_or(|b| s.excess.unwrap_or(-1e9) > b.excess.unwrap_or(-1e9)) {
                best = Some(s);
            }
        }
        let positive = |x: Option<f64>| x.is_some_and(|x| x > 0.0);
        let working =
            best.is_some_and(|b| b.count >= 30 && b.excess.unwrap_or(0.0) >= 0.25 && positive(b.oos_excess) && positive(b.net));
        let lead = best.and_then(|b| b.excess).filter(|x| *x != 0.0).unwrap_or(-1e9);
        let row = json!({"rule": rule.name, "kind": kind, "best": best.map(|b| b.row.clone()),
                         "exits": scores.iter().map(|s| s.row.clone()).collect::<Vec<_>>(), "working": working});
        rules.push((!working, -lead, row));
    }
    rules.sort_by(|a, b| a.0.cmp(&b.0).then(a.1.partial_cmp(&b.1).unwrap_or(Ordering::Equal)));
    (rules.into_iter().map(|r| r.2).collect(), Some(cut))
}

pub fn study(request: &Request) -> Result<Value> {
    let body = &request.body;
    let universe = state(&request.runtime, "universe.json")?;
    let listed: Vec<&Value> = universe.get("symbols").and_then(Value::as_array).into_iter().flatten().take(2000).collect();
    let names = body["symbols"].as_array().filter(|s| !s.is_empty());
    let names: Vec<&Value> = names.map_or_else(|| listed.iter().map(|r| &r["symbol"]).collect(), |s| s.iter().collect());
    let symbols: Vec<String> = names.into_iter().filter_map(Value::as_str).map(str::to_owned).collect();
    let empty = Map::new();
    let sectors = body["sectors"].as_object().unwrap_or(&empty);
    let by_symbol = |key: &'static str| -> HashMap<&str, &Value> {
        listed.iter().filter_map(|r| Some((r["symbol"].as_str()?, &r[key]))).collect()
    };
    let turnover = by_symbol("median_turnover");

    let path = request.candles();
    let actions = state(&request.runtime, "corporate_actions.json")?;
    let read = |archive: &Archive, symbol: &str| -> Result<Bars> {
        Ok(Bars::from(&archive.candles(symbol, "1d", &actions_for(&actions, symbol)?, HISTORY)?[..]))
    };
    let open = || Ok(Archive { db: readonly(&path)?, now: request.now, calendar: &request.calendar });
    let nifty = if path.exists() { read(&open()?, NIFTY)? } else { Bars::from(&[][..]) };
    let study = Study {
        symbols: &symbols,
        sectors,
        ranks: by_symbol("rank"),
        regime: Regime::new(&nifty),
        cost: body["cost"].as_f64().ok_or_else(|| Error("Request has no cost".into()))?,
    };
    let numbers: Vec<usize> = if path.exists() { (0..symbols.len()).collect() } else { Vec::new() };
    let studied = parallel(&numbers, open, |archive, i| Ok(study.stock(*i, read(archive, &symbols[*i])?)))?;

    let mut returns: BTreeMap<i64, Vec<f64>> = BTreeMap::new();
    let mut closed: Vec<Vec<Closed>> = (0..RULES.len() * EXITS.len()).map(|_| Vec::new()).collect();
    let (mut tested, mut still_open, mut last_session) = (0usize, 0, None);
    let (mut candidates, mut prices, mut radar) = (Vec::new(), HashMap::new(), Radar::default());
    for (i, s) in studied.into_iter().enumerate() {
        for (day, r) in s.returns {
            returns.entry(day).or_default().push(r);
        }
        tested += usize::from(s.last_session.is_some());
        last_session = last_session.max(s.last_session);
        still_open += s.open;
        for ((rule, exit), trade) in s.closed {
            closed[rule * EXITS.len() + exit].push(trade);
        }
        candidates.extend(s.candidates);
        if let Some(bars) = s.prices {
            prices.insert(i, bars);
        }
        radar.forming.extend(s.radar.forming);
        radar.signals.extend(s.radar.signals);
        radar.open.extend(s.radar.open);
        radar.recent.extend(s.radar.recent);
    }
    // The equal-weight universe: each session the mean return of the stocks that traded.
    let mut level = 1.0;
    let equal: Vec<(i64, f64)> = returns
        .into_iter()
        .filter(|(_, r)| r.len() >= 5)
        .map(|(day, r)| {
            level *= 1.0 + py_sum(r.iter().copied()) / r.len() as f64;
            (day, level)
        })
        .collect();
    let equal = Levels(equal);
    let (rules, cut) = summarize(&closed, &equal);
    let index = Levels(nifty.day.iter().copied().zip(nifty.c.iter().copied()).collect());
    let priced = Priced { trades: &candidates, prices: &prices, symbols: &symbols };
    let lists = [("forming", radar.forming), ("signals", radar.signals), ("open", radar.open), ("recent", radar.recent)];
    let (mut shown, mut counts) = (Map::new(), Map::new());
    for (name, mut list) in lists {
        list.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(Ordering::Equal));
        counts.insert(name.into(), list.len().into());
        shown.insert(name.into(), list.into_iter().take(SHOWN).map(|(_, row)| row).collect());
    }
    Ok(json!({
        "stocks": tested, "universe": symbols.len(), "trades": closed.iter().map(Vec::len).sum::<usize>(), "open_trades": still_open,
        "session": last_session.map(iso), "first_entry": closed.iter().flatten().map(|t| t.day).min().map(iso),
        "rules": rules, "cut": cut.map(iso), "model": swing_model::portfolio(&priced, &index, &equal, study.cost),
        "profile": swing_model::profile(&priced, sectors, &turnover), "best": swing_model::best_stocks(&priced, sectors),
        "radar": shown, "radar_counts": counts,
        "market": {"nifty_up": study.regime.up.last(), "nifty": nifty.c.last(), "nifty_as_of": nifty.t.last()},
    }))
}
