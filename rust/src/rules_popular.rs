//! `popular_rules.py`: strategies popular with Indian retail traders.
use crate::indicators::{Bars, atr, below, ema, highest, hold, lowest, macd, sma};
use crate::rules_india::Position;

/// Minervini's trend template, bar by bar.
fn template(b: &Bars) -> Vec<bool> {
    let c = &b.c;
    let (s50, s150, s200) = (sma(c, 50), sma(c, 150), sma(c, 200));
    let fits = |i: usize| {
        let year = i - 251..=i;
        c[i] > s50[i]
            && s50[i] > s150[i]
            && s150[i] > s200[i]
            && s200[i] > s200[i - 21]
            && c[i] >= 1.3 * lowest(&b.l[year.clone()])
            && c[i] >= 0.75 * highest(&b.h[year])
    };
    (0..b.len()).map(|i| i >= 252 && fits(i)).collect()
}

fn volatility_contraction(b: &Bars, fits: &[bool]) -> Vec<bool> {
    let (c, h, l) = (&b.c, &b.h, &b.l);
    let (average, s50) = (sma(&b.v, 50), sma(c, 50));
    let enter = |i: usize| {
        if i < 41 || !fits[i] {
            return false;
        }
        let recent = highest(&h[i - 10..i]) - lowest(&l[i - 10..i]);
        let before = highest(&h[i - 40..i - 10]) - lowest(&l[i - 40..i - 10]);
        before > 0.0 && recent < 0.6 * before && c[i] > highest(&h[i - 20..i]) && b.v[i] >= 1.5 * average[i - 1]
    };
    hold(b.len(), 0, enter, |i, _| below(c[i], s50[i]))
}

fn stage_two(b: &Bars) -> Vec<bool> {
    let c = &b.c;
    let (s150, average) = (sma(c, 150), sma(&b.v, 50));
    let enter = |i: usize| {
        i >= 127 && s150[i] > s150[i - 21] && c[i] > s150[i] && c[i] > highest(&b.h[i - 126..i]) && b.v[i] >= 2.0 * average[i - 1]
    };
    hold(b.len(), 0, enter, |i, _| below(c[i], s150[i]))
}

/// A price level and the sessions since it last moved.
type Edge = Option<(f64, u32)>;

fn darvas(b: &Bars) -> Vec<bool> {
    let average = sma(&b.v, 20);
    let mut out = vec![false; b.len()];
    let (mut top, mut bottom): (Edge, Edge) = (None, None);
    let mut stop: Option<f64> = None; // set while a position is open
    for i in 252..b.len() {
        let (h, l, c) = (b.h[i], b.l[i], b.c[i]);
        if stop.is_some_and(|s| c < s) {
            stop = None;
        }
        // The box confirmed on earlier bars decides: a breakout is itself a new high and would erase it.
        if let (None, Some((ceiling, 3..)), Some((floor, 3..))) = (stop, top, bottom)
            && c > ceiling
            && b.v[i] > average[i - 1]
        {
            stop = Some(floor);
            (top, bottom) = (None, None);
        }
        if h >= highest(&b.h[i - 251..=i]) {
            (top, bottom) = (Some((h, 0)), None);
        } else if let Some((ceiling, age)) = top {
            let edge = if h > ceiling { (h, 0) } else { (ceiling, age + 1) };
            top = Some(edge);
            if edge.1 >= 3 {
                bottom = match bottom {
                    Some((floor, age)) if l >= floor => Some((floor, age + 1)),
                    _ => Some((l, 0)),
                };
            }
        }
        out[i] = stop.is_some();
    }
    out
}

fn elder_impulse(c: &[f64]) -> Vec<bool> {
    let (fast, slow, (_, _, bars)) = (ema(c, 13), ema(c, 65), macd(c));
    let green = |i: usize| i >= 1 && fast[i] > fast[i - 1] && bars[i] > bars[i - 1];
    let red = |i: usize| i >= 1 && fast[i] < fast[i - 1] && bars[i] < bars[i - 1];
    hold(c.len(), 0, |i| green(i) && !green(i - 1) && c[i] > slow[i], |i, _| red(i))
}

fn engulfing(b: &Bars) -> Vec<bool> {
    let (o, c, l) = (&b.o, &b.c, &b.l);
    let s200 = sma(c, 200);
    let enter = |i: usize| {
        i >= 20
            && c[i] > s200[i]
            && c[i] > o[i]
            && c[i - 1] < o[i - 1]
            && o[i] <= c[i - 1]
            && c[i] >= o[i - 1]
            && l[i - 1].min(l[i]) <= lowest(&l[i - 20..=i]) * 1.02
    };
    hold(b.len(), 0, enter, |_, held| held >= 5)
}

fn fibonacci(b: &Bars) -> Vec<bool> {
    let (o, h, l, c) = (&b.o, &b.h, &b.l, &b.c);
    let s200 = sma(c, 200);
    let enter = |i: usize| {
        if i < 61 || below(c[i], s200[i]) || c[i] == s200[i] || c[i] <= o[i] || c[i] <= c[i - 1] {
            return false;
        }
        let top = (i - 60..i).fold(i - 60, |best, k| if h[k] > h[best] { k } else { best });
        let bottom = (i - 60..=top).fold(i - 60, |best, k| if l[k] < l[best] { k } else { best });
        let (high, low) = (h[top], l[bottom]);
        if high <= low || top - bottom < 5 {
            return false;
        }
        high - 0.618 * (high - low) <= l[i] && l[i] <= (high - 0.5 * (high - low)) * 1.005
    };
    hold(b.len(), 0, enter, |i, held| held >= 15 || (i >= 60 && c[i] >= highest(&h[i - 60..i])))
}

/// Bricks as high as the first ATR: long after two rising bricks in a row.
fn renko(b: &Bars) -> Vec<bool> {
    let a = atr(b, 14);
    let mut out = vec![false; b.len()];
    let Some(first) = a.iter().position(|x| *x > 0.0) else { return out };
    let (mut level, brick) = (b.c[first], a[first]);
    let (mut last, mut before) = (false, false);
    for i in first + 1..b.len() {
        while b.c[i] >= level + brick {
            level += brick;
            (before, last) = (last, true);
        }
        while b.c[i] <= level - brick {
            level -= brick;
            (before, last) = (last, false);
        }
        out[i] = last && before;
    }
    out
}

pub fn daily(b: &Bars) -> Vec<Position> {
    let (n, o, l, c) = (b.len(), &b.o, &b.l, &b.c);
    let fits = template(b);
    let (s50, s200) = (sma(c, 50), sma(c, 200));
    let (e20, e50, e200) = (ema(c, 20), ema(c, 50), ema(c, 200));
    let pullback = |i: usize| i > 0 && e20[i] > e50[i] && e50[i] > e200[i] && l[i] <= e20[i] && e20[i] < c[i] && c[i] > o[i];
    let week = |i: usize| &c[i.saturating_sub(6)..=i];
    vec![
        (
            "pp_trend_template",
            "Minervini trend template",
            hold(n, 1, |i| fits[i] && !fits[i - 1], |i, _| !fits[i] || c[i] < s50[i]),
        ),
        ("pp_vcp_breakout", "VCP breakout (Minervini)", volatility_contraction(b, &fits)),
        ("pp_stage2", "Weinstein stage-2 breakout", stage_two(b)),
        ("pp_darvas", "Darvas box breakout", darvas(b)),
        ("pp_ema20_pullback", "EMA-20 pullback in uptrend", hold(n, 0, pullback, |i, held| held >= 10 || below(c[i], e50[i]))),
        ("pp_elder_impulse", "Elder impulse system", elder_impulse(c)),
        (
            "pp_double7",
            "Connors Double 7s",
            hold(n, 0, |i| i >= 7 && c[i] > s200[i] && c[i] <= lowest(week(i)), |i, _| c[i] >= highest(week(i))),
        ),
        ("pp_bull_engulf", "Bullish engulfing at support", engulfing(b)),
        ("pp_fib_pullback", "Fibonacci 50-61.8 % pullback", fibonacci(b)),
        ("pp_renko_trend", "Renko trend (ATR bricks)", renko(b)),
    ]
}

/// Pivot, CPR, Camarilla and Open = Low rules on 15-minute bars: one entry a session until 13:30, flat by `flat_by`.
pub fn intraday(b: &Bars, flat_by: i64) -> Vec<Position> {
    const STEP: i64 = 15;
    let mut out: [Vec<bool>; 5] = std::array::from_fn(|_| vec![false; b.len()]);
    let (mut held, mut fired) = ([false; 5], [false; 5]);
    let mut yesterday: Option<[f64; 3]> = None;
    let (mut today, mut value, mut volume) = ([0.0; 3], 0.0, 0.0);
    for i in 0..b.len() {
        let (o, h, l, c, v) = (b.o[i], b.h[i], b.l[i], b.c[i], b.v[i]);
        let first = i == 0 || b.day[i] != b.day[i - 1];
        if first {
            yesterday = (i > 0).then_some(today);
            (today, value, volume) = ([h, l, c], 0.0, 0.0);
            (held, fired) = ([false; 5], [false; 5]);
        } else {
            today = [today[0].max(h), today[1].min(l), c];
        }
        value += (h + l + c) / 3.0 * v;
        volume += v;
        let vwap = if volume == 0.0 { c } else { value / volume };
        if let Some([high, low, close]) = yesterday.filter(|_| b.minute[i] < 13 * 60 + 30) {
            let pivot = (high + low + close) / 3.0;
            let one = (high + low) / 2.0;
            let other = 2.0 * pivot - one;
            let reach = 1.1 * (high - low);
            let (support, bounce) = (2.0 * pivot - high, close - reach / 4.0);
            let signals = [
                pivot > 0.0 && (other - one).abs() / pivot < 0.0025 && c > other.max(one) && c > vwap,
                c > close + reach / 2.0,
                l <= bounce && bounce < c,
                first && o <= l * 1.0005 && c > o,
                l <= support && support < c,
            ];
            for k in (0..5).filter(|k| signals[*k]) {
                held[k] |= !fired[k];
                fired[k] = true;
            }
        }
        if b.minute[i] + 2 * STEP > flat_by {
            held = [false; 5];
        }
        for (column, position) in out.iter_mut().zip(held) {
            column[i] = position;
        }
    }
    let [cpr, h4, l3, open_low, s1] = out;
    vec![
        ("pp_cpr_breakout", "Narrow CPR breakout", cpr),
        ("pp_cam_h4", "Camarilla H4 breakout", h4),
        ("pp_cam_l3", "Camarilla L3 reversal", l3),
        ("pp_open_low", "Open = Low (first bar)", open_low),
        ("pp_pivot_s1", "Pivot S1 bounce", s1),
    ]
}
