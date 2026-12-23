//! Historical fills (`research_execution.py`) and the bracket trade behind every possible entry (`lab.opportunities`).
use serde_json::Value;

use crate::clock::{Calendar, Session};
use crate::indicators::{Bars, atr};
use crate::money::{Fees, Product, Side};
use crate::stats::median;
use crate::{Error, Result};

pub const DAY: i64 = 1440;
const WEEK: i64 = 7 * DAY;

/// Costs and limits of a simulated fill.
pub struct Execution {
    pub fees: Fees,
    window: usize,
    max_share: f64,
    base: f64,
    impact: f64,
    stop_floor: f64,
}

pub struct Buy {
    pub quantity: i64,
    pub price: f64,
    pub fee: f64,
}

/// A finished bracket trade.
#[derive(Clone, Copy)]
pub struct Outcome {
    pub exit_bar: usize,
    pub net: f64,
    pub fees: f64,
    pub quantity: i64,
    pub paid: f64,
    pub slippage: f64,
}

impl Execution {
    pub fn parse(body: &Value) -> Result<Self> {
        let cfg = &body["execution"];
        let number = |v: &Value, key: &str| v[key].as_f64().ok_or_else(|| Error(format!("Execution settings have no {key}")));
        Ok(Self {
            fees: Fees::parse(&body["fees"])?,
            window: number(cfg, "volume_window")? as usize,
            max_share: number(cfg, "max_volume_share")?,
            base: number(cfg, "base_bps")? / 10000.0,
            impact: number(cfg, "volume_impact")?,
            stop_floor: number(body, "stop_floor")?,
        })
    }

    /// Median volume of the bars closed before each bar; 0 without enough of them.
    fn usual_volume(&self, volume: &[f64]) -> Vec<f64> {
        (0..volume.len()).map(|i| if i < self.window { 0.0 } else { median(&volume[i - self.window..i]) }).collect()
    }

    fn cap(&self, volume: f64) -> i64 {
        (volume * self.max_share) as i64
    }

    fn market_fill(&self, price: f64, quantity: i64, volume: f64, side: Side, stress: f64) -> f64 {
        let share = quantity as f64 / volume.max(quantity as f64);
        let impact = stress * (self.base + self.impact * (share * share));
        price * if side == Side::Buy { 1.0 + impact } else { 1.0 - impact }
    }

    /// The largest whole-share order whose price impact and fees fit the budget.
    fn affordable_buy(&self, cash: f64, price: f64, volume: f64, product: Product, stress: f64) -> Option<Buy> {
        let quote = |quantity: i64| {
            let fill = self.market_fill(price, quantity, volume, Side::Buy, stress);
            Buy { quantity, price: fill, fee: self.fees.total(product, Side::Buy, fill, quantity) }
        };
        let fits = |buy: &Buy| buy.quantity as f64 * buy.price + buy.fee <= cash;
        let mut high = ((cash / price) as i64).min(self.cap(volume)).max(0);
        for quantity in ((high - 4).max(0) + 1..=high).rev() {
            let buy = quote(quantity);
            if fits(&buy) {
                return Some(buy);
            }
        }
        high = (high - 4).max(0);
        let mut low = 0;
        while low < high {
            let quantity = (low + high + 1) / 2;
            if fits(&quote(quantity)) { low = quantity } else { high = quantity - 1 }
        }
        (low > 0).then(|| quote(low))
    }
}

/// Distance to the stop and to the target, as shares of the entry price.
pub fn brackets(stop_floor: f64, price: f64, range: f64, product: Product) -> (f64, f64) {
    let pct = range / price;
    if product == Product::Delivery {
        let stop = stop_floor.max(1.5 * pct);
        return (stop, 2.0 * stop);
    }
    let target = (1.5 * pct).clamp(0.006, 0.015);
    (stop_floor.max(1.2 * pct).min(target), target)
}

/// One stock, bar size and product, ready to be traded at different costs.
pub struct Market<'a> {
    pub bars: &'a Bars,
    pub step: i64,
    pub product: Product,
    pub execution: &'a Execution,
    sessions: Vec<Session>,
    volumes: Vec<f64>,
    ranges: Vec<f64>,
    mis_cutoff: i64,
    mis_flat: i64,
}

impl<'a> Market<'a> {
    pub fn new(bars: &'a Bars, step: i64, product: Product, execution: &'a Execution, calendar: &Calendar) -> Self {
        Self {
            sessions: bars.t.iter().map(|t| calendar.session(*t as f64)).collect(),
            volumes: execution.usual_volume(&bars.v),
            ranges: atr(bars, 14),
            mis_cutoff: calendar.mis_cutoff,
            mis_flat: calendar.mis_flat,
            bars,
            step,
            product,
            execution,
        }
    }

    /// The trade that a signal on each bar's close would open at the next bar's open, if it can be opened and closed.
    pub fn opportunities(&self, budget: f64, stress: f64) -> Vec<Option<Outcome>> {
        let n = self.bars.len();
        (0..n).map(|t| if t >= 20 && t + 1 < n { self.trade(t, budget, stress) } else { None }).collect()
    }

    fn trade(&self, t: usize, budget: f64, stress: f64) -> Option<Outcome> {
        let (b, e, product) = (self.bars, t + 1, self.product);
        let intraday = product == Product::Intraday;
        if intraday && !(self.sessions[e].open && b.minute[e] < self.mis_cutoff && b.day[t] == b.day[e]) {
            return None;
        }
        if self.step < DAY && !self.sessions[e].open {
            return None;
        }
        let reference = b.o[e];
        let Buy { quantity, price: entry, fee } =
            self.execution.affordable_buy(budget, reference, self.volumes[e], product, stress)?;
        let (stop, target) = brackets(self.execution.stop_floor, b.c[t], self.ranges[t], product);
        let base = entry * quantity as f64;
        let sale = |price: f64| self.execution.fees.total(product, Side::Sell, price, quantity);
        if target < 3.0 * (fee + sale(entry * (1.0 + target))) / base {
            return None;
        }
        let (stop, target) = (entry * (1.0 - stop), entry * (1.0 + target));
        let (mut sessions, mut last_day, mut at_market) = (0, None, false);
        for x in e..b.len() {
            if last_day != Some(b.day[x]) {
                sessions += 1;
                last_day = Some(b.day[x]);
            }
            if intraday && b.day[x] != b.day[e] {
                return None; // the bars of the square-off are missing
            }
            if self.step < DAY && !self.sessions[x].open {
                continue;
            }
            if !intraday && self.step != WEEK && b.day[x] == b.day[e] {
                continue;
            }
            let square_off = intraday && b.minute[x] >= self.mis_flat;
            let raw = if at_market || b.o[x] <= stop || square_off || sessions >= 5 {
                at_market = true;
                b.o[x]
            } else if b.o[x] > target {
                target
            } else if b.l[x] <= stop {
                at_market = true;
                stop
            } else if b.h[x] > target {
                target
            } else if self.step == WEEK {
                at_market = true;
                b.c[x]
            } else {
                continue;
            };
            if self.execution.cap(self.volumes[x]) < quantity {
                if self.step == WEEK {
                    return None;
                }
                continue;
            }
            let fill =
                if at_market { self.execution.market_fill(raw, quantity, self.volumes[x], Side::Sell, stress) } else { raw };
            let fees = fee + sale(fill);
            return Some(Outcome {
                exit_bar: x,
                net: ((fill - entry) * quantity as f64 - fees) / (base + fee),
                fees,
                quantity,
                paid: base + fee,
                slippage: quantity as f64 * (entry - reference + raw - fill),
            });
        }
        None
    }
}

/// The trades taken one at a time from these signal bars, if they end before `end`.
pub fn taken<'a>(
    signals: impl IntoIterator<Item = usize> + 'a,
    opportunities: &'a [Option<Outcome>],
    end: usize,
) -> impl Iterator<Item = (usize, &'a Outcome)> + 'a {
    let mut busy = 0;
    signals.into_iter().filter_map(move |i| {
        let outcome = opportunities[i].as_ref().filter(|o| i >= busy && o.exit_bar < end)?;
        busy = outcome.exit_bar;
        Some((i, outcome))
    })
}
