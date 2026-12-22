"""Trade directions for the paper simulator. PAPER ONLY: nothing here talks to a broker or places an order.

LONG  = buy first (entry side BUY), then sell to close (exit side SELL).
SHORT = sell first (entry side SELL), then buy to cover (exit side BUY). Intraday (MIS) only.

A position or trade record with no "direction" key was written before shorts existed and is a LONG.
"""
from __future__ import annotations

import math
from datetime import datetime

from .market import CONFIG, IST

LONG, SHORT = "LONG", "SHORT"
SIDES = {LONG: {"entry": "BUY", "exit": "SELL"}, SHORT: {"entry": "SELL", "exit": "BUY"}}


def direction_of(record) -> str:
    d = (record or {}).get("direction") or LONG
    if d not in SIDES:
        raise ValueError(f"Unknown trade direction {d!r}")
    return d


def sign(direction: str) -> int:
    return 1 if direction == LONG else -1


def entry_fee(p) -> float:
    """Charges paid on the opening fill. Older long records call it buy_fee."""
    return float(p.get("entry_fee", p.get("buy_fee", 0)) or 0)


def gross(p, price) -> float:
    """Profit before charges for the whole position at `price`: long gains when price rises, short when it falls."""
    return sign(direction_of(p)) * (price - p["entry"]) * p["qty"]


def leverage(p) -> float:
    """Intraday leverage the position was opened with (1.0 = fully paid; older records have none)."""
    try:
        lev = float(p.get("leverage") or 1.0)
    except (TypeError, ValueError):
        return 1.0
    return lev if math.isfinite(lev) and lev >= 1.0 else 1.0


def margin(p) -> float:
    """Money the position blocks: its margin when opened with leverage, otherwise the full entry value."""
    if "margin" in p:
        try:
            return float(p["margin"])
        except (TypeError, ValueError):
            pass
    return p["qty"] * p["entry"] / leverage(p)


def finite(*values) -> bool:
    return all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in values)


def normalise_position(p) -> dict:
    d = direction_of(p)
    fee = entry_fee(p)
    g = gross(p, p["mark"])
    return {**p, "direction": d, "entry_side": SIDES[d]["entry"], "exit_side": SIDES[d]["exit"],
            "status": p.get("status") or "OPEN",                     # EXIT_PENDING / PARTIAL / UNRESOLVED_AT_CUTOFF kept
            "entry_fee": fee, "gross_unrealised": g, "unrealised": g - fee, "leverage": leverage(p), "margin": margin(p),
            "exposure": p["qty"] * p["mark"]}


def normalise_trade(t) -> dict:
    """A closed trade with every reporting field present, including trades saved before directions existed."""
    d = direction_of(t)
    fee = entry_fee(t)
    charges = float(t.get("charges", 0) or 0)
    return {**t, "direction": d, "entry_side": SIDES[d]["entry"], "exit_side": SIDES[d]["exit"],
            "status": t.get("status") or "CLOSED",                   # PARTIAL_EXIT rows are one part of a position
            "entry_fee": fee, "exit_fee": float(t["exit_fee"]) if "exit_fee" in t else charges - fee,
            "gross": float(t["gross"]) if "gross" in t else gross(t, t["exit"]), "opened": t.get("opened"), "closed": t.get("closed")}


def ist_day(at) -> str:
    """The IST date (YYYY-MM-DD) of a recorded time; '' when there is none."""
    if not at:
        return ""
    try:
        t = datetime.fromisoformat(str(at))
    except ValueError:
        return str(at)[:10]
    return (t.astimezone(IST) if t.tzinfo else t).date().isoformat()


def charges_paid(done, held, day: str) -> dict:
    """The charges a book has paid, for its P&L shown before charges (the P&L page's Intraday panel, owner 15 Dec
    2026): `total` since its start (the entry and exit fees of its counted closed trades and the entry fees of its open
    positions) and `today`, on `day` (an IST date): an entry fee is paid when the position opens, an exit fee when it
    closes. The book's value is after them: P&L since start + total = before charges, today + today = before charges."""
    total = today = 0.0
    for t in done:
        t = normalise_trade(t)
        total += t["entry_fee"] + t["exit_fee"]
        today += (t["entry_fee"] if ist_day(t["opened"]) == day else 0.0) + (t["exit_fee"] if ist_day(t["closed"]) == day else 0.0)
    for p in held:
        fee = entry_fee(p)
        total += fee
        today += fee if ist_day(p.get("opened")) == day else 0.0
    return {"total": total, "today": today}


def normalise_fill(f) -> dict:
    side = f.get("side")
    d = f.get("direction") or LONG
    leg = f.get("leg") or ("ENTRY" if side == SIDES[d]["entry"] else "EXIT")
    return {**f, "direction": d, "leg": leg}


def short_rule_rows() -> list:
    """The morning short setups (short_rules.py) with how each runs now: paper, shadow (recorded, never traded) or off."""
    from . import short_rules
    cfg = short_rules.settings()
    names = {"orb5": ("Short ORB 15m", "Red, high-volume opening bar, then the first close below its low; covered by 11:00."),
             "failed_rally": ("Short failed rally", "A close >1% above VWAP after 09:45, then a close below the previous low; target VWAP."),
             "gap_fade": ("Short gap fade", "Gap up 0.3-2%, red opening bar, then a break of its low; target the previous close."),
             "failed_high": ("Short failed high", "A break above the 20-session high that closes back below it; 2R target.")}
    status = {"paper": "Trades on paper (not copied to real money)", "off": "Off",
              "shadow": "SHADOW ONLY: recorded with the bracket it would use and scored on the P&L page; never traded"}
    return [{"name": n, "long": "Short-only rule.", "short": text, "short_status": status[short_rules.rule_mode(cfg, k)]}
            for k, (n, text) in names.items()]


def rules() -> dict:
    """The rules each direction trades by, written from the live configuration so the UI cannot drift from the code."""
    r, fees = CONFIG["risk"], CONFIG["fees"]["MIS"]
    flat = CONFIG["calendar"]["mis_flat"]
    pc = lambda x: f"{x * 100:g}%"
    from . import books
    bk = books.settings() if books.settings().get("enabled") else None
    def rs(x):                                       # Indian grouping: ₹2,00,000, ₹10,00,000
        n = str(int(round(float(x))))
        head, tail = n[:-3], n[-3:]
        while len(head) > 2:
            tail, head = head[-2:] + "," + tail, head[:-2]
        return "₹" + (head + "," + tail if head else tail)
    if bk:
        i, dl = bk["intraday"], bk["delivery"]
        shared_risk = [
            f"Two separately funded books from {str(bk.get('since'))[:10]}. INTRADAY (MIS, long and short): {rs(i['capital'])}, "
            f"Zerodha's leverage for the stock (up to 5x), at most {i['max_exposure']:g}x its value in shares, {i['open_cap']} open, "
            f"{i['sector_cap']} per sector, {i['daily_cap']} new entries a day. LONG-TERM (CNC, long only): {rs(dl['capital'])}, "
            f"cash only, at most {pc(dl['max_exposure'])} invested, {dl['open_cap']} holdings, {dl['sector_cap']} per sector, "
            f"{dl['daily_cap']} new holdings a day. One book's losses never size or pause the other.",
            f"Each book's loss limits: after losing {pc(i['loss_limit'])} (intraday) / {pc(dl['loss_limit'])} (long-term) of its "
            f"opening value in a day it takes no new entries that day; {pc(i['drawdown_limit'])} / {pc(dl['drawdown_limit'])} "
            "below its peak, none until the owner re-bases its peak. Open positions are always managed.",
            f"Fleet-wide halt latch (last line, on both books together): NAV {pc(r['loss_limit'])} below the day's opening or "
            f"{pc(r['drawdown_limit'])} below its peak. Also at most {r['open_cap']} positions and {r['daily_cap']} entries a day in all.",
        ]
    else:
        shared_risk = [
            f"Open positions at most {r['open_cap']} in total (long and short together), at most {r['sector_cap']} per sector, "
            f"at most {r['daily_cap']} new entries per day.",
            f"Loss breaker: trading halts when NAV falls {pc(r['loss_limit'])} below the day's opening NAV or {pc(r['drawdown_limit'])} below its peak.",
        ]
    shared_risk += [
        "One position per stock at a time, in either direction. Exchange controls, surveillance, circuit limits, stale quotes and "
        "the correlation, loss-cooldown and stop-guard checks apply to both directions.",
        "A rejected trade is recorded with its reasons and places nothing.",
    ]
    cap = (CONFIG.get("brackets") or {}).get("open_risk_cap")
    if cap:
        shared_risk.append(f"Open-risk cap: the stressed losses of every open position at its stop (slippage and charges included) "
                           f"together stay within {pc(cap)} of NAV. A new trade gets the room left and is sized down to fit; "
                           "with too little room left, new entries wait until positions close.")
    return {
        "paper_only": True,
        "note": "Paper money only. No rule here sends an order to a broker.",
        LONG: {
            "title": "Long: buy first, then sell to close",
            "entry_side": "BUY", "exit_side": "SELL", "products": ["CNC", "MIS"],
            "entry": ["Buy against the visible asks (an IOC limit 0.2% above the best ask, never more shares than the book shows) when a rule signals, the debate approves with conviction 6 or more, and every risk check passes.",
                      "Product is CNC (delivery) for TREND-tier stocks and MIS (intraday) otherwise."],
            "exit": ["The stop triggers on the last price or the bid; the target only when the bid reaches it. Either exit sells against the visible bids of a fresh order book: "
                     "never at the last-traded price, never more shares than shown (the rest stays PARTIAL), and nothing from a stale, crossed or one-sided book.",
                     "A session-open gap is labelled open_gap_stop / open_gap_target; a crossing between two checks is stop / target with its slippage recorded.",
                     f"MIS positions are squared off from {flat}; CNC positions expire after the holding window.",
                     "CNC holding rule: no sale of shares bought on this NSE trading date (stop, target, manual or time exit). "
                     "A purchase-day stop breach becomes a deferred protective exit that sells from the next eligible session "
                     "against a fresh book even if the price recovers; a purchase-day target touch is recorded only."],
            "stop_loss": ["Below the entry. CNC: the larger of 0.6% and 1.5 x ATR. MIS: the larger of 0.6% and 1.2 x ATR, capped by the target.",
                          "Stops and targets sit on the NSE tick grid: the stop rounded away from the entry, the target toward it. "
                          "Each position records its planned reward/risk after charges (P&L page)."],
            "target": ["Above the entry. CNC: twice the stop distance. MIS: 1.5 x ATR, between 0.6% and 1.5%.",
                       "Rejected unless the target profit is at least 3 times the round-trip charges.",
                       "Adaptive target (CNC: " + str(((CONFIG.get("cnc") or {}).get("adaptive_target") or {}).get("mode", "shadow")) + "; "
                       "intraday: " + str(((CONFIG.get("cnc") or {}).get("adaptive_target") or {}).get("intraday_mode", "shadow")) + "): "
                       "near the target on an eligible day, with two independent signal families in the position's direction, price "
                       "on the right side of the session VWAP, efficiency ratio >= 0.5, relative volume >= 1.2, a deep enough book "
                       "and a proven historical edge, the fixed target may give way to a bounded trailing stop (or a bounded "
                       "extension), at most twice, never adding shares or loosening the stop; intraday shorts mirror it but change "
                       "only once a short-side edge is measured. In shadow mode this is only logged and scored."],
            "sizing": ([f"Quantity is the smallest of: {pc(bk['intraday']['risk_fraction'])} of the position's BOOK lost at the stop "
                        f"(intraday {rs(bk['intraday']['capital'] * bk['intraday']['risk_fraction'])}, long-term "
                        f"{rs(bk['delivery']['capital'] * bk['delivery']['risk_fraction'])} at the start), one company at most "
                        f"{bk['intraday']['position_cap']:g}x the intraday book in shares ({rs(bk['intraday']['capital'] * bk['intraday']['position_cap'])}, "
                        f"blocking a fifth of it at 5x) or {pc(bk['delivery']['position_cap'])} of the long-term book "
                        f"({rs(bk['delivery']['capital'] * bk['delivery']['position_cap'])}), the room left under the book's share limit, "
                        f"{pc(r['participation'])} of average daily value, and the book's free cash (x leverage intraday). "
                        "Then scaled by the flow and VIX multipliers, which can only reduce it.",
                        "Leverage enlarges the shares an intraday trade holds, never the loss it may take at its stop.",
                        "Delivery (CNC) is never leveraged: cash must cover the full cost plus buy-side charges."] if bk else
                       [f"Quantity is the smallest of: {pc(r['risk_fraction'])} of NAV lost at the stop in the stressed case (the stop filled "
                       "a little beyond its level, plus both legs' charges), {pc(r['position_cap'])} of NAV in one company's shares, "
                       f"{pc(r['participation'])} of average daily value, and available cash. It is then scaled by the flow and VIX multipliers, which can only reduce it.",
                       f"Intraday (MIS) uses Zerodha's published leverage for the stock while Leverage is ON. It lowers the money blocked, never the size: "
                       f"a company is still at most {pc(r['position_cap'])} of NAV in shares (₹1,50,000 of ₹10 lakh), and at 5x only ₹30,000 of it is blocked as margin. "
                       "The money left free buys more companies, but only stocks that pass every check are bought; free money never forces a buy. "
                       "The risk cap (loss at the stop) applies to the shares held, as without leverage.",
                       "Delivery (CNC) is never leveraged: cash must cover the full cost plus buy-side charges."]),
            "risk": shared_risk + ["Loss on a long is capped at the stop; a gap through the stop fills at the open."],
            "fees": ["Buy side carries stamp duty; sell side carries STT (and the DP charge on CNC sells).", "Brokerage, exchange, SEBI and IPFT charges and GST on both legs."],
        },
        SHORT: {
            "title": "Short: sell first, then buy to cover",
            "entry_side": "SELL", "exit_side": "BUY", "products": ["MIS"],
            "entry": ["Sell against the visible bids (an IOC limit 0.2% below the best bid, never more shares than shown). Intraday (MIS) only: a delivery (CNC) short is rejected, because shares cannot be sold without owning them overnight.",
                      "Needs the same approvals as a long, plus the stock must be MIS-eligible on the Zerodha leverage list and free of exchange flags.",
                      "Fleet short signals are OFF until an administrator turns Shorts on. Manual shorts are always available to the administrator."],
            "exit": ["The stop triggers on the last price or the ask; the target only when the ask reaches it. The cover buys against the visible asks of a fresh order book "
                     "(e.g. a stop at 101 with the ask at 101.40 for 4 of 10 shares covers 4 at 101.40; 6 stay open and are retried).",
                     f"Squared off from the MIS cut-off ({flat}). If no executable ask exists (an upper circuit, no fresh book) the short stays open as "
                     "UNRESOLVED_AT_CUTOFF, visible with its quantity and margin, and is retried at the next fresh book."],
            "stop_loss": ["Above the entry (a rising price loses on a short). Same distance rule as an intraday long, mirrored upward.",
                          "The distance must be at least the 0.6% stop floor, and the stop must sit inside the day's circuit band."],
            "target": ["Below the entry, mirrored from the intraday long target and always above zero.",
                       "Rejected unless the target profit is at least 3 times the round-trip charges."],
            "sizing": ["Same caps as a long, using the distance from entry up to the stop as the risk per share.",
                       "Margin as for an intraday long: Zerodha's leverage for the stock while Leverage is ON (only the margin is blocked), otherwise the full value."],
            "risk": shared_risk + ["Loss on a short is not capped by price (a stock can keep rising): only the stop and the daily loss breaker limit it, and a gap up through the stop fills at the open, worse than the stop."],
            "fees": [f"Sell side first: STT {fees['stt_sell'] * 100:g}%, no stamp duty; the cover (buy) carries stamp duty {fees['stamp'] * 100:g}%.",
                     "Brokerage, exchange, SEBI and IPFT charges and GST on both legs."],
        },
        "strategies": [
            {"name": "EMA 9/21 cross", "long": "9 EMA above 21 EMA and close at or above the 9 EMA.",
             "short": "9 EMA below 21 EMA and close at or below the 9 EMA (mirror image).",
             "short_status": "Mirror-symmetric rule, not independently validated for shorting. Off until Shorts is turned on."},
            {"name": "Volatility breakout", "long": "Range volatility compressed, close above the prior 20-bar high, bid-side order-book imbalance.",
             "short": "Same compression, close below the prior 20-bar low, ask-side imbalance.",
             "short_status": "Compression is direction-neutral, so the trigger mirrors. Not validated for shorting. Off until Shorts is turned on."},
            *short_rule_rows(),
            {"name": "Promoted Lab strategies", "long": "Strategies that passed the Lab's long-only back-tests.",
             "short": "Not used for shorts.",
             "short_status": "Long-only: the Lab never tested them from the short side, so reversing them would be a guess."},
            {"name": "Manual trade", "long": "Administrator buys at the ask with their own stop and target.",
             "short": "Administrator sells at the bid (MIS only) with their own stop and target.",
             "short_status": "Always available to the administrator; passes every ledger check."},
        ],
    }
