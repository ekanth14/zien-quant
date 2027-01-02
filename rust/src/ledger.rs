//! The paper ledger (`ledger.py`). One call is one SQLite transaction: committing is its last step, so an error means that
//! nothing was written and Python may safely do the work instead.
use rusqlite::types::ValueRef;
use rusqlite::{Connection, OpenFlags, OptionalExtension, Params, TransactionBehavior, params};
use serde_json::value::RawValue;
use serde_json::{Value, json};
use std::collections::HashMap;
use std::time::Duration;

use crate::clock::{Calendar, iso, ist};
use crate::gate::{Facts, Limits, Order, broken, size, vetoes, worth_the_costs};
use crate::listing::Row;
use crate::money::{Fees, Product, Side};
use crate::orderbook::{Levels, SLIP, levels, sale, walk};
use crate::python::{Moment, Num, dumps, truthy};
use crate::{Error, Request, Result, bigplayer, intraday, momentum, report, wallets};

/// Why a call changed nothing.
pub enum Stop {
    /// The answer is no. Python raises it as a `ValueError`.
    Refused(String),
    Failed(Error),
}

pub type Step<T> = std::result::Result<T, Stop>;

impl From<Error> for Stop {
    fn from(e: Error) -> Self {
        Self::Failed(e)
    }
}

impl From<rusqlite::Error> for Stop {
    fn from(e: rusqlite::Error) -> Self {
        Self::Failed(e.into())
    }
}

pub fn refuse<T>(why: impl Into<String>) -> Step<T> {
    Err(Stop::Refused(why.into()))
}

pub fn get<'a>(row: &'a Row, key: &str) -> Result<&'a Value> {
    row.get(key).ok_or_else(|| Error(format!("No {key}")))
}

pub fn num(row: &Row, key: &str) -> Result<Num> {
    Num::of(get(row, key)?)
}

pub fn text<'a>(row: &'a Row, key: &str) -> Result<&'a str> {
    get(row, key)?.as_str().ok_or_else(|| Error(format!("{key} is not a text")))
}

pub fn object(v: &Value) -> Result<&Row> {
    v.as_object().ok_or_else(|| Error("Not an object".into()))
}

/// The shares of a position.
pub fn shares(row: &Row) -> Result<i64> {
    get(row, "qty")?.as_i64().ok_or_else(|| Error("qty is not a whole number".into()))
}

/// One side of an order book, when the request has one.
fn shown(row: &Row, side: &str) -> Result<Option<Levels>> {
    row.get(side).filter(|v| !v.is_null()).map(|v| levels(Some(v))).transpose()
}

pub fn parse(text: &str) -> Result<Row> {
    serde_json::from_str(text).map_err(|e| Error(format!("Damaged ledger entry: {e}")))
}

/// Every row of a query, by column name.
pub fn records(db: &Connection, sql: &str, params: impl Params) -> Result<Vec<Row>> {
    let mut query = db.prepare(sql)?;
    let names: Vec<String> = query.column_names().map(str::to_owned).collect();
    let mut rows = query.query(params)?;
    let mut out = Vec::new();
    while let Some(row) = rows.next()? {
        let mut record = Row::new();
        for (i, name) in names.iter().enumerate() {
            let value = match row.get_ref(i)? {
                ValueRef::Integer(n) => n.into(),
                ValueRef::Real(x) => x.into(),
                ValueRef::Null => Value::Null,
                other => other.as_str()?.into(),
            };
            record.insert(name.clone(), value);
        }
        out.push(record);
    }
    Ok(out)
}

/// The JSON column of `positions`, `closed` or `fills`, in the order the rows were written.
pub fn texts(db: &Connection, table: &str) -> Result<Vec<String>> {
    let mut query = db.prepare(&format!("SELECT data FROM {table}"))?;
    let mut rows = query.query([])?;
    let mut out = Vec::new();
    while let Some(row) = rows.next()? {
        out.push(row.get(0)?);
    }
    Ok(out)
}

fn positions(db: &Connection) -> Result<Vec<Row>> {
    texts(db, "positions")?.iter().map(|text| parse(text)).collect()
}

/// The fields of a stored entry, unread. A ledger has thousands of old trades, and a rule needs few of their fields.
pub struct Fields<'a>(HashMap<&'a str, &'a RawValue>);

impl<'a> Fields<'a> {
    pub fn of(text: &'a str) -> Result<Self> {
        serde_json::from_str(text).map(Self).map_err(|e| Error(format!("Damaged ledger entry: {e}")))
    }

    pub fn raw(&self, key: &str) -> Result<&'a str> {
        self.0.get(key).map(|v| v.get()).ok_or_else(|| Error(format!("No {key}")))
    }

    pub fn num(&self, key: &str) -> Result<Num> {
        let value: Value = serde_json::from_str(self.raw(key)?).map_err(|e| Error(format!("{key}: {e}")))?;
        Num::of(&value)
    }

    pub fn text(&self, key: &str) -> Result<String> {
        serde_json::from_str(self.raw(key)?).map_err(|e| Error(format!("{key}: {e}")))
    }
}

/// A closed trade: what the entry rules look at, and the entry as it was written.
pub struct Trade {
    pub entry: String,
    pub net: Num,
    symbol: String,
    reason: String,
    opened: String,
    closed: String,
}

impl Trade {
    fn read(entry: String) -> Result<Self> {
        let fields = Fields::of(&entry)?;
        let (net, symbol) = (fields.num("net")?, fields.text("symbol")?);
        let (reason, closed) = (fields.text("reason")?, fields.text("closed")?);
        Ok(Self { net, symbol, reason, opened: fields.text("opened")?, closed, entry })
    }
}

pub fn controls(db: &Connection) -> Result<Row> {
    records(db, "SELECT * FROM controls", [])?.pop().ok_or_else(|| Error("The ledger has no controls".into()))
}

/// The fleet is running in paper mode and not halted.
pub fn active(controls: &Row) -> bool {
    truthy(controls.get("running")) && !truthy(controls.get("halted")) && controls.get("mode") == Some(&"PAPER".into())
}

pub struct Account {
    pub positions: Vec<Row>,
    pub closed: Vec<Trade>,
    pub realised: Num,
    pub cash: Num,
    pub nav: Num,
}

impl Account {
    pub fn read(db: &Connection, start: Num) -> Result<Self> {
        let positions = positions(db)?;
        let closed = texts(db, "closed")?.into_iter().map(Trade::read).collect::<Result<Vec<_>>>()?;
        let sum = |rows: &[Row], f: &dyn Fn(&Row) -> Result<Num>| -> Result<Num> {
            Ok(Num::sum(rows.iter().map(f).collect::<Result<Vec<_>>>()?))
        };
        let realised = Num::sum(closed.iter().map(|t| t.net));
        let paid = sum(&positions, &|p| Ok(num(p, "qty")? * num(p, "entry")? + num(p, "buy_fee")?))?;
        let cash = start + realised - paid;
        let nav = cash + sum(&positions, &|p| Ok(num(p, "qty")? * num(p, "mark")?))?;
        Ok(Self { positions, closed, realised, cash, nav })
    }
}

/// One open write transaction, and the moment and rules it works with.
pub struct Book<'a> {
    pub db: &'a Connection,
    pub now: Moment,
    pub calendar: &'a Calendar,
    pub fees: Fees,
    risk: &'a Row,
}

impl<'a> Book<'a> {
    fn new(db: &'a Connection, request: &'a Request) -> Result<Self> {
        let body = object(&request.body)?;
        let (now, fees) = (Moment::parse(text(body, "at")?)?, Fees::parse(get(body, "fees")?)?);
        Ok(Self { db, now, calendar: &request.calendar, fees, risk: object(get(body, "risk")?)? })
    }

    fn risk(&self, key: &str) -> Result<f64> {
        Ok(num(self.risk, key)?.f())
    }

    /// The account's opening balance.
    pub fn start(&self) -> Result<Num> {
        num(self.risk, "initial_nav")
    }

    pub fn today(&self) -> String {
        iso(self.now.day())
    }

    pub fn market_open(&self) -> bool {
        self.calendar.session(self.now.unix()).open
    }

    /// Minutes after midnight, IST.
    fn minute(&self) -> i64 {
        (ist(self.now.unix()).1 / 60.0) as i64
    }

    pub fn event(&self, kind: &str, symbol: &str, detail: &Value) -> Result<()> {
        // Python writes an empty detail as {}.
        let detail = if truthy(Some(detail)) { dumps(detail) } else { "{}".into() };
        let row = params![self.now.iso(), kind, symbol, detail];
        self.db.execute("INSERT INTO events(stamp,kind,symbol,detail) VALUES(?,?,?,?)", row)?;
        Ok(())
    }

    fn position(&self, symbol: &str) -> Result<Option<Row>> {
        let sql = "SELECT data FROM positions WHERE symbol=?";
        let found: Option<String> = self.db.query_row(sql, [symbol], |r| r.get(0)).optional()?;
        found.map(|data| parse(&data)).transpose()
    }

    fn held(&self, symbol: &str) -> Step<Row> {
        self.position(symbol)?.map_or_else(|| refuse(format!("No open paper position in {symbol}")), Ok)
    }

    fn update(&self, symbol: &str, position: &Row) -> Result<()> {
        let data = dumps(&position.clone().into());
        self.db.execute("UPDATE positions SET data=? WHERE symbol=?", params![data, symbol])?;
        Ok(())
    }

    fn fill(&self, symbol: &str, side: &str, product: &str, price: Num, shares: i64, charges: Row) -> Result<()> {
        let record = json!({"symbol": symbol, "side": side, "product": product, "price": price.json(), "qty": shares,
                            "charges": charges, "time": self.now.iso(), "day": self.today(), "mode": "PAPER"});
        self.db.execute("INSERT INTO fills(data) VALUES(?)", [dumps(&record)])?;
        self.event("Fill", symbol, &record)
    }

    /// Records today's equity and halts the fleet when a loss limit is broken.
    fn breakers(&self) -> Result<bool> {
        let start = self.start()?;
        let account = Account::read(self.db, start)?;
        let nav = account.nav.f();
        let peak = nav.max(self.db.query_row("SELECT peak FROM controls", [], |r| r.get(0))?);
        self.db.execute("UPDATE controls SET peak=?", [peak])?;
        let day = self.today();
        let before = "SELECT last FROM equity WHERE day<? ORDER BY day DESC LIMIT 1";
        let opening = self.db.query_row(before, [&day], |r| r.get(0)).optional()?.unwrap_or(start.f());
        self.db.execute(
            "INSERT INTO equity VALUES(?,?,?,?,?) ON CONFLICT(day) DO UPDATE SET
             last=excluded.last,low=min(low,excluded.low),high=max(high,excluded.high)",
            params![day, opening, nav, opening.min(nav), opening.max(nav)],
        )?;
        let opening: f64 = self.db.query_row("SELECT opening FROM equity WHERE day=?", [&day], |r| r.get(0))?;
        let broken = nav <= opening * (1.0 - self.risk("loss_limit")?) || nav <= peak * (1.0 - self.risk("drawdown_limit")?);
        if broken {
            self.db.execute("UPDATE controls SET running=0,halted=1,reason='Loss breaker'", [])?;
            self.event("HALT", "", &json!({"nav": account.nav.json()}))?;
        }
        Ok(broken)
    }

    fn exit(&self, symbol: &str, mut position: Row, price: Num, reason: &str) -> Result<()> {
        let sold = "SELECT 1 FROM fills WHERE json_extract(data,'$.symbol')=? AND json_extract(data,'$.day')=? \
                    AND json_extract(data,'$.side')='SELL' AND json_extract(data,'$.product')='CNC'";
        let sold_today = self.db.query_row(sold, [symbol, &self.today()], |_| Ok(())).optional()?.is_some();
        let product = text(&position, "product")?.to_owned();
        let shares = shares(&position)?;
        let fees = self.fees.charges(Product::parse(&product)?, Side::Sell, price.f(), shares, !sold_today)?;
        let charges = num(&position, "buy_fee")? + num(&fees, "total")?;
        let net = (price - num(&position, "entry")?) * Num::Int(shares) - charges;
        self.fill(symbol, "SELL", &product, price, shares, fees)?;
        let result = [
            ("exit", price.json()),
            ("closed", self.now.iso().into()),
            ("reason", reason.into()),
            ("charges", charges.json()),
            ("net", net.json()),
        ];
        position.extend(result.map(|(key, value)| (key.to_owned(), value)));
        self.db.execute("INSERT INTO closed(data) VALUES(?)", [dumps(&position.into())])?;
        self.db.execute("DELETE FROM positions WHERE symbol=?", [symbol])?;
        self.event("PositionClosed", symbol, &json!({"reason": reason}))?;
        self.breakers()?;
        Ok(())
    }

    /// Marks a position to a new bar and closes it when the bar says so; the stop comes first when a bar is ambiguous.
    /// With `bids`, a sale gets what these levels of the order book pay; none at all means that nobody is buying.
    fn quote(&self, symbol: &str, bar: &Row, lower: f64, upper: f64, bids: Option<&Levels>) -> Result<()> {
        if !active(&controls(self.db)?) || !self.market_open() {
            return Ok(());
        }
        let Some(mut p) = self.position(symbol)? else { return Ok(()) };
        if num(bar, "t")?.f() <= num(&p, "last_bar")?.f() {
            return Ok(());
        }
        p.insert("mark".into(), get(bar, "c")?.clone());
        p.insert("last_bar".into(), get(bar, "t")?.clone());
        self.update(symbol, &p)?;
        let (open, high, low, close) = (num(bar, "o")?, num(bar, "h")?, num(bar, "l")?, num(bar, "c")?);
        let (stop, target) = (num(&p, "stop")?, num(&p, "target")?);
        let square_off = || self.minute() >= self.calendar.mis_flat;
        let exit = if !(lower < close.f() && close.f() < upper) {
            None // locked at a circuit limit: nobody to sell to
        } else if truthy(p.get("due")) {
            Some((close, "stop")) // it was touched on the first day, when the shares were kept
        } else if open.f() <= stop.f() {
            Some((open, "gap_stop"))
        } else if open.f() >= target.f() {
            Some((open, "gap_target"))
        } else if low.f() <= stop.f() {
            Some((stop, "stop"))
        } else if high.f() >= target.f() {
            Some((target, "target"))
        } else if text(&p, "product")? == "MIS" && square_off() {
            Some((close, "square_off"))
        } else if self.now.since(Moment::parse(text(&p, "expires")?)?) >= 0.0 {
            Some((close, "time"))
        } else {
            None
        };
        let first_day = text(&p, "opened")?.get(..10) == Some(self.today().as_str());
        let kept = first_day && text(&p, "product")? == "CNC" && truthy(self.risk.get("hold_first_day"));
        if kept && exit.is_some_and(|(_, reason)| reason == "stop" || reason == "gap_stop") {
            p.insert("due".into(), "stop".into());
            self.update(symbol, &p)?;
        }
        let exit = exit.filter(|_| !kept);
        let exit = match (exit, bids) {
            (Some((_, reason)), Some(bids)) => sale(bids, shares(&p)?).map(|price| (Num::Float(price), reason)),
            (exit, _) => exit,
        };
        match exit {
            Some((price, reason)) => self.exit(symbol, p, price, reason),
            None => self.breakers().map(|_| ()),
        }
    }

    /// Sells at `price`, or into `bids` when there is an order book. The answer is the price.
    fn close(&self, symbol: &str, price: Num, reason: &str, actor: &Value, bids: Option<&Levels>) -> Step<Num> {
        if price.f() <= 0.0 || !self.market_open() {
            return refuse("Closing needs an open NSE session and a current price");
        }
        let position = self.held(symbol)?;
        let price = match bids {
            Some(bids) => match sale(bids, shares(&position)?) {
                Some(price) => Num::Float(price),
                None => return refuse(format!("Nobody is buying {symbol} right now")),
            },
            None => price,
        };
        self.event("ManualClose", symbol, &json!({"actor": actor, "price": price.json()}))?;
        self.exit(symbol, position, price, reason)?;
        Ok(price)
    }

    fn modify(&self, symbol: &str, stop: Num, target: Num, actor: &Value) -> Step<Row> {
        let mut p = self.held(symbol)?;
        let mark = num(&p, "mark")?.f();
        if !(0.0 < stop.f() && stop.f() < mark && mark < target.f()) {
            return refuse(format!("Need stop < last price ({mark:.2}) < target"));
        }
        p.insert("stop".into(), stop.f().into());
        p.insert("target".into(), target.f().into());
        self.update(symbol, &p)?;
        self.event("ManualModify", symbol, &json!({"actor": actor, "stop": stop.json(), "target": target.json()}))?;
        Ok(p)
    }

    /// Values the delivery positions at the closing prices of the session that ends now, all in one step. Nothing is sold.
    /// The answer names the positions that had no newer price.
    fn revalue(&self, closes: &Row) -> Result<Vec<String>> {
        let (at, mut done) = (self.now.unix(), Vec::new());
        for mut p in positions(self.db)? {
            let symbol = text(&p, "symbol")?.to_owned();
            let Some(price) = closes.get(&symbol).filter(|v| truthy(Some(v))) else { continue };
            let fits = momentum::usual(Num::of(price)?.f() / num(&p, "mark")?.f());
            if text(&p, "product")? != "CNC" || num(&p, "last_bar")?.f() >= at || !fits {
                continue;
            }
            self.event("Revalued", &symbol, &json!({"from": get(&p, "mark")?, "to": price}))?;
            p.insert("mark".into(), price.clone());
            p.insert("last_bar".into(), at.into());
            self.update(&symbol, &p)?;
            done.push(symbol);
        }
        if !done.is_empty() {
            self.breakers()?;
        }
        Ok(done)
    }

    fn control(&self, action: &str, mode: &Value, generation: Option<i64>) -> Step<()> {
        let current = controls(self.db)?;
        let set = |sql: &str| self.db.execute(sql, []);
        match action {
            "halt" => set("UPDATE controls SET halted=1,running=0,reason='Operator halt'")?,
            // No halt to release: running bots go on, and a start isn't broken off.
            "release" if !truthy(current.get("halted")) => return Ok(()),
            "release" => set("UPDATE controls SET halted=0,running=0,reason=''")?,
            "stop" => set("UPDATE controls SET running=0")?,
            "start" => {
                let latest = "SELECT coalesce(max(id),0) FROM events WHERE kind IN ('HALT','STOP','RELEASE')";
                let latest: i64 = self.db.query_row(latest, [], |r| r.get(0))?;
                if generation.is_some_and(|g| g != latest) {
                    return refuse("Operator changed controls during startup");
                }
                let mode = mode.as_str().filter(|m| ["PAPER", "OBSERVE"].contains(m));
                let Some(mode) = mode.filter(|_| !truthy(current.get("halted"))) else {
                    return refuse("Halt engaged or mode unavailable");
                };
                if truthy(current.get("running")) {
                    return refuse("Fleet already active");
                }
                let holding = self.db.query_row("SELECT 1 FROM positions", [], |_| Ok(())).optional()?.is_some();
                if current.get("mode") != Some(&mode.into()) && holding {
                    return refuse("Close positions before changing mode");
                }
                self.db.execute("UPDATE controls SET running=1,mode=?", [mode])?
            }
            _ => return refuse("Unknown control"),
        };
        Ok(self.event(&action.to_uppercase(), "", &json!({"mode": mode}))?)
    }

    fn limits(&self) -> Result<Limits> {
        Ok(Limits {
            risk_fraction: self.risk("risk_fraction")?,
            position_cap: self.risk("position_cap")?,
            participation: self.risk("participation")?,
            daily_cap: self.risk("daily_cap")? as i64,
            open_cap: self.risk("open_cap")? as usize,
            sector_cap: self.risk("sector_cap")? as usize,
            stop_floor: self.risk("stop_floor")?,
        })
    }

    /// Journals a proposal, puts it through the gate and buys when nothing objects. The answer is `APPROVED`,
    /// `DUPLICATE` or the vetoes.
    /// `second` is the OCaml gate's verdict on the size a "propose" arrived at. It can only add a veto.
    fn entry(&self, body: &Row) -> Result<Value> {
        let row = |key: &str| object(get(body, key)?);
        let (proposal, decision, market) = (row("proposal")?, row("decision")?, row("market")?);
        let second = body.get("second").and_then(Value::as_object);
        let symbol = text(proposal, "symbol")?;
        let bar_time = get(proposal, "bar_time")?;
        let key = match bar_time {
            Value::String(name) => format!("{symbol}:{name}"),
            Value::Number(_) => format!("{symbol}:{}", dumps(bar_time)),
            _ => return Err(Error("bar_time is neither a number nor a text".into())),
        };
        if self.db.execute("INSERT OR IGNORE INTO seen VALUES(?)", [key])? == 0 {
            return Ok(json!({"result": "DUPLICATE"}));
        }
        self.event("DebateResult", symbol, &decision.clone().into())?;
        let controls = controls(self.db)?;
        let Account { positions, closed, cash, nav, .. } = Account::read(self.db, self.start()?)?;
        let code = text(proposal, "product")?;
        let (mut price, target) = (num(proposal, "entry")?, num(proposal, "target")?);
        let asks = shown(market, "asks")?;
        let or_zero = |row: &Row, key: &str| row.get(key).map_or(Ok(0.0), |v| Ok::<_, Error>(Num::of(v)?.f()));
        let wanted = proposal.get("manual_inr").filter(|v| truthy(Some(v)));
        let mut order = Order {
            price: price.f(),
            stop: num(proposal, "stop")?.f(),
            target: target.f(),
            wanted: wanted.map(Num::of).transpose()?.map(Num::f),
        };

        let loss_breaker = self.breakers()?;
        let age = |t: &Trade| -> Result<f64> { Ok(self.now.since(Moment::parse(&t.closed)?)) };
        let trades: Vec<&Trade> = closed.iter().filter(|t| t.symbol == symbol).collect();
        let last_five = Num::sum(trades.iter().rev().take(5).rev().map(|t| t.net));
        let mut recent_stops = 0;
        // Only what was bought today: the stop of an older position says nothing about today's market.
        let today = self.today();
        for t in closed.iter().filter(|t| t.opened.starts_with(&today)) {
            recent_stops += usize::from(age(t)? < 4.0 * 3600.0 && ["stop", "gap_stop"].contains(&t.reason.as_str()));
        }
        let cooling = match trades.last() {
            Some(t) => t.net.f() < 0.0 && age(t)? <= 3600.0,
            None => false,
        };
        let sector = market.get("sector").unwrap_or(&Value::Null);
        let known = truthy(Some(sector)) && sector != "General";
        let correlation = market.get("max_correlation").filter(|v| !v.is_null()).map(Num::of).transpose()?;
        // Only an order without vetoes needs these.
        let figure =
            |key: &str| market.get(key).filter(|v| !v.is_null()).map_or(Ok(f64::NAN), |v| Ok::<_, Error>(Num::of(v)?.f()));
        let bought = "SELECT count(*) FROM fills WHERE json_extract(data,'$.day')=? AND json_extract(data,'$.side')='BUY'";
        let facts = Facts {
            active: active(&controls),
            loss_breaker,
            session: self.market_open() && (code != "MIS" || self.minute() < self.calendar.mis_cutoff),
            market: truthy(market.get("fresh"))
                && !truthy(market.get("exclusions"))
                && market.get("halted") == Some(&Value::Bool(false)),
            lower: or_zero(market, "lower")?,
            upper: or_zero(market, "upper")?,
            debate: decision.get("verdict") == Some(&"APPROVE".into()) && or_zero(decision, "conviction")? >= 6.0,
            meta_veto: truthy(decision.get("meta_veto")),
            already_long: positions.iter().any(|p| p.get("symbol") == proposal.get("symbol")),
            open: positions.len(),
            sector: known.then(|| positions.iter().filter(|p| p.get("sector") == Some(sector)).count()),
            uncorrelated: positions.is_empty() || correlation.is_some_and(|c| c.f() < 0.85),
            entries_today: self.db.query_row(bought, [self.today()], |r| r.get(0))?,
            cooling,
            recent_stops,
            unprofitable: trades.len() >= 5 && last_five.f() <= 0.0,
            nav: nav.f(),
            cash: cash.f(),
            adv: figure("adv")?,
            multiplier: figure("multiplier")?,
        };
        let limits = self.limits()?;
        let mut objections = vetoes(&order, &facts, &limits);
        if objections.is_empty() && (facts.adv.is_nan() || facts.multiplier.is_nan()) {
            return Err(Error("No turnover or size multiplier".into()));
        }
        let mut shares = 0;
        if objections.is_empty() {
            let product = Product::parse(code)?;
            let sized = |order: &Order| size(order, &facts, &limits, |n| self.fees.total(product, Side::Buy, order.price, n));
            shares = sized(&order);
            if let Some(asks) = asks.filter(|_| shares > 0) {
                // Pay what the shown shares cost, not the best price for all of them.
                if let Some((shown, average)) = walk(&asks, shares, order.price * (1.0 + SLIP)) {
                    order.price = average;
                    shares = shown.min(sized(&order));
                    if let Some((_, paid)) = walk(&asks, shares, f64::INFINITY) {
                        (order.price, price) = (paid, Num::Float(paid));
                    }
                } else {
                    shares = 0;
                    objections.push("ORDER_BOOK");
                }
            }
            if shares == 0 {
                if objections.is_empty() {
                    objections.push("MARGIN");
                }
            } else {
                let sale = self.fees.total(product, Side::Sell, order.target, shares);
                let fee = self.fees.total(product, Side::Buy, order.price, shares);
                if !worth_the_costs(&order, shares, fee + sale) {
                    objections.push("TARGET_BELOW_COSTS");
                }
                objections.extend(broken(&order, &facts, &limits, shares, fee));
            }
        }
        let mut opinion = None;
        if let Some(second) = second.filter(|_| objections.is_empty()) {
            let status = text(second, "status")?;
            if status == "blocked" {
                objections.push("OCAML_GATE");
            }
            // The ledger may have changed in between; then the verdict was about another order.
            let same = second.get("qty") == Some(&shares.into());
            opinion = Some(if status == "agree" && !same { "outdated" } else { status });
        }
        let approved = objections.is_empty();
        let mut verdict = json!({"vetoes": objections, "qty": if approved { shares } else { 0 }});
        if let Some(opinion) = opinion {
            verdict["ocaml"] = opinion.into();
        }
        self.event("RiskDecision", symbol, &verdict)?;
        if !approved {
            return Ok(json!({"result": objections.join(",")}));
        }
        self.event("OrderRequest", symbol, &json!({"mode": "PAPER", "qty": shares}))?;
        let fees = self.fees.charges(Product::parse(code)?, Side::Buy, order.price, shares, true)?;
        let buy_fee = get(&fees, "total")?.clone();
        self.fill(symbol, "BUY", code, price, shares, fees)?;
        let mut position = proposal.clone();
        let opened = [
            ("entry", price.json()),
            ("opened", self.now.iso().into()),
            ("qty", shares.into()),
            ("sector", sector.clone()),
            ("buy_fee", buy_fee),
            ("mark", price.json()),
            ("last_bar", (self.now.unix() as i64).into()),
            ("meta", decision.get("meta").cloned().unwrap_or_else(|| json!({}))),
            ("expires", get(proposal, "expires")?.clone()),
        ];
        position.extend(opened.map(|(key, value)| (key.to_owned(), value)));
        self.db.execute("INSERT INTO positions VALUES(?,?)", params![symbol, dumps(&position.into())])?;
        // What a second gate needs to test the limits on its own.
        let checked = json!({"entry": order.price, "stop": order.stop, "target": order.target, "qty": shares,
                             "nav": facts.nav, "cash": facts.cash, "adv": facts.adv, "open": facts.open});
        Ok(json!({"result": "APPROVED", "order": checked}))
    }
}

/// Runs one operation. The second value says whether its changes are to be kept.
fn run(book: &Book, body: &Row) -> Step<(Value, bool)> {
    let symbol = || text(body, "symbol");
    let done = match text(body, "op")? {
        "quote" => {
            let (lower, upper) = (num(body, "lower")?.f(), num(body, "upper")?.f());
            book.quote(symbol()?, object(get(body, "bar")?)?, lower, upper, shown(body, "bids")?.as_ref())?.into()
        }
        "entry" => book.entry(body)?,
        // An approval is not written yet: the OCaml gate sees it first, and then comes the "entry".
        "propose" => {
            let answer = book.entry(body)?;
            let refused = answer["result"] != "APPROVED";
            return Ok((answer, refused));
        }
        // What refuses an order before the AI is asked. Nothing is kept.
        "check" => return Ok((book.entry(body)?, false)),
        "close" => {
            let (price, bids) = (num(body, "price")?, shown(body, "bids")?);
            book.close(symbol()?, price, text(body, "reason")?, get(body, "actor")?, bids.as_ref())?.json()
        }
        "modify" => book.modify(symbol()?, num(body, "stop")?, num(body, "target")?, get(body, "actor")?)?.into(),
        "revalue" => book.revalue(object(get(body, "closes")?)?)?.into(),
        "control" => book.control(text(body, "action")?, get(body, "mode")?, get(body, "generation")?.as_i64())?.into(),
        "create_bot" => wallets::create(book, body)?.into(),
        "advance_bot" => wallets::advance(book, get(body, "id")?, num(body, "price")?, num(body, "stamp")?)?.into(),
        "momentum_start" => {
            let (careful, by_risk) = (truthy(body.get("careful")), truthy(body.get("by_risk")));
            momentum::start(book, momentum::named(body)?, num(body, "budget")?.f(), careful, by_risk)?.into()
        }
        "momentum_stop" => momentum::stop(book, momentum::named(body)?)?.into(),
        "momentum_plan" => momentum::plan(book, body)?.into(),
        "momentum_trade" => momentum::trade(book, body)?.into(),
        "intraday_start" => intraday::start(book, num(body, "budget")?.f(), truthy(body.get("shorts")))?.into(),
        "intraday_switch" => intraday::switch(book, text(body, "switch")?, truthy(body.get("on")))?.into(),
        "intraday_close" => intraday::close(book, symbol()?)?.into(),
        "intraday_trade" => intraday::trade(book, body)?.into(),
        "intraday_enter" => intraday::enter(book, body)?,
        "intraday_check" => return Ok((intraday::enter(book, body)?, false)),
        "intraday_propose" => {
            let answer = intraday::enter(book, body)?;
            let refused = answer["result"] != "APPROVED";
            return Ok((answer, refused));
        }
        "bigplayer_start" => {
            bigplayer::start(book, bigplayer::bot(body)?, num(body, "budget")?.f(), object(get(body, "rules")?)?)?.into()
        }
        "bigplayer_stop" => bigplayer::stop(book, bigplayer::bot(body)?)?.into(),
        "bigplayer_alert" => bigplayer::alert(book, bigplayer::bot(body)?, body)?,
        "bigplayer_trade" => bigplayer::trade(book, bigplayer::bot(body)?, body)?.into(),
        other => return Err(Error(format!("Unknown ledger operation {other}")).into()),
    };
    Ok((done, true))
}

/// Runs the request's operation and returns the answer as JSON text.
pub fn call(request: &Request) -> Result<String> {
    let body = object(&request.body)?;
    let mut db =
        Connection::open_with_flags(text(body, "path")?, OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NO_MUTEX)?;
    db.busy_timeout(Duration::from_secs(8))?;
    let op = text(body, "op")?;
    if ["controls", "positions", "report", "bots", "momentum", "intraday", "bigplayer"].contains(&op) {
        let tx = db.transaction()?; // one view of the ledger; does not keep the fleet from writing
        let value = match op {
            "controls" => json!(controls(&tx)?).to_string(),
            "positions" => json!(positions(&tx)?).to_string(),
            "bots" => json!(wallets::snapshot(&tx)?).to_string(),
            "momentum" => json!(momentum::wallet(&tx, momentum::named(body)?)?).to_string(),
            "intraday" => json!(intraday::wallet(&tx)?).to_string(),
            "bigplayer" => json!(bigplayer::wallet(&tx, bigplayer::bot(body)?)?).to_string(),
            _ => report::report(&tx, num(object(get(body, "risk")?)?, "initial_nav")?, get(body, "tax")?)?,
        };
        return Ok(format!("{{\"value\":{value}}}"));
    }
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let result = Book::new(&tx, request).map_err(Stop::from).and_then(|book| run(&book, body));
    match result {
        Ok((value, keep)) => {
            if keep {
                tx.commit()?;
            }
            Ok(json!({"value": value}).to_string())
        }
        Err(Stop::Refused(why)) => Ok(json!({"refused": why}).to_string()),
        Err(Stop::Failed(e)) => Err(e),
    }
}
