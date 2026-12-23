//! The pre-trade gate: which rules refuse an order, and how many shares the limits allow. Pure functions of their
//! arguments; `ledger.rs` gathers the facts. `broken` is the last word: it tests the finished order against `limits.rs`.
use crate::limits::{self, Caps, Ticket};
use crate::{Error, Request, Result};
use serde_json::{Value, json};

/// Limits of `config/india.json`. Fractions of the account unless noted.
pub struct Limits {
    pub risk_fraction: f64,
    pub position_cap: f64,
    /// Share of a stock's average daily turnover.
    pub participation: f64,
    pub daily_cap: i64,
    pub open_cap: usize,
    pub sector_cap: usize,
    /// Smallest distance to the stop, as a share of the price.
    pub stop_floor: f64,
}

pub struct Order {
    pub price: f64,
    pub stop: f64,
    pub target: f64,
    /// Rupees an operator asked for. Can only make the order smaller.
    pub wanted: Option<f64>,
}

/// The account, the market and the debate at the moment of the order.
#[derive(Default)]
pub struct Facts {
    pub active: bool,
    pub loss_breaker: bool,
    pub session: bool,
    pub market: bool,
    pub lower: f64,
    pub upper: f64,
    pub debate: bool,
    pub meta_veto: bool,
    pub already_long: bool,
    pub open: usize,
    /// Open positions in the stock's sector; `None` when the sector is unknown.
    pub sector: Option<usize>,
    pub uncorrelated: bool,
    pub entries_today: i64,
    /// The stock's last trade lost money within the hour.
    pub cooling: bool,
    pub recent_stops: usize,
    /// The stock's last five trades lost money together.
    pub unprofitable: bool,
    pub nav: f64,
    pub cash: f64,
    /// Average daily turnover in rupees.
    pub adv: f64,
    pub multiplier: f64,
}

/// Every rule the order breaks, in a fixed order. Empty: it may be sized.
pub fn vetoes(o: &Order, f: &Facts, l: &Limits) -> Vec<&'static str> {
    let bracket = 0.0 < f.lower && f.lower <= o.stop && o.stop < o.price && o.price < o.target && o.target <= f.upper;
    [
        (f.active, "INACTIVE"),
        (!f.loss_breaker, "LOSS_BREAKER"),
        (f.session, "SESSION"),
        (f.market, "MARKET_CONTROLS"),
        (bracket, "BAND_OR_BRACKET"),
        (o.price > 0.0 && o.price - o.stop >= o.price * l.stop_floor - 1e-9, "STOP_FLOOR"),
        (f.debate, "DEBATE"),
        (!f.meta_veto, "META_LABEL_SKIP"),
        (!f.already_long, "ALREADY_LONG"),
        (f.open < l.open_cap, "OPEN_CAP"),
        (f.sector.is_some_and(|n| n < l.sector_cap), "SECTOR_CAP"),
        (f.uncorrelated, "CORRELATION"),
        (f.entries_today < l.daily_cap, "DAILY_CAP"),
        (!f.cooling, "LOSS_COOLDOWN"),
        (f.recent_stops < 3, "STOP_GUARD"),
        (!f.unprofitable, "LOW_PROFIT"),
    ]
    .into_iter()
    .filter(|(ok, _)| !ok)
    .map(|(_, name)| name)
    .collect()
}

/// Shares for an order without vetoes: the smallest of the risk, position, liquidity and cash limits, then less when
/// markets are nervous, and never more than cash can pay including `buy_fee(shares)`.
pub fn size(o: &Order, f: &Facts, l: &Limits, buy_fee: impl Fn(i64) -> f64) -> i64 {
    let mut cap = (f.nav * l.risk_fraction / (o.price - o.stop))
        .min(f.nav * l.position_cap / o.price)
        .min(f.adv * l.participation / o.price)
        .min(f.cash / o.price);
    if let Some(rupees) = o.wanted {
        cap = cap.min(rupees / o.price);
    }
    let mut shares = (cap.max(0.0) * f.multiplier.clamp(0.0, 1.0)).floor() as i64;
    while shares > 0 && shares as f64 * o.price + buy_fee(shares) > f.cash {
        shares -= 1;
    }
    shares
}

/// The gain at the target is at least three times what buying and selling cost.
pub fn worth_the_costs(o: &Order, shares: i64, round_trip: f64) -> bool {
    (o.target - o.price) * shares as f64 >= 3.0 * round_trip
}

/// Rupees in billionths, to the nearest. Nothing for what is negative or no number, and the most that fits for what is larger.
fn billionths(rupees: f64) -> u64 {
    (rupees * 1e9).round() as u64
}

/// A share in units of 10^-12.
fn trillionths(share: f64) -> u64 {
    (share * 1e12).round() as u64
}

fn count(n: i64) -> u64 {
    n.max(0) as u64
}

/// The limits that a sized order breaks, by the rules of `limits.rs`. `fee`: what buying costs on top of the price.
pub fn broken(o: &Order, f: &Facts, l: &Limits, shares: i64, fee: f64) -> Vec<&'static str> {
    let order = Ticket {
        shares: count(shares),
        price: billionths(o.price),
        stop: billionths(o.stop),
        target: billionths(o.target),
        fee: if fee.is_nan() { u64::MAX } else { billionths(fee) },
        account: billionths(f.nav),
        cash: billionths(f.cash),
        turnover: billionths(f.adv),
        open: f.open as u64,
        in_sector: f.sector.map_or(u64::MAX, |n| n as u64),
        bought_today: count(f.entries_today),
    };
    let caps = Caps {
        risk: trillionths(l.risk_fraction),
        position: trillionths(l.position_cap),
        participation: trillionths(l.participation),
        stop_floor: trillionths(l.stop_floor),
        open: l.open_cap as u64,
        in_sector: l.sector_cap as u64,
        a_day: count(l.daily_cap),
    };
    if limits::allowed(order, caps) {
        return Vec::new();
    }
    [
        (limits::size(order), "LIMIT_SIZE"),
        (limits::bracket(order), "LIMIT_BRACKET"),
        (limits::stop_floor(order, caps), "LIMIT_STOP"),
        (limits::risk(order, caps), "LIMIT_RISK"),
        (limits::position(order, caps), "LIMIT_POSITION"),
        (limits::liquidity(order, caps), "LIMIT_LIQUIDITY"),
        (limits::cash(order), "LIMIT_CASH"),
        (limits::counts(order, caps), "LIMIT_COUNTS"),
    ]
    .into_iter()
    .filter(|(ok, _)| !ok)
    .map(|(_, name)| name)
    .collect()
}

/// The limits that each of these orders breaks. For the comparison with exact fractions and with OCaml: nothing is decided here.
pub fn check(request: &Request) -> Result<Value> {
    let number = |row: &Value, key: &str| match row.get(key) {
        Some(Value::Null) => Ok(f64::NAN),
        value => value.and_then(Value::as_f64).ok_or_else(|| Error(format!("Not a number: {key}"))),
    };
    let caps = &request.body["limits"];
    let limits = Limits {
        risk_fraction: number(caps, "risk_fraction")?,
        position_cap: number(caps, "position_cap")?,
        participation: number(caps, "participation")?,
        daily_cap: number(caps, "daily_cap")? as i64,
        open_cap: number(caps, "open_cap")? as usize,
        sector_cap: number(caps, "sector_cap")? as usize,
        stop_floor: number(caps, "stop_floor")?,
    };
    let test = |row: &Value| -> Result<Value> {
        let order =
            Order { price: number(row, "entry")?, stop: number(row, "stop")?, target: number(row, "target")?, wanted: None };
        let facts = Facts {
            open: number(row, "open")? as usize,
            sector: row["sector"].as_u64().map(|n| n as usize),
            entries_today: number(row, "today")? as i64,
            nav: number(row, "nav")?,
            cash: number(row, "cash")?,
            adv: number(row, "adv")?,
            ..Facts::default()
        };
        Ok(json!(broken(&order, &facts, &limits, number(row, "qty")? as i64, number(row, "fee")?)))
    };
    request.body["orders"].as_array().ok_or_else(|| Error("No orders".into()))?.iter().map(test).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    const LIMITS: Limits = Limits {
        risk_fraction: 0.005,
        position_cap: 0.15,
        participation: 0.01,
        daily_cap: 8,
        open_cap: 4,
        sector_cap: 2,
        stop_floor: 0.006,
    };

    type Change = fn(&mut Order, &mut Facts);

    fn order() -> Order {
        Order { price: 100.0, stop: 99.0, target: 102.0, wanted: None }
    }

    fn facts() -> Facts {
        Facts {
            active: true,
            loss_breaker: false,
            session: true,
            market: true,
            lower: 90.0,
            upper: 110.0,
            debate: true,
            meta_veto: false,
            already_long: false,
            open: 0,
            sector: Some(0),
            uncorrelated: true,
            entries_today: 0,
            cooling: false,
            recent_stops: 0,
            unprofitable: false,
            nav: 1e6,
            cash: 1e6,
            adv: 1e9,
            multiplier: 1.0,
        }
    }

    #[test]
    fn each_rule_vetoes_alone() {
        let cases: [(&str, Change); 18] = [
            ("INACTIVE", |_, f| f.active = false),
            ("LOSS_BREAKER", |_, f| f.loss_breaker = true),
            ("SESSION", |_, f| f.session = false),
            ("MARKET_CONTROLS", |_, f| f.market = false),
            ("BAND_OR_BRACKET", |_, f| f.lower = 99.5),
            ("BAND_OR_BRACKET", |_, f| f.upper = 101.0),
            ("STOP_FLOOR", |o, _| o.stop = 99.5),
            ("DEBATE", |_, f| f.debate = false),
            ("META_LABEL_SKIP", |_, f| f.meta_veto = true),
            ("ALREADY_LONG", |_, f| f.already_long = true),
            ("OPEN_CAP", |_, f| f.open = 4),
            ("SECTOR_CAP", |_, f| f.sector = Some(2)),
            ("SECTOR_CAP", |_, f| f.sector = None),
            ("CORRELATION", |_, f| f.uncorrelated = false),
            ("DAILY_CAP", |_, f| f.entries_today = 8),
            ("LOSS_COOLDOWN", |_, f| f.cooling = true),
            ("STOP_GUARD", |_, f| f.recent_stops = 3),
            ("LOW_PROFIT", |_, f| f.unprofitable = true),
        ];
        assert!(vetoes(&order(), &facts(), &LIMITS).is_empty());
        for (name, change) in cases {
            let (mut o, mut f) = (order(), facts());
            change(&mut o, &mut f);
            assert_eq!(vetoes(&o, &f, &LIMITS), [name]);
        }
    }

    /// An order that uses up its limits exactly, and one change that breaks each.
    #[test]
    fn each_limit_blocks_alone() {
        let limits = Limits { risk_fraction: 0.001, position_cap: 0.1, ..LIMITS };
        let test = |shares: i64, fee: f64, change: Change| {
            let (mut o, mut f) =
                (order(), Facts { adv: 1e7, cash: 100_050.0, open: 3, sector: Some(1), entries_today: 7, ..facts() });
            change(&mut o, &mut f);
            broken(&o, &f, &limits, shares, fee)
        };
        assert!(test(1000, 50.0, |_, _| ()).is_empty()); // Rs 1,000 at risk of Rs 10 lakh, Rs 1 lakh invested, 1% of the turnover
        assert_eq!(test(0, 50.0, |_, _| ()), ["LIMIT_SIZE"]);
        assert_eq!(test(-5, 50.0, |_, _| ()), ["LIMIT_SIZE"]);
        let cases: [(&str, Change); 14] = [
            ("LIMIT_BRACKET", |o, _| o.target = 100.0),
            ("LIMIT_BRACKET", |o, _| o.target = f64::NAN),
            ("LIMIT_STOP", |o, _| o.stop = 99.5),
            ("LIMIT_RISK", |o, _| o.stop = 98.99),
            ("LIMIT_LIQUIDITY", |_, f| f.adv = 9_999_998.0),
            ("LIMIT_LIQUIDITY", |_, f| f.adv = f64::NAN),
            ("LIMIT_CASH", |_, f| f.cash = 100_049.98),
            ("LIMIT_CASH", |_, f| f.cash = f64::NAN),
            ("LIMIT_COUNTS", |_, f| f.open = 4),
            ("LIMIT_COUNTS", |_, f| f.sector = Some(2)),
            ("LIMIT_COUNTS", |_, f| f.sector = None),
            ("LIMIT_COUNTS", |_, f| f.entries_today = 8),
            ("LIMIT_CASH", |_, f| f.cash = -1.0),
            ("LIMIT_STOP", |o, _| o.stop = 99.41),
        ];
        for (name, change) in cases {
            assert_eq!(test(1000, 50.0, change), [name]);
        }
        assert_eq!(test(1000, f64::NAN, |_, _| ()), ["LIMIT_CASH"]);
        assert_eq!(test(1000, 50.0, |_, f| f.nav = 999_980.0), ["LIMIT_RISK", "LIMIT_POSITION"]);
        assert_eq!(test(1000, 50.0, |o, _| o.stop = f64::NAN), ["LIMIT_BRACKET", "LIMIT_RISK"]);
        let huge = |o: &mut Order, f: &mut Facts| (o.price, f.nav, f.cash, f.adv) = (f64::INFINITY, f64::MAX, f64::MAX, f64::MAX);
        assert_eq!(
            test(i64::MAX, f64::MAX, huge),
            ["LIMIT_BRACKET", "LIMIT_RISK", "LIMIT_POSITION", "LIMIT_LIQUIDITY", "LIMIT_CASH"]
        );
    }

    #[test]
    fn the_tightest_limit_sets_the_size() {
        let shares = |change: Change| {
            let (mut o, mut f) = (order(), facts());
            change(&mut o, &mut f);
            size(&o, &f, &LIMITS, |n| n as f64 * 0.1)
        };
        assert_eq!(shares(|_, _| ()), 1500); // position: 15% of Rs 10 lakh at Rs 100
        assert_eq!(shares(|o, _| o.stop = 90.0), 500); // risk: Rs 5,000 at Rs 10 a share
        assert_eq!(shares(|_, f| f.adv = 1e6), 100); // liquidity
        assert_eq!(shares(|_, f| f.cash = 10_010.0), 100); // cash, exactly enough for the fee
        assert_eq!(shares(|_, f| f.cash = 10_009.0), 99);
        assert_eq!(shares(|o, _| o.wanted = Some(5000.0)), 50);
        assert_eq!(shares(|o, _| o.wanted = Some(1e9)), 1500);
        assert_eq!((shares(|_, f| f.multiplier = 0.5), shares(|_, f| f.multiplier = 9.0)), (750, 1500));
        assert_eq!((shares(|_, f| f.multiplier = -1.0), shares(|_, f| f.cash = -5.0)), (0, 0));
    }
}
