//! The Swing Lab's indicators and its 23 daily rules (`swing_lab.py`). A rule looks at one closed bar and gives the
//! stop for a purchase at the next open.
use crate::indicators::{Bars, highest, lowest};
use crate::series::{ewm_span, ewm_wilder, rolling_max, rolling_mean, rolling_min, rolling_std, shift};

/// Whether NIFTY closed above its 200-day average, and its 63-session return in percent, by session.
pub struct Regime {
    pub days: Vec<i64>,
    pub up: Vec<bool>,
    pub roc63: Vec<f64>,
}

impl Regime {
    pub fn new(nifty: &Bars) -> Self {
        let average = rolling_mean(&nifty.c, 200);
        Self {
            up: nifty.c.iter().zip(&average).map(|(c, a)| c > a).collect(),
            roc63: change(&nifty.c, 63),
            days: nifty.day.clone(),
        }
    }

    /// The last session on or before `day`.
    fn at(&self, day: i64) -> Option<usize> {
        self.days.partition_point(|d| *d <= day).checked_sub(1)
    }
}

/// Percent change over `n` sessions.
fn change(v: &[f64], n: usize) -> Vec<f64> {
    v.iter().zip(shift(v, n)).map(|(x, before)| (x / before - 1.0) * 100.0).collect()
}

fn map2(a: &[f64], b: &[f64], f: impl Fn(f64, f64) -> f64) -> Vec<f64> {
    a.iter().zip(b).map(|(x, y)| f(*x, *y)).collect()
}

/// Value `k` bars before `i`; NaN before the first bar.
fn back(v: &[f64], i: usize, k: usize) -> f64 {
    if i >= k { v[i - k] } else { f64::NAN }
}

pub struct Features<'a> {
    pub b: &'a Bars,
    pub atr: Vec<f64>,
    pub sma5: Vec<f64>,
    sma20: Vec<f64>,
    sma50: Vec<f64>,
    sma200: Vec<f64>,
    ema10: Vec<f64>,
    pub ema20: Vec<f64>,
    rsi2: Vec<f64>,
    band: Vec<f64>,
    band_width: Vec<f64>,
    narrowest: Vec<f64>,
    /// Highest high of the 10, 20, 55 and 252 sessions before each bar.
    high10: Vec<f64>,
    high20: Vec<f64>,
    high55: Vec<f64>,
    pub high252: Vec<f64>,
    pub volume: Vec<f64>,
    macd: Vec<f64>,
    macd_signal: Vec<f64>,
    supertrend: Vec<(bool, f64)>,
    adx: Vec<f64>,
    plus: Vec<f64>,
    minus: Vec<f64>,
    pub move_pct: Vec<f64>,
    pub market_up: Vec<bool>,
    /// 63-session return above NIFTY's.
    pub strength: Vec<f64>,
}

/// Direction (up or not) and active band of a Supertrend.
fn supertrend(b: &Bars, atr: &[f64]) -> Vec<(bool, f64)> {
    let mut out = Vec::with_capacity(b.len());
    let (mut up, mut low, mut high) = (true, 0.0, 0.0);
    for (i, range) in atr.iter().enumerate() {
        let mid = (b.h[i] + b.l[i]) / 2.0;
        let (mut below, mut above) = (mid - 3.0 * range, mid + 3.0 * range);
        if i == 0 {
            out.push((true, f64::NAN));
        } else {
            if b.c[i - 1] >= low {
                below = below.max(low);
            }
            if b.c[i - 1] <= high {
                above = above.min(high);
            }
            up = b.c[i] > high || (b.c[i] >= low && up);
            out.push((up, if up { below } else { above }));
        }
        (low, high) = (below, above);
    }
    out
}

impl<'a> Features<'a> {
    pub fn new(b: &'a Bars, regime: &Regime) -> Self {
        let (n, h, l, c) = (b.len(), &b.h, &b.l, &b.c);
        let before = |i: usize| if i > 0 { c[i - 1] } else { c[0] };
        let each = |f: &dyn Fn(usize) -> f64| (0..n).map(f).collect::<Vec<f64>>();
        let range = each(&|i| (h[i] - l[i]).max((h[i] - before(i)).abs()).max((l[i] - before(i)).abs()));
        let atr = ewm_wilder(&range, 14.0);
        let gain = ewm_wilder(&each(&|i| (c[i] - before(i)).max(0.0)), 2.0);
        let loss = ewm_wilder(&each(&|i| (before(i) - c[i]).max(0.0)), 2.0);
        let sma20 = rolling_mean(c, 20);
        let sd = rolling_std(c, 20);
        let band_width = map2(&sd, &sma20, |s, m| 4.0 * s / m);
        let macd = map2(&ewm_span(c, 12.0), &ewm_span(c, 26.0), |a, b| a - b);
        let rise = |i: usize| if i > 0 { h[i] - h[i - 1] } else { 0.0 };
        let fall = |i: usize| if i > 0 { l[i - 1] - l[i] } else { 0.0 };
        let share = |moves: Vec<f64>| map2(&ewm_wilder(&moves, 14.0), &atr, |m, a| 100.0 * m / a.max(1e-12));
        let plus = share(each(&|i| if rise(i) > fall(i) && rise(i) > 0.0 { rise(i) } else { 0.0 }));
        let minus = share(each(&|i| if fall(i) > rise(i) && fall(i) > 0.0 { fall(i) } else { 0.0 }));
        let prior_high = |k: usize| shift(&rolling_max(h, k), 1);
        let at: Vec<Option<usize>> = b.day.iter().map(|d| regime.at(*d)).collect();
        let index = |i: usize| at[i].map_or(f64::NAN, |k| regime.roc63[k]);
        let roc63 = change(c, 63);
        Self {
            sma5: rolling_mean(c, 5),
            sma50: rolling_mean(c, 50),
            sma200: rolling_mean(c, 200),
            ema10: ewm_span(c, 10.0),
            ema20: ewm_span(c, 20.0),
            rsi2: map2(&gain, &loss, |g, l| 100.0 - 100.0 / (1.0 + g / l.max(1e-12))),
            band: sd.iter().map(|s| 2.0 * s).collect(),
            narrowest: rolling_min(&band_width, 120),
            high10: prior_high(10),
            high20: prior_high(20),
            high55: prior_high(55),
            high252: prior_high(252),
            volume: shift(&rolling_mean(&b.v, 50), 1),
            macd_signal: ewm_span(&macd, 9.0),
            supertrend: supertrend(b, &ewm_wilder(&range, 10.0)),
            adx: ewm_wilder(&map2(&plus, &minus, |p, m| 100.0 * (p - m).abs() / (p + m).max(1e-12)), 14.0),
            move_pct: change(c, 1),
            market_up: at.iter().map(|k| k.is_some_and(|k| regime.up[k])).collect(),
            strength: each(&|i| roc63[i] - index(i)),
            b,
            atr,
            sma20,
            band_width,
            macd,
            plus,
            minus,
        }
    }

    pub fn uptrend(&self, i: usize) -> bool {
        self.b.c[i] > self.sma200[i] && self.sma50[i] > self.sma200[i] && self.ema20[i] > self.sma50[i]
    }

    /// `a` crosses above `b` on this bar.
    fn crosses(a: &[f64], b: &[f64], i: usize) -> bool {
        a[i] > b[i] && back(a, i, 1) <= back(b, i, 1)
    }

    fn green(&self, i: usize) -> bool {
        self.b.c[i] > self.b.o[i]
    }

    fn narrow_range(&self, i: usize) -> bool {
        let range = |k: usize| self.b.h[k] - self.b.l[k];
        i >= 6 && range(i) <= (i - 6..=i).map(range).fold(f64::MAX, f64::min)
    }
}

pub struct Rule {
    pub name: &'static str,
    /// Mean reversion: may also leave above the 5-day average.
    pub reverts: bool,
    /// The signal, and the stop that goes with it.
    pub check: fn(&Features, usize) -> (bool, f64),
}

pub const CANDIDATE_RULE: &str = "VCP tightening break";

const fn trend(name: &'static str, check: fn(&Features, usize) -> (bool, f64)) -> Rule {
    Rule { name, reverts: false, check }
}

const fn reversion(name: &'static str, check: fn(&Features, usize) -> (bool, f64)) -> Rule {
    Rule { name, reverts: true, check }
}

/// Rules are only asked about bars from `swing::START` on, so 20 bars back always exist.
pub const RULES: [Rule; 23] = [
    trend("20-day breakout", |f, i| (f.b.c[i] > f.high20[i] && f.uptrend(i), f.b.c[i] - 2.0 * f.atr[i])),
    trend("55-day breakout (Turtle)", |f, i| (f.b.c[i] > f.high55[i] && f.uptrend(i), f.b.c[i] - 2.5 * f.atr[i])),
    trend("52-week high + volume", |f, i| (f.b.c[i] > f.high252[i] && f.b.v[i] > 1.5 * f.volume[i], f.b.c[i] - 2.5 * f.atr[i])),
    trend("Pullback to 20 EMA", |f, i| {
        let touch = f.b.l[i] <= f.ema20[i] && f.b.c[i] > f.ema20[i] && f.green(i);
        (touch && f.uptrend(i), f.b.l[i].min(f.b.l[i - 1]) - 0.5 * f.atr[i])
    }),
    trend("Pullback to 50 SMA", |f, i| {
        let touch = f.b.l[i] <= f.sma50[i] * 1.01 && f.b.c[i] > f.sma50[i] && f.green(i);
        (touch && f.b.c[i] > f.sma200[i] && f.sma50[i] > f.sma200[i], f.b.l[i] - 0.5 * f.atr[i])
    }),
    reversion("RSI(2) dip", |f, i| (f.rsi2[i] < 10.0 && f.b.c[i] > f.sma200[i], f.b.c[i] - 2.5 * f.atr[i])),
    reversion("3 down days in uptrend", |f, i| {
        let c = &f.b.c;
        (c[i] < c[i - 1] && c[i - 1] < c[i - 2] && c[i - 2] < c[i - 3] && f.uptrend(i), c[i] - 2.5 * f.atr[i])
    }),
    reversion("Close under lower Bollinger", |f, i| {
        (f.b.c[i] < f.sma20[i] - f.band[i] && f.b.c[i] > f.sma200[i], f.b.c[i] - 2.5 * f.atr[i])
    }),
    trend("Volatility squeeze break", |f, i| {
        let tight = f.band_width[i - 1] <= f.narrowest[i - 1] * 1.1;
        (tight && f.b.c[i] > f.sma20[i] + f.band[i] && f.b.c[i] > f.sma200[i], f.sma20[i] - 0.5 * f.atr[i])
    }),
    trend("NR7 breakout", |f, i| {
        (f.narrow_range(i - 1) && f.b.c[i] > f.b.h[i - 1] && f.uptrend(i), f.b.l[i - 1] - 0.3 * f.atr[i])
    }),
    trend("Inside-day breakout", |f, i| {
        let inside = f.b.h[i - 1] < f.b.h[i - 2] && f.b.l[i - 1] > f.b.l[i - 2];
        (inside && f.b.c[i] > f.b.h[i - 2] && f.uptrend(i), f.b.l[i - 1] - 0.3 * f.atr[i])
    }),
    trend("Bull flag", |f, i| {
        let c = &f.b.c;
        let pole = (c[i - 5] / c[i - 15] - 1.0) * 100.0;
        let (top, bottom) = (highest(&f.b.h[i - 5..i]), lowest(&f.b.l[i - 5..i]));
        (pole > 12.0 && top - bottom < 2.0 * f.atr[i] && c[i] > top && c[i] > f.sma50[i], bottom - 0.3 * f.atr[i])
    }),
    trend("EMA20 / SMA50 cross", |f, i| {
        (Features::crosses(&f.ema20, &f.sma50, i) && f.b.c[i] > f.sma200[i], f.b.c[i] - 2.5 * f.atr[i])
    }),
    trend("Golden cross", |f, i| (Features::crosses(&f.sma50, &f.sma200, i), f.b.c[i] - 3.0 * f.atr[i])),
    trend("MACD cross above 0", |f, i| {
        (Features::crosses(&f.macd, &f.macd_signal, i) && f.macd[i] > 0.0 && f.uptrend(i), f.b.c[i] - 2.5 * f.atr[i])
    }),
    trend("Supertrend flip", |f, i| {
        let (up, band) = f.supertrend[i];
        (up && !f.supertrend[i - 1].0 && f.b.c[i] > f.sma200[i], band)
    }),
    trend("ADX trend dip-buy", |f, i| {
        let strong = f.adx[i] > 25.0 && f.plus[i] > f.minus[i];
        let stop = lowest(&f.b.l[i - 9..=i]) - 0.3 * f.atr[i];
        (strong && Features::crosses(&f.b.c, &f.ema10, i) && f.uptrend(i), stop)
    }),
    trend("Bullish engulfing at EMA", |f, i| {
        let (o, c) = (&f.b.o, &f.b.c);
        let engulfs = f.green(i) && c[i - 1] < o[i - 1] && c[i] >= o[i - 1] && o[i] <= c[i - 1];
        (engulfs && f.b.l[i] <= f.ema20[i] * 1.01 && f.uptrend(i), f.b.l[i].min(f.b.l[i - 1]) - 0.3 * f.atr[i])
    }),
    trend("Hammer at MA", |f, i| {
        let (o, h, l, c) = (f.b.o[i], f.b.h[i], f.b.l[i], f.b.c[i]);
        let hammer = o.min(c) - l >= 2.0 * (c - o).abs() && h - o.max(c) <= 0.3 * (h - l).max(1e-9);
        (hammer && (l <= f.sma50[i] * 1.01 || l <= f.ema20[i]) && f.uptrend(i), l - 0.3 * f.atr[i])
    }),
    trend("Pocket pivot", |f, i| {
        let (c, v) = (&f.b.c, &f.b.v);
        let sold = (i - 10..i).map(|k| if c[k] < c[k - 1] { v[k] } else { 0.0 }).fold(0.0, f64::max);
        let ok = c[i] > c[i - 1] && v[i] > sold && c[i] > f.ema10[i] && f.uptrend(i) && f.b.l[i] <= f.sma50[i] * 1.05;
        (ok, c[i] - 2.0 * f.atr[i])
    }),
    trend("Gap and go", |f, i| {
        let gap = (f.b.o[i] / f.b.c[i - 1] - 1.0) * 100.0;
        let ok = gap > 3.0 && f.b.v[i] > 2.5 * f.volume[i] && f.green(i) && f.b.c[i] > f.sma50[i];
        (ok, f.b.l[i] - 0.3 * f.atr[i])
    }),
    trend(CANDIDATE_RULE, |f, i| {
        let (c, top, bottom) = (f.b.c[i], f.high10[i], lowest(&f.b.l[i - 10..i]));
        let tight = top - bottom < 3.6 * f.atr[i];
        let ok = tight && c >= 0.92 * f.high252[i] && c > top && f.uptrend(i) && f.b.v[i] > 1.3 * f.volume[i];
        (ok, bottom - 0.3 * f.atr[i])
    }),
    trend("RS leader dip-buy", |f, i| {
        let stop = lowest(&f.b.l[i - 9..=i]) - 0.3 * f.atr[i];
        (Features::crosses(&f.b.c, &f.ema10, i) && f.strength[i] > 15.0 && f.uptrend(i), stop)
    }),
];
