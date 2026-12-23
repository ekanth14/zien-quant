//! The paper bots' own wallets (`paperbots.py`): a weekly purchase plan and a price grid.
use rusqlite::{Connection, params};
use serde_json::{Value, json};

use crate::ledger::{Book, Step, active, controls, get, num, parse, records, refuse, text};
use crate::listing::Row;
use crate::money::{Product, Side};
use crate::python::{Num, dumps, truthy};
use crate::{Error, Result};

fn list<'a>(wallet: &'a mut Row, key: &str) -> Result<&'a mut Vec<Value>> {
    wallet.get_mut(key).and_then(Value::as_array_mut).ok_or_else(|| Error(format!("The wallet has no {key}")))
}

fn lots(wallet: &Row) -> Result<Vec<Row>> {
    let lots = get(wallet, "lots")?.as_array().ok_or_else(|| Error("The wallet has no lots".into()))?;
    lots.iter().map(|lot| crate::ledger::object(lot).cloned()).collect()
}

pub fn create(book: &Book, body: &Row) -> Step<i64> {
    let (kind, budget, step) = (text(body, "kind")?, num(body, "budget")?, num(body, "step")?);
    let most = book.start()?.f();
    let sound = ["SIP", "GRID"].contains(&kind) && (1000.0..=most).contains(&budget.f()) && (0.002..=0.15).contains(&step.f());
    if !sound {
        return refuse("Invalid bot type, capital or grid spacing");
    }
    if kind == "GRID" && !truthy(body.get("liquid")) {
        return refuse("Grid requires verified liquid daily turnover");
    }
    if truthy(controls(book.db)?.get("halted")) {
        return refuse("Halt engaged");
    }
    book.db.execute_batch(
        "CREATE TABLE IF NOT EXISTS bot_wallets (
        id INTEGER PRIMARY KEY REFERENCES robots(id), data TEXT NOT NULL)",
    )?;
    let row = params![text(body, "symbol")?, kind, budget.f(), step.f(), book.now.iso()];
    book.db.execute("INSERT INTO robots(symbol,kind,budget,step,created) VALUES(?,?,?,?,?)", row)?;
    let id = book.db.last_insert_rowid();
    let wallet = json!({"cash": budget.json(), "lots": [], "fills": [], "mark": null, "first": null, "week": "", "day": "",
                        "last_stamp": 0});
    book.db.execute("INSERT INTO bot_wallets VALUES(?,?)", params![id, dumps(&wallet)])?;
    Ok(id)
}

pub fn snapshot(db: &Connection) -> Result<Vec<Row>> {
    let made = "SELECT 1 AS yes FROM sqlite_master WHERE type='table' AND name='bot_wallets'";
    if records(db, made, [])?.is_empty() {
        return Ok(Vec::new());
    }
    let mut out = Vec::new();
    for mut row in records(db, "SELECT r.*,w.data FROM robots r JOIN bot_wallets w ON w.id=r.id", [])? {
        let wallet = parse(row.shift_remove("data").as_ref().and_then(Value::as_str).unwrap_or_default())?;
        let (budget, lots) = (num(&row, "budget")?, lots(&wallet)?);
        let sum = |key: &str| -> Result<Num> { Ok(Num::sum(lots.iter().map(|l| num(l, key)).collect::<Result<Vec<_>>>()?)) };
        let shares = sum("qty")?;
        let price = |key: &str| wallet.get(key).filter(|v| truthy(Some(v))).map(Num::of).transpose();
        let (mark, first) = (price("mark")?, price("first")?);
        let equity = num(&wallet, "cash")? + shares * mark.unwrap_or(Num::Int(0));
        let net = equity - budget;
        let held = first.map(|first| budget.f() * (mark.map_or(0.0, Num::f) / first.f() - 1.0));
        let fills = get(&wallet, "fills")?.as_array().map_or(0, Vec::len);
        let quoted = get(&wallet, "last_stamp")?;
        let summary = [
            ("invested", sum("cost")?.json()),
            ("qty", shares.json()),
            ("equity", equity.json()),
            ("net", net.json()),
            ("vs_hold", held.map(|h| net.f() - h).into()),
            ("fills", fills.into()),
            ("last_quote", if truthy(Some(quoted)) { quoted.clone() } else { Value::Null }),
        ];
        row.extend(summary.map(|(key, value)| (key.to_owned(), value)));
        out.push(row);
    }
    Ok(out)
}

/// Shows one bot a price: it may sell grid lots that reached their step, and buy once a week or a step lower.
pub fn advance(book: &Book, id: &Value, price: Num, stamp: Num) -> Result<()> {
    let age = book.now.unix() - stamp.f();
    if price.f() <= 0.0 || !(0.0..=30.0).contains(&age) || !book.market_open() || !active(&controls(book.db)?) {
        return Ok(());
    }
    let id = id.as_i64().ok_or_else(|| Error("Request has no bot".into()))?;
    let robot = records(book.db, "SELECT r.*,w.data FROM robots r JOIN bot_wallets w ON w.id=r.id WHERE r.id=?", [id])?;
    let robot = robot.first().ok_or_else(|| Error(format!("No bot {id}")))?;
    let mut w = parse(text(robot, "data")?)?;
    if stamp.f() <= num(&w, "last_stamp")?.f() {
        return Ok(());
    }
    let (today, week) = (book.today(), book.now.week());
    let (budget, step) = (num(robot, "budget")?.f(), num(robot, "step")?.f());
    w.insert("mark".into(), price.json());
    if !truthy(w.get("first")) {
        w.insert("first".into(), price.json());
    }
    w.insert("last_stamp".into(), stamp.json());
    let grid = text(robot, "kind")? == "GRID";
    let before = lots(&w)?;
    let paid = before.iter().map(|l| Ok(num(l, "price")?.f())).collect::<Result<Vec<f64>>>()?;
    let lowest = paid.into_iter().reduce(f64::min).unwrap_or(price.f());
    if grid {
        for lot in before {
            if price.f() < num(&lot, "price")?.f() * (1.0 + step) || text(&lot, "day")? == today {
                continue;
            }
            let quantity = num(&lot, "qty")?;
            let due = text(&w, "day")? != today;
            let sale = book.fees.charges(Product::Delivery, Side::Sell, price.f(), quantity.f() as i64, due)?;
            let charge = num(&sale, "total")?;
            let cash = num(&w, "cash")? + (price * quantity - charge);
            w.insert("cash".into(), cash.json());
            list(&mut w, "fills")?.push(json!([stamp.json(), "SELL", price.json(), quantity.json(), charge.json()]));
            w.insert("day".into(), today.as_str().into());
            let (lot, lots) = (Value::from(lot), list(&mut w, "lots")?);
            if let Some(k) = lots.iter().position(|l| *l == lot) {
                lots.remove(k);
            }
        }
    }
    let buy =
        if grid { list(&mut w, "lots")?.is_empty() || price.f() <= lowest * (1.0 - step) } else { text(&w, "week")? != week };
    if buy {
        let cash = num(&w, "cash")?;
        let amount = cash.f().min(budget / if grid { 10.0 } else { 12.0 });
        for quantity in (1..=(amount / price.f()) as i64).rev() {
            let fee = Num::Float(book.fees.total(Product::Delivery, Side::Buy, price.f(), quantity));
            let cost = Num::Int(quantity) * price + fee;
            if cost.f() <= amount {
                w.insert("cash".into(), (cash - cost).json());
                let lot = json!({"price": price.json(), "qty": quantity, "cost": cost.json(), "day": today});
                list(&mut w, "lots")?.push(lot);
                list(&mut w, "fills")?.push(json!([stamp.json(), "BUY", price.json(), quantity, fee.json()]));
                w.insert("week".into(), week.into());
                break;
            }
        }
    }
    book.db.execute("UPDATE bot_wallets SET data=? WHERE id=?", params![dumps(&w.into()), id])?;
    Ok(())
}
