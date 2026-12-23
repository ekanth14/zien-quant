//! Statutory and broker charges in exact decimals, as `market.charges_inr` computes them.
use serde_json::{Map, Value};

use crate::{Error, Result};

#[derive(Clone, Copy, PartialEq)]
pub enum Product {
    Delivery,
    Intraday,
}

impl Product {
    pub fn parse(code: &str) -> Result<Self> {
        match code {
            "CNC" => Ok(Self::Delivery),
            "MIS" => Ok(Self::Intraday),
            _ => Err(Error(format!("Unknown product {code}"))),
        }
    }
}

#[derive(Clone, Copy, PartialEq)]
pub enum Side {
    Buy,
    Sell,
}

/// `units` / 10^`places`. Arithmetic that would not fit panics; the caller then gets an error, never a wrong amount.
#[derive(Clone, Copy, Debug, PartialEq)]
struct Decimal {
    units: i128,
    places: u32,
}

const TOO_LONG: &str = "an amount has too many digits";

impl Decimal {
    const ZERO: Self = Self { units: 0, places: 0 };

    /// The shortest decimal that reads back as `x`, which is what Python prints.
    fn new(x: f64) -> Self {
        let text = x.to_string();
        let (whole, part) = text.split_once('.').unwrap_or((&text, ""));
        Self { units: format!("{whole}{part}").parse().expect("a finite amount"), places: part.len() as u32 }
    }

    fn at(self, places: u32) -> i128 {
        10i128.checked_pow(places - self.places).and_then(|scale| self.units.checked_mul(scale)).expect(TOO_LONG)
    }

    fn times(self, other: Self) -> Self {
        Self { units: self.units.checked_mul(other.units).expect(TOO_LONG), places: self.places + other.places }
    }

    fn plus(self, other: Self) -> Self {
        let places = self.places.max(other.places);
        Self { units: self.at(places).checked_add(other.at(places)).expect(TOO_LONG), places }
    }

    fn min(self, other: Self) -> Self {
        let places = self.places.max(other.places);
        if other.at(places) < self.at(places) { other } else { self }
    }

    fn float(self) -> f64 {
        format!("{}e-{}", self.units, self.places).parse().expect("a decimal")
    }

    /// Rounded to paise, halves up. Charges are never negative.
    fn rounded(self) -> f64 {
        let paise = if self.places <= 2 { self.at(2) } else { (self.units / 10i128.pow(self.places - 3) + 5) / 10 };
        paise as f64 / 100.0
    }
}

struct Rates {
    brokerage: Decimal,
    stt_buy: Decimal,
    stt_sell: Decimal,
    stamp: Decimal,
}

pub struct Fees {
    delivery: Rates,
    intraday: Rates,
    brokerage_cap: Decimal,
    exchange: Decimal,
    sebi: Decimal,
    ipft: Decimal,
    dp: Decimal,
    gst: Decimal,
}

impl Fees {
    pub fn parse(cfg: &Value) -> Result<Self> {
        let rate = |v: &Value, key: &str| v[key].as_f64().map(Decimal::new).ok_or_else(|| Error(format!("Fees have no {key}")));
        let rates = |v: &Value| -> Result<Rates> {
            Ok(Rates {
                brokerage: rate(v, "brokerage")?,
                stt_buy: rate(v, "stt_buy")?,
                stt_sell: rate(v, "stt_sell")?,
                stamp: rate(v, "stamp")?,
            })
        };
        Ok(Self {
            delivery: rates(&cfg["CNC"])?,
            intraday: rates(&cfg["MIS"])?,
            brokerage_cap: rate(cfg, "brokerage_cap")?,
            exchange: rate(cfg, "exchange")?,
            sebi: rate(cfg, "sebi")?,
            ipft: rate(cfg, "ipft")?,
            dp: rate(cfg, "dp")?,
            gst: rate(cfg, "gst")?,
        })
    }

    /// Brokerage, STT, exchange, SEBI, IPFT, stamp, DP charge and GST, in this order.
    fn parts(&self, product: Product, side: Side, price: f64, quantity: i64, dp_due: bool) -> [Decimal; 8] {
        let rates = if product == Product::Delivery { &self.delivery } else { &self.intraday };
        let value = Decimal::new(price).times(Decimal { units: quantity.into(), places: 0 });
        let (stt, stamp) = match side {
            Side::Buy => (rates.stt_buy, value.times(rates.stamp)),
            Side::Sell => (rates.stt_sell, Decimal::ZERO),
        };
        let dp = if dp_due && side == Side::Sell && product == Product::Delivery { self.dp } else { Decimal::ZERO };
        let brokerage = value.times(rates.brokerage).min(self.brokerage_cap);
        let (exchange, sebi, ipft) = (value.times(self.exchange), value.times(self.sebi), value.times(self.ipft));
        let gst = brokerage.plus(exchange).plus(sebi).plus(ipft).plus(dp).times(self.gst);
        [brokerage, value.times(stt), exchange, sebi, ipft, stamp, dp, gst]
    }

    /// Everything one fill costs, in rupees. A sale from delivery includes the DP charge.
    pub fn total(&self, product: Product, side: Side, price: f64, quantity: i64) -> f64 {
        self.parts(product, side, price, quantity, true).into_iter().fold(Decimal::ZERO, Decimal::plus).rounded()
    }

    /// `charges_inr`: each charge and the total. The DP charge is due once a day for each stock sold.
    pub fn charges(&self, product: Product, side: Side, price: f64, quantity: i64, dp_due: bool) -> Result<Map<String, Value>> {
        if quantity < 1 || !price.is_finite() || price <= 0.0 {
            return Err(Error("A positive price and whole-share quantity are required".into()));
        }
        let parts = self.parts(product, side, price, quantity, dp_due);
        let total = parts.into_iter().fold(Decimal::ZERO, Decimal::plus).rounded();
        let names = ["brokerage", "stt", "exchange", "sebi", "ipft", "stamp", "dp", "gst"];
        let named = names.into_iter().zip(parts.map(Decimal::float)).chain([("total", total)]);
        Ok(named.map(|(name, amount)| (name.into(), amount.into())).collect())
    }
}

#[cfg(test)]
pub fn sample() -> Fees {
    Fees::parse(&serde_json::json!({
        "CNC": {"brokerage": 0.003, "stt_buy": 0.001, "stt_sell": 0.001, "stamp": 0.00015},
        "MIS": {"brokerage": 0.0003, "stt_buy": 0, "stt_sell": 0.00025, "stamp": 0.00003},
        "brokerage_cap": 20, "dp": 12.5, "exchange": 0.000030699, "sebi": 0.000001, "ipft": 1e-9, "gst": 0.18
    }))
    .unwrap()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn decimals_are_exact() {
        assert_eq!(Decimal::new(0.000030699), Decimal { units: 30699, places: 9 });
        assert_eq!(Decimal::new(1e-9), Decimal { units: 1, places: 9 });
        assert_eq!(Decimal::new(0.1).plus(Decimal::new(0.2)), Decimal::new(0.3));
        let rounded = |units, places| Decimal { units, places }.rounded();
        assert_eq!([rounded(1005, 3), rounded(10049, 4), rounded(7, 0), rounded(25, 1)], [1.01, 1.0, 7.0, 2.5]);
    }

    #[test]
    fn charges() {
        // 100 shares at Rs 1,000: brokerage 20, STT 100, exchange 3.0699, SEBI 0.1, IPFT 0.0001, stamp 15 / DP 12.5, GST 18%.
        let fees = sample();
        assert_eq!(fees.total(Product::Delivery, Side::Buy, 1000.0, 100), 142.34);
        assert_eq!(fees.total(Product::Delivery, Side::Sell, 1000.0, 100), 142.09);
        assert_eq!(fees.total(Product::Intraday, Side::Buy, 1000.0, 100), 30.34);
        let sale = |dp_due| fees.charges(Product::Delivery, Side::Sell, 1000.0, 100, dp_due).unwrap();
        assert_eq!((sale(true)["total"].as_f64(), sale(true)["dp"].as_f64()), (Some(142.09), Some(12.5)));
        assert_eq!((sale(false)["total"].as_f64(), sale(false)["exchange"].as_f64()), (Some(127.34), Some(3.0699)));
        assert!(fees.charges(Product::Delivery, Side::Buy, 100.0, 0, true).is_err());
    }

    #[test]
    #[should_panic(expected = "a finite amount")]
    fn a_price_that_is_not_a_number_is_refused() {
        sample().total(Product::Delivery, Side::Buy, f64::NAN, 1);
    }
}
