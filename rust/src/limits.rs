//! The limits that no approved paper order may break, tested once more before it is written.
//!
//! Rust compiles this file, and Rattle proves it. The lines that start with `//@` are the promises: comments to
//! Rust, contracts to Rattle. `scripts/build_rattle.py` makes the one from the other, so the file keeps to what both
//! languages share: whole numbers, no conditional code and no tests (those are in `gate.rs`).
//!
//! Rupees are in billionths, and shares of an amount in units of 10^-12. Every input has 64 bits and every product 128,
//! so nothing here can overflow.

/// An order, and the account and the market at that moment.
#[derive(Clone, Copy)]
pub struct Ticket {
    pub shares: u64,
    pub price: u64,
    pub stop: u64,
    pub target: u64,
    /// What buying costs on top of the price.
    pub fee: u64,
    pub account: u64,
    pub cash: u64,
    /// The stock's average daily turnover.
    pub turnover: u64,
    pub open: u64,
    pub in_sector: u64,
    pub bought_today: u64,
}

#[derive(Clone, Copy)]
pub struct Caps {
    /// The most that an order may lose at its stop, as a share of the account.
    pub risk: u64,
    /// The most that an order may cost, as a share of the account.
    pub position: u64,
    /// The same, as a share of the stock's turnover.
    pub participation: u64,
    /// The smallest distance to the stop, as a share of the price.
    pub stop_floor: u64,
    pub open: u64,
    pub in_sector: u64,
    pub a_day: u64,
}

const ONE: u128 = 1_000_000_000_000;
/// The gate sizes orders in floats. An amount may pass its limit by this much, one paisa.
const PAISA: u128 = 10_000_000;
/// The same for one share's distance to the stop: three billionths of a rupee.
const HAIR: u128 = 3;

/// This part of the whole, rounded down.
//@ #[total]
//@ ensures { result ≡ whole * part / 1000000000000 }
fn share(whole: u64, part: u64) -> u128 {
    whole as u128 * part as u128 / ONE
}

//@ #[total]
//@ ensures { result ≡ order.shares * order.price }
fn value(order: Ticket) -> u128 {
    order.shares as u128 * order.price as u128
}

//@ #[total]
//@ ensures { result ≡ true → 0 < order.shares }
pub fn size(order: Ticket) -> bool {
    0 < order.shares
}

//@ #[total]
//@ ensures { result ≡ true → (0 < order.stop) × (order.stop < order.price) × (order.price < order.target) }
pub fn bracket(order: Ticket) -> bool {
    0 < order.stop && order.stop < order.price && order.price < order.target
}

//@ #[total]
//@ ensures { result ≡ true → order.price * caps.stop_floor / 1000000000000 ≤ (order.price - order.stop) + 3 }
pub fn stop_floor(order: Ticket, caps: Caps) -> bool {
    order.stop <= order.price && share(order.price, caps.stop_floor) <= (order.price - order.stop) as u128 + HAIR
}

//@ #[total]
//@ ensures { result ≡ true → order.shares * (order.price - order.stop) ≤ order.account * caps.risk / 1000000000000 + 10000000 }
pub fn risk(order: Ticket, caps: Caps) -> bool {
    order.stop <= order.price
        && order.shares as u128 * (order.price - order.stop) as u128 <= share(order.account, caps.risk) + PAISA
}

//@ #[total]
//@ ensures { result ≡ true → order.shares * order.price ≤ order.account * caps.position / 1000000000000 + 10000000 }
pub fn position(order: Ticket, caps: Caps) -> bool {
    value(order) <= share(order.account, caps.position) + PAISA
}

//@ #[total]
//@ ensures { result ≡ true → order.shares * order.price ≤ order.turnover * caps.participation / 1000000000000 + 10000000 }
pub fn liquidity(order: Ticket, caps: Caps) -> bool {
    value(order) <= share(order.turnover, caps.participation) + PAISA
}

//@ #[total]
//@ ensures { result ≡ true → order.shares * order.price + order.fee ≤ order.cash + 10000000 }
pub fn cash(order: Ticket) -> bool {
    value(order) + order.fee as u128 <= order.cash as u128 + PAISA
}

//@ #[total]
//@ ensures { result ≡ true → (order.open < caps.open) × (order.in_sector < caps.in_sector) × (order.bought_today < caps.a_day) }
pub fn counts(order: Ticket, caps: Caps) -> bool {
    order.open < caps.open && order.in_sector < caps.in_sector && order.bought_today < caps.a_day
}

/// The whole promise. An order is written only if this is true.
//@ #[total]
//@ ensures size { result ≡ true → 0 < order.shares }
//@ ensures bracket { result ≡ true → (0 < order.stop) × (order.stop < order.price) × (order.price < order.target) }
//@ ensures stop { result ≡ true → specs.AtLeast ((order.price - order.stop) + 3) order.price caps.stop_floor }
//@ ensures risk { result ≡ true → specs.Within (order.shares * (order.price - order.stop)) order.account caps.risk }
//@ ensures position { result ≡ true → specs.Within (order.shares * order.price) order.account caps.position }
//@ ensures liquidity { result ≡ true → specs.Within (order.shares * order.price) order.turnover caps.participation }
//@ ensures cash { result ≡ true → order.shares * order.price + order.fee ≤ order.cash + 10000000 }
//@ ensures counts { result ≡ true → (order.open < caps.open) × (order.in_sector < caps.in_sector) × (order.bought_today < caps.a_day) }
pub fn allowed(order: Ticket, caps: Caps) -> bool {
    size(order)
        && bracket(order)
        && stop_floor(order, caps)
        && risk(order, caps)
        && position(order, caps)
        && liquidity(order, caps)
        && cash(order)
        && counts(order, caps)
}
