//! The profit-and-loss report of the paper ledger, with the estimated tax by financial year.
use rusqlite::Connection;
use serde_json::{Value, json};
use std::collections::BTreeMap;

use crate::clock::{month_length, parse_day, year_month_day};
use crate::ledger::{Account, Fields, get, parse, records, texts};
use crate::listing::Row;
use crate::python::Num;
use crate::{Error, Result};

fn add(row: &mut Row, key: &str, x: f64) {
    let total = row.get(key).and_then(Value::as_f64).unwrap_or(0.0) + x;
    row.insert(key.into(), total.into());
}

/// Before cess and surcharge. A gain is long-term when the shares were sold after the first anniversary of the purchase.
fn tax_years(trades: &[Fields], rates: &Value) -> Result<Row> {
    let mut years = Row::new();
    for t in trades {
        let date = |key: &str| parse_day(t.text(key)?.get(..10).unwrap_or_default());
        let (opened, closed) = (date("opened")?, date("closed")?);
        let ((year, month, day), (closed_year, closed_month, _)) = (year_month_day(opened), year_month_day(closed));
        let anniversary = parse_day(&format!("{:04}-{month:02}-{:02}", year + 1, day.min(month_length(year + 1, month))))?;
        let kind = match t.text("product")?.as_str() {
            "MIS" => "business",
            _ if closed > anniversary => "long",
            _ => "short",
        };
        let financial_year = (closed_year - i64::from(closed_month < 4)).to_string();
        let buckets = years.entry(financial_year).or_insert_with(|| json!({"short": 0.0, "long": 0.0, "business": 0.0}));
        add(buckets.as_object_mut().ok_or_else(|| Error("No tax year".into()))?, kind, t.num("net")?.f());
    }
    let rate = |key: &str| Num::of(&rates[key]).map(Num::f);
    for buckets in years.values_mut() {
        let taxed = |key: &str, free: f64| (buckets[key].as_f64().unwrap_or(0.0) - free).max(0.0);
        let estimate = taxed("short", 0.0) * rate("stcg")? + taxed("long", rate("ltcg_exemption")?) * rate("ltcg")?;
        buckets["estimate"] = estimate.into();
    }
    Ok(years)
}

/// How often each event was journalled and each veto was given.
fn events(db: &Connection) -> Result<(BTreeMap<String, i64>, Row)> {
    let (mut kinds, mut decisions) = (BTreeMap::new(), Row::new());
    let mut query = db.prepare("SELECT kind,CASE kind WHEN 'RiskDecision' THEN detail END FROM events")?;
    let mut rows = query.query([])?;
    // Most decisions read the same, so each text is unpacked once. Both maps keep the order of first appearance.
    let count = |counts: &mut Row, key: &str, n: i64| match counts.get_mut(key) {
        Some(seen) => *seen = (seen.as_i64().unwrap_or(0) + n).into(),
        None => drop(counts.insert(key.into(), n.into())),
    };
    while let Some(row) = rows.next()? {
        let kind = row.get_ref(0)?.as_str()?;
        match kinds.get_mut(kind) {
            Some(n) => *n += 1,
            None => drop(kinds.insert(kind.to_owned(), 1)),
        }
        if let Some(detail) = row.get_ref(1)?.as_str_or_null()? {
            count(&mut decisions, detail, 1);
        }
    }
    let mut vetoes = Row::new();
    for (detail, n) in &decisions {
        for veto in get(&parse(detail)?, "vetoes")?.as_array().into_iter().flatten().filter_map(Value::as_str) {
            count(&mut vetoes, veto, n.as_i64().unwrap_or(0));
        }
    }
    Ok((kinds, vetoes))
}

/// The report as JSON text. Trades and fills are passed on as they were written.
pub fn report(db: &Connection, start: Num, tax: &Value) -> Result<String> {
    let Account { positions, closed, realised, cash, nav } = Account::read(db, start)?;
    let fills = texts(db, "fills")?;
    let equity = records(db, "SELECT * FROM equity ORDER BY day", [])?;
    let (funnel, vetoes) = events(db)?;
    let trades = closed.iter().map(|t| Fields::of(&t.entry)).collect::<Result<Vec<_>>>()?;
    let nets: Vec<Num> = closed.iter().map(|t| t.net).collect();
    let mut by = Row::new();
    for field in ["symbol", "reason", "tier"] {
        let mut groups = Row::new();
        for (t, net) in trades.iter().zip(&nets) {
            add(&mut groups, &t.text(field)?, net.f());
        }
        by.insert(field.into(), groups.into());
    }
    let wins: Vec<Num> = nets.iter().copied().filter(|n| n.f() > 0.0).collect();
    let losses: Vec<Num> = nets.iter().filter(|n| n.f() <= 0.0).map(|n| *n * Num::Int(-1)).collect();
    let (won, lost) = (wins.len(), losses.len());
    let (gained, given) = (Num::sum(wins).f(), Num::sum(losses).f());
    let break_even = (won > 0 && given != 0.0).then(|| {
        let (win, loss) = (gained / won as f64, given / lost as f64);
        loss / (win + loss)
    });
    let total = |fill: &String| Fields::of(Fields::of(fill)?.raw("charges")?)?.num("total");
    let charges = Num::sum(fills.iter().map(total).collect::<Result<Vec<_>>>()?);
    let win_rate = (!trades.is_empty()).then(|| won as f64 / trades.len() as f64);
    let account = json!({"nav": nav.json(), "cash": cash.json(), "net": (nav - start).json(), "realised": realised.json(),
                         "positions": positions});
    let summary = json!({"charges": charges.json(), "tax_years": tax_years(&trades, tax)?, "by": by, "funnel": funnel,
                         "vetoes": vetoes, "break_even": break_even, "equity": equity, "win_rate": win_rate});
    let (account, summary) = (account.to_string(), summary.to_string());
    let trades = closed.iter().map(|t| t.entry.as_str()).collect::<Vec<_>>().join(",");
    let (account, summary) = (&account[..account.len() - 1], &summary[1..]);
    Ok(format!("{account},\"trades\":[{trades}],\"fills\":[{}],{summary}", fills.join(",")))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_year_and_a_day_makes_a_gain_long_term() {
        let trade = |opened: &str, closed: &str, product: &str, net: f64| {
            let row = json!({"opened": format!("{opened}T10:00:00+05:30"), "closed": format!("{closed}T10:00:00+05:30"),
                             "product": product, "net": net});
            row.to_string()
        };
        let rates = json!({"stcg": 0.2, "ltcg": 0.125, "ltcg_exemption": 125_000});
        let trades = [
            trade("2025-12-01", "2026-12-01", "CNC", 1000.0), // the anniversary itself
            trade("2025-12-01", "2026-12-02", "CNC", 325_000.0),
            trade("2024-02-29", "2025-02-28", "CNC", -50.0), // a leap day's anniversary is 28 February
            trade("2026-03-31", "2026-03-31", "MIS", 7.0),
        ];
        let trades: Vec<Fields> = trades.iter().map(|t| Fields::of(t).unwrap()).collect();
        let years = tax_years(&trades, &rates).unwrap();
        assert_eq!(years["2026"], json!({"short": 1000.0, "long": 325_000.0, "business": 0.0, "estimate": 25_200.0}));
        assert_eq!(years["2024"], json!({"short": -50.0, "long": 0.0, "business": 0.0, "estimate": 0.0}));
        assert_eq!(years["2025"]["business"], 7.0);
    }
}
