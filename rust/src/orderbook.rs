//! Paper fills from the order book a broker shows (`orderbook.py`).
use serde_json::Value;

use crate::{Error, Result};

/// A buy goes at most this far above the best price.
pub const SLIP: f64 = 0.002;

/// One side of the book, best price first: (price, shares).
pub type Levels = Vec<(f64, i64)>;

/// `[[price, shares], ...]`; nothing for a book without that side.
pub fn levels(side: Option<&Value>) -> Result<Levels> {
    let level = |x: &Value| Some((x[0].as_f64()?, x[1].as_i64()?));
    let rows = side.and_then(Value::as_array).into_iter().flatten();
    rows.map(|x| level(x).ok_or_else(|| Error("Unreadable order book".into()))).collect()
}

/// The shares traded and their average price, taking no more than each level shows and nothing priced above `limit`.
pub fn walk(levels: &[(f64, i64)], shares: i64, limit: f64) -> Option<(i64, f64)> {
    let (mut left, mut value) = (shares, 0.0);
    for &(price, size) in levels {
        if left <= 0 || price > limit {
            break;
        }
        let take = left.min(size);
        if take == shares {
            return Some((shares, price)); // one level has it all: exactly its price
        }
        value += take as f64 * price;
        left -= take;
    }
    let done = shares - left;
    (done > 0).then(|| (done, value / done as f64))
}

/// The average price of selling everything now. What the book cannot take goes at its lowest bid.
pub fn sale(bids: &[(f64, i64)], shares: i64) -> Option<f64> {
    let lowest = bids.last()?.0;
    let (done, average) = walk(bids, shares, f64::INFINITY).unwrap_or((0, 0.0));
    Some(if done == shares { average } else { (done as f64 * average + (shares - done) as f64 * lowest) / shares as f64 })
}

#[cfg(test)]
mod tests {
    use super::*;

    const ASKS: [(f64, i64); 3] = [(100.0, 10), (100.1, 20), (101.0, 500)];

    #[test]
    fn takes_what_is_shown_level_by_level() {
        assert_eq!(walk(&ASKS, 10, f64::INFINITY), Some((10, 100.0)));
        assert_eq!(walk(&ASKS, 20, f64::INFINITY), Some((20, (1000.0 + 10.0 * 100.1) / 20.0)));
        assert_eq!(walk(&ASKS, 400, 100.2).map(|x| x.0), Some(30)); // the third level is too dear
        assert_eq!(walk(&ASKS, 5, 99.0), None);
        assert_eq!(walk(&[], 5, 99.0), None);
    }

    #[test]
    fn a_sale_never_gets_more_than_the_bids() {
        let bids = [(99.0, 10), (98.0, 10)];
        assert_eq!(sale(&bids, 10), Some(99.0));
        assert_eq!(sale(&bids, 40), Some((20.0 * 98.5 + 20.0 * 98.0) / 40.0));
        assert_eq!(sale(&[], 40), None);
    }
}
