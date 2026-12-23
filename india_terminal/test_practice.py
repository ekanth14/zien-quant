"""Practice trading: nothing from the future, and the browser's account rules. Run: python -m unittest india_terminal.test_practice"""
import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from . import data, practice, radar, rustcore, service, universe
from .market import CONFIG, IST, charges_inr

ENGINE = Path(__file__).with_name("static") / "practice-engine.js"
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=IST)


def sessions(n):
    day, out = NOW - timedelta(days=1), []
    while len(out) < n:
        if day.weekday() < 5 and day.date().isoformat() not in CONFIG["calendar"]["holidays"]:
            out.append(day.replace(hour=9, minute=15))
        day -= timedelta(days=1)
    return out[::-1]


class Replay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(tmp.cleanup)
        cls.home = Path(tmp.name)
        cls.names = [f"S{k:02}" for k in range(35)]
        cls.days = sessions(24)
        with patch.object(data, "RUNTIME", cls.home), patch.object(data, "DB", cls.home / "candles.db", create=True):
            with closing(data.connect(cls.home / "candles.db") if hasattr(data, "connect") else cls.make()) as db:
                rows = []
                for k, name in enumerate(cls.names):
                    for d, start in enumerate(cls.days):
                        for i in range(25):
                            t = int(start.timestamp()) + i * 900
                            jump = 1.03 if name == "S03" and d == 23 and i == 8 else 1 + .0004 * ((k + i + d) % 5 - 2)
                            rows.append((name, 15, t, 100.0, 100.0 * max(1, jump), 100.0 * min(1, jump), 100.0 * jump, 9000.0 if jump > 1.02 else 1000.0 + (i + d) % 7, "t"))
                for i in range(375):                                           # S03 also by the minute on the last day
                    rows.append(("S03", 1, int(cls.days[-1].timestamp()) + i * 60, 100.0, 104.0, 99.0, 100.0 + i / 100, 10.0, "t"))
                db.executemany("INSERT INTO candles(symbol,timeframe,ts,o,h,l,c,v,source) VALUES(?,?,?,?,?,?,?,?,?)", rows)
                db.commit()
        (cls.home / "india").mkdir(exist_ok=True)
        (cls.home / "india" / "universe.json").write_text(json.dumps({"symbols": [{"symbol": s} for s in cls.names]}))

    @classmethod
    def make(cls):
        import sqlite3
        db = sqlite3.connect(cls.home / "candles.db")
        db.execute("CREATE TABLE candles(symbol TEXT NOT NULL, timeframe INTEGER NOT NULL, ts INTEGER NOT NULL, o REAL NOT NULL, h REAL NOT NULL, "
                   "l REAL NOT NULL, c REAL NOT NULL, v REAL NOT NULL, source TEXT NOT NULL, PRIMARY KEY(symbol,timeframe,ts))")
        return db

    def setUp(self):
        for p in (patch.object(data, "RUNTIME", self.home), patch.object(service, "STATE", self.home / "india"),
                  patch.object(rustcore, "_lib", None), patch.object(universe, "members", return_value=self.names)):
            p.start()
            self.addCleanup(p.stop)
        practice._ALERTS.clear()
        practice._DAYS["key"] = None

    def test_the_days_on_offer(self):
        found = practice.days(NOW)
        self.assertEqual(found[0], [self.days[-1].date().isoformat(), 35])
        self.assertEqual(len(found), 24 - practice.WARM_UP)
        self.assertNotIn(NOW.date().isoformat(), [d for d, _ in found])

    def test_only_what_was_known(self):
        day, start = self.days[-1].date().isoformat(), int(self.days[-1].timestamp())
        early = practice.replay(day, start + 8 * 900, ["S03", "S04"], NOW)          # the bar with the jump has just begun
        self.assertEqual(early["alerts"], [])
        self.assertEqual(early["stocks"]["S04"]["bars"][-1][0], start + 7 * 900)
        self.assertEqual((early["stocks"]["S03"]["step"], early["stocks"]["S03"]["bars"][-1][0]), (60, start + 8 * 900 - 60))
        later = practice.replay(day, start + 9 * 900, ["S03"], NOW)
        self.assertEqual([(a["symbol"], a["side"], a["known"]) for a in later["alerts"]], [("S03", "buying", start + 9 * 900)])
        self.assertFalse({"after", "reach", "further"} & set(later["alerts"][0]))
        for moment in range(start, start + 24 * 900, 1500):
            got = practice.replay(day, moment, ["S03", "S04"], NOW)
            self.assertTrue(all(b[0] + (s["step"] if b[0] >= start else 900) <= moment for s in got["stocks"].values() for b in s["bars"]))
            self.assertTrue(all(a["known"] <= moment for a in got["alerts"]))

    def test_what_it_refuses(self):
        day, start = self.days[-1].date().isoformat(), int(self.days[-1].timestamp())
        for args in (("2026-12-01", start, []), (day, start - 1, []), (day, start + 30_000, []), (day, start, ["../x"]), (day, float("nan"), [])):
            with self.assertRaises(ValueError):
                practice.replay(*args, NOW)


@unittest.skipUnless(shutil.which("node"), "Node.js runs the browser's account rules")
class Account(unittest.TestCase):
    def js(self, code):
        full = f"const E=require({json.dumps(str(ENGINE))});const F={json.dumps(practice.overview(NOW)['fees'])};const R={{fees:F,slip:.0003,flat:10000}};" + code
        done = subprocess.run(["node", "-e", full], capture_output=True, text=True, timeout=30, encoding="utf-8")
        self.assertEqual(done.returncode, 0, done.stderr[-500:])
        return json.loads(done.stdout)

    def test_the_same_charges_as_the_terminal(self):
        cases = [(side, price, qty) for side in ("BUY", "SELL") for price in (10.05, 99.95, 1228.4, 4293.4) for qty in (1, 7, 34, 500, 9000)]
        got = self.js(f"console.log(JSON.stringify({json.dumps(cases)}.map(c=>E.charges(F,...c))))")
        self.assertEqual(got, [charges_inr("MIS", *c)["total"] for c in cases])

    def test_a_purchase_and_a_short_sale(self):
        out = self.js("""
            const s=E.fresh('d',250000), bars=n=>({A:{step:900,bars:[[0,100,101,99,100,1],[900,102,103,101,103,1],[1800,104,106,103,105,1]].slice(0,n)}});
            E.advance(s,bars(1),900,R); E.place(s,{symbol:'A',side:'BUY',qty:10},100,900,10000);
            let twice=''; try{E.place(s,{symbol:'A',side:'BUY',qty:1},100,900,10000)}catch(e){twice=e.message}
            E.advance(s,bars(1),900,R); const waiting=s.orders.length;
            E.advance(s,bars(2),1800,R); const entry=s.held.A.entry;
            let much=''; try{E.place(s,{symbol:'A',side:'SELL',qty:11},103,1800,10000)}catch(e){much=e.message}
            E.place(s,{symbol:'A',side:'SELL',qty:10},103,1800,10000); E.advance(s,bars(3),2700,R);
            E.place(s,{symbol:'A',side:'SELL',qty:5},105,2700,10000);
            E.advance(s,{A:{step:900,bars:[...bars(3).A.bars,[2700,105,105,100,100,1]]}},10000,R);
            console.log(JSON.stringify({waiting,entry,twice,much,s,worth:E.worth(s)}));""")
        self.assertEqual((out["waiting"], out["entry"]), (1, 102.03))                 # filled at the next open, 0.03 % against you
        self.assertIn("already waiting", out["twice"])
        self.assertIn("You hold 10", out["much"])
        first, second = out["s"]["trades"]
        self.assertEqual((first["side"], first["exit"], second["side"], second["entry"], second["exit"], second["why"]),
                         ("LONG", 103.97, "SHORT", 104.97, 100.03, "end of the day"))
        fees = lambda *legs: round(sum(charges_inr("MIS", *leg)["total"] for leg in legs), 2)
        self.assertAlmostEqual(first["net"], round(10 * 1.94, 2) - fees(("BUY", 102.03, 10), ("SELL", 103.97, 10)), 2)
        self.assertAlmostEqual(second["net"], round(5 * 4.94, 2) - fees(("SELL", 104.97, 5), ("BUY", 100.03, 5)), 2)
        self.assertAlmostEqual(out["worth"], 250000 + first["net"] + second["net"], 2)
        self.assertTrue(out["s"]["done"])

    def test_limits(self):
        out = self.js("""
            const s=E.fresh('d',1000), no=f=>{try{f();return ''}catch(e){return e.message}};
            console.log(JSON.stringify([no(()=>E.place(s,{symbol:'A',side:'BUY',qty:10},100,0,10)),no(()=>E.place(s,{symbol:'A',side:'BUY',qty:1.5},100,0,10)),
              no(()=>E.place(s,{symbol:'A',side:'BUY',qty:1},null,0,10)),no(()=>E.place(s,{symbol:'A',side:'BUY',qty:1},100,10,10)),no(()=>E.place(s,{symbol:'A',side:'BUY',qty:9},100,0,10))]));""")
        for text, message in zip(("is free", "whole number", "no price yet", "New orders end"), out):
            self.assertIn(text, message)
        self.assertEqual(out[4], "")


if __name__ == "__main__":
    unittest.main()
