"""The paper bot behind the web server: who may see and change what, every command, exports, the states the panel shows,
and the supervisor. A real server on a free local port with a temporary runtime folder; no network, no real file."""
import json
import re
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fleet_directions  # noqa: F401,E402  (stubs heavy numeric libraries where absent)
import india_terminal.__main__ as app                      # noqa: E402
from india_terminal import bigbot as B                     # noqa: E402
from india_terminal import bigbot_research as S            # noqa: E402
from india_terminal import bigbot_rules as R               # noqa: E402
from india_terminal import bigbot_tap as tap               # noqa: E402
from india_terminal import bigbot_view as V                # noqa: E402
from india_terminal.market import IST                      # noqa: E402

DAY = "2026-12-23"
STATIC = Path(app.ASSETS)


def at(h, m, s=0, day=DAY):
    return datetime.fromisoformat(f"{day}T{h:02d}:{m:02d}:{s:02d}").replace(tzinfo=IST).timestamp()


class Web(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.rt, self.signed, self.viewer, self.now = Path(folder.name), True, None, at(9, 5)
        for target, name, value in ((B, "RUNTIME", self.rt), (S, "RUNTIME", self.rt), (tap, "RUNTIME", self.rt), (V, "RUNTIME", self.rt), (app.Handler, "signed", lambda h: self.signed),
                                    (app.Handler, "viewer", lambda h: self.viewer), (app.time, "time", lambda: self.now)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.server = app.Server(("127.0.0.1", 0), app.Handler)
        self.server.ledger = SimpleNamespace(controls=lambda: {"running": 1, "halted": 0})
        self.server.public, self.server.public_hosts = False, set()
        threading.Thread(target=self.server.serve_forever, args=(.02,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, route, body=None, origin=None):
        base = f"http://127.0.0.1:{self.server.server_port}"
        req = urllib.request.Request(f"{base}/api/{route}", None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json", "Origin": origin or base})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def do(self, action, **kw):
        return self.call("flow/bigbot", {"action": action, **kw})

    def view(self, route="flow/bigbot"):
        code, doc = self.call(route)
        self.assertEqual(code, 200, doc)
        return doc

    def start(self, **kw):
        code, doc = self.do("start", settings={**B.suggested(), "rule": "follow_b", "opening_balance": "3,00,000", **kw})
        return code, doc.get("note") or doc.get("error")

    def rows(self, sql, *args):
        db = sqlite3.connect(self.rt / "bigbot.db")
        try:
            return db.execute(sql, args).fetchall()
        finally:
            db.close()


class WhoMayDoWhat(Web):
    def test_out_of_the_box_it_is_off_and_looking_creates_nothing(self):
        doc = self.view()
        self.assertEqual((doc["state"]["word"], doc["session"] if "session" in doc else None, doc["sessions"] if "sessions" in doc else []), ("OFF", None, []))
        self.assertEqual({r["key"] for r in doc["rules"] if r["selectable"]}, {"follow_a", "follow_b", "fresh_run"})
        self.assertIsNone(doc.get("last_settings"))
        self.assertNotIn("opening_balance", {k for k, v in doc["suggested"].items() if v})       # no capital is suggested
        self.assertNotIn("rule", {k for k, v in doc["suggested"].items() if v})                  # and no rule
        self.assertFalse(doc["feed"]["recorder_on"])
        self.assertEqual({h["name"]: h["ok"] for h in doc["health"]}["Recorder"], None)          # off is normal without a session
        self.assertEqual(list(self.rt.iterdir()), [])

    def test_without_a_sign_in_there_is_no_money_and_no_command(self):
        self.assertEqual(self.start()[0], 200)
        self.signed = False
        doc = self.view()
        self.assertEqual((doc["private"], doc["session"], doc["admin"]), (False, None, False))
        text = json.dumps(doc)
        for word in ("300000", "3,00,000", "accounts", "positions", "trades", "journal", "last_settings", "sessions"):
            self.assertNotIn(word, text)
        for action in ("start", "pause", "resume", "end", "close", "reconcile", "recorder", "study"):
            self.assertEqual(self.do(action, on=False)[0], 401, action)
        for route in ("export?kind=trades", "export?kind=study", "trade?id=1"):
            self.assertEqual(self.call("flow/bigbot/" + route)[0], 401, route)
        self.assertTrue(tap.enabled(self.rt))
        self.assertEqual(self.rows("SELECT status FROM sessions"), [("running",)])

    def test_an_invited_viewer_looks_but_changes_nothing(self):
        self.start()
        self.signed, self.viewer = False, "Asha"
        doc = self.view()
        self.assertEqual((doc["private"], doc["admin"], doc["session"]["status"]), (True, False, "running"))
        self.assertEqual(self.do("end")[0], 401)
        self.assertEqual(self.call("flow/bigbot/export?kind=trades")[0], 200)

    def test_another_website_cannot_send_a_command(self):
        self.assertEqual(self.call("flow/bigbot", {"action": "recorder", "on": True}, origin="https://example.com")[0], 403)
        self.assertFalse(tap.enabled(self.rt))


class Commands(Web):
    def test_nothing_starts_without_the_owners_numbers(self):
        for kw, word in (({"opening_balance": ""}, "balance"), ({"opening_balance": None}, "balance"), ({"rule": None}, "rule"), ({"rule": "reverse_a"}, "rule"), ({"rule": "fade_stretch"}, "rule"),
                         ({"max_spread_bps": "500"}, "spread"), ({"cutoff": "15:25"}, "15:00"), ({"risk_pct": "abc"}, "risk")):
            code, text = self.start(**kw)
            self.assertEqual(code, 400, kw)
            self.assertIn(word, text.lower(), kw)
        self.assertEqual(self.do("start")[0], 400)                          # no settings at all
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(0,)])
        self.assertFalse(tap.enabled(self.rt))                              # a refused start switches nothing on

    def test_the_whole_life_of_a_session(self):
        self.assertEqual(self.start(), (200, "Paper session BP-20261223-1 started, the recorder is on"))
        self.assertTrue(tap.enabled(self.rt))
        doc = self.view()
        self.assertEqual((doc["session"]["rule"], doc["session"]["active"], doc["state"]["word"], len(doc["accounts"])), ("follow_b", True, "READY", len(R.STRATEGIES)))
        self.assertEqual({float(a["equity"]) for a in doc["accounts"]}, {300000.0})
        self.assertEqual((doc["accounts"][0]["role"], doc["accounts"][0]["rule"]), ("primary", "follow_b"))
        self.assertIn("already open", self.start()[1])                       # a second tab
        self.assertEqual(self.do("resume")[0], 400)
        self.assertEqual(self.do("pause"), (200, {"ok": True, "note": "Entries paused"}))
        self.assertEqual(self.do("pause")[0], 400)
        self.assertEqual((self.view()["state"]["word"], self.view()["state"]["text"][:21]), ("PAUSED", "Entries are paused. R"))
        self.assertEqual(self.do("resume")[0], 200)
        self.assertEqual(self.do("end")[0], 200)
        doc = self.view()
        self.assertEqual((doc["state"]["word"], doc["session"]["status"], doc["session"]["active"], doc["last_settings"]["opening_balance"]), ("OFF", "ended", False, "300000"))
        self.assertEqual(self.do("end"), (400, {"error": "No paper session is open"}))
        self.assertEqual(self.start()[1][:28], "Paper session BP-20261223-2 ")
        self.assertEqual([s["id"] for s in self.view()["sessions"]], ["BP-20261223-2", "BP-20261223-1"])
        self.assertEqual(self.view("flow/bigbot?session=BP-20261223-1")["session"]["id"], "BP-20261223-1")
        self.assertEqual(self.call("flow/bigbot?session=nope")[0], 422)

    def test_eight_tabs_press_start_at_once(self):
        gate, out = threading.Barrier(8), []

        def press():
            gate.wait()
            out.append(self.start()[0])
        crowd = [threading.Thread(target=press) for _ in range(8)]
        [t.start() for t in crowd]
        [t.join() for t in crowd]
        self.assertEqual(sorted(out), [200] + [400] * 7)
        self.assertEqual(self.rows("SELECT count(*) FROM sessions"), [(1,)])

    def test_bad_commands_are_refused_in_words(self):
        self.start()
        for action, kw, word in (("sell", {}, "Unknown action"), ("close", {}, "Say which"), ("close", {"position": "1"}, "Say which"), ("close", {"position": 99}, "not open"), ("reconcile", {}, "Say which"),
                                 ("reconcile", {"symbol": "AAA", "price": "100"}, "Not possible"), ("recorder", {"on": "yes"}, "Say whether")):
            code, doc = self.do(action, **kw)
            self.assertEqual((code, word in doc["error"]), (400, True), (action, doc))

    def test_a_busy_file_changes_nothing_and_says_so(self):
        self.start()
        with mock.patch.object(B.Store, "tx", side_effect=sqlite3.OperationalError("database is locked")):
            code, doc = self.do("pause")
        self.assertEqual((code, "nothing was changed" in doc["error"]), (400, True))
        self.assertEqual(self.rows("SELECT status FROM sessions"), [("running",)])

    def test_the_recorder_switch(self):
        self.assertEqual((self.do("recorder", on=True)[0], tap.enabled(self.rt), self.view()["feed"]["recorder_on"]), (200, True, True))
        self.start()
        self.assertEqual((self.do("recorder", on=False)[0], tap.enabled(self.rt)), (200, False))
        self.assertEqual({h["name"]: h["ok"] for h in self.view()["health"]}["Recorder"], False)     # a session is open: now it matters

    def test_the_study_runs_in_its_own_process_and_only_once(self):
        job = mock.Mock(**{"poll.return_value": None})
        with mock.patch.dict(app.BIGBOT, {"study": None}), mock.patch.object(app.subprocess, "Popen", return_value=job) as popen:
            self.assertFalse(self.view("flow/bigbot/study")["ready"])
            self.assertEqual(self.do("study")[0], 200)
            self.assertEqual(popen.call_args.args[0][1:], ["-m", "india_terminal", "bigbot-study"])
            self.assertEqual(self.do("study")[0], 400)
            self.assertTrue(self.view("flow/bigbot/study")["running"])
        self.assertEqual(popen.call_count, 1)


class Exports(Web):
    def test_each_kind(self):
        self.assertEqual(self.call("flow/bigbot/export?kind=trades")[0], 422)        # nothing to export yet
        self.start()
        for kind, column in (("trades", "net"), ("events", "reason"), ("summary", "rule"), ("journal", "text")):
            code, doc = self.call(f"flow/bigbot/export?kind={kind}&session=BP-20261223-1")
            self.assertEqual(code, 200, doc)
            self.assertIn(column, doc["csv"].splitlines()[0])
            self.assertRegex(doc["filename"], r"^[\w.-]+\.csv$")
        self.assertEqual(self.call("flow/bigbot/export?kind=secrets")[0], 422)
        self.assertEqual(self.call("flow/bigbot/export?kind=trades&session=BP-19990101-1")[0], 422)
        self.do("end")
        self.start()
        lines = self.call("flow/bigbot/export?kind=summary")[1]["csv"].splitlines()                 # without a session: all of them
        self.assertEqual((len(lines), {x.split(",")[0] for x in lines[1:]}), (1 + 2 * len(R.STRATEGIES), {"BP-20261223-1", "BP-20261223-2"}))

    def test_the_scored_past_alerts(self):
        self.assertEqual(self.call("flow/bigbot/export?kind=study")[0], 422)
        self.assertEqual(self.view("flow/bigbot/study")["ready"], False)
        self.assertEqual(self.view()["past"], {"year": {}, "minutes": {}})
        table = lambda net: {"rows": [{"rule": "follow_a", "periods": [{"period": "chosen on", "n": 5, "net_bps": net, "t": 1}, {"period": "checked on", "n": 0}]}]}
        S.study_file(self.rt).write_text(json.dumps({"samples": [], "reading": ["x"], "replay": {"days": [], "rows": [{"rule": "follow_a", "trades": 1, "skipped": {"depth": 3, "cutoff": 1}}]}, "history": table(-20.5), "minutes": table(3),
                                                     "scored": [{"sample": "original", "symbol": "AAA", "side": -1, "first_seen": at(10, 30, 5), "reference_at": None, "result_at": at(11, 0)}]}))
        doc = self.view("flow/bigbot/study")
        self.assertEqual((doc["ready"], doc["reading"], "scored" in doc), (True, ["x"], False))      # the long list is only in the CSV
        self.assertEqual(doc["replay"]["rows"][0]["why"], [["too little in the order book", 3], ["too late in the day", 1]])
        self.assertEqual(self.view()["past"], {"year": {"follow_a": [{"period": "chosen on", "n": 5, "net_bps": -20.5}]}, "minutes": {"follow_a": [{"period": "chosen on", "n": 5, "net_bps": 3}]}})
        lines = self.call("flow/bigbot/export?kind=study")[1]["csv"].splitlines()
        self.assertEqual(lines, ["sample,symbol,side,first_seen,reference_at,result_at", "original,AAA,SHORT,2026-12-23T10:30:05+05:30,,2026-12-23T11:00:00+05:30"])

    def test_a_trade_that_does_not_exist_has_no_chart(self):
        for q in ("", "?id=", "?id=x", "?id=-1", "?id=7", "?id=1;DROP"):
            self.assertEqual(self.call("flow/bigbot/trade" + q)[0], 422, q)
        self.start()
        self.assertEqual(self.call("flow/bigbot/trade?id=7")[0], 422)

    def test_a_cell_can_never_become_a_formula(self):
        self.assertEqual(V._csv(["a"], [["=1+1"], ["@x"], ["+5"], ["-5.20"], [None]]).splitlines(), ["a", "'=1+1", "'@x", "'+5", "-5.20", '""'])


class States(unittest.TestCase):
    """One word and one sentence for each situation, in the order of what matters most."""

    def word(self, now=None, status="running", feed=None, worker=None, market=None, lists=None, exits=0):
        s = {"status": status, "day": DAY, "opens_at": at(9, 15), "last_entry": at(14, 0), "square_off": at(15, 0), "closes_at": at(15, 15)}
        out = V.state(s, now or at(10, 0), {"recorder_on": True, "age": 5, "last_at": at(9, 59), **(feed or {})}, {"alive": True, **(worker or {})}, market, lists, exits)
        self.assertTrue(out["text"].endswith("."))
        return out["key"]

    def test_every_state(self):
        why = B.Reason
        self.assertEqual(V.state(None, at(10, 0), {}, {})["key"], "off")
        self.assertEqual(self.word(), "running")
        self.assertEqual(self.word(at(8, 0)), "waiting")
        self.assertEqual(self.word(at(15, 20)), "closing")
        self.assertEqual(self.word(status="unresolved"), "unresolved")
        self.assertEqual(self.word(status="ending"), "ending")
        self.assertEqual(self.word(status="paused"), "paused")
        self.assertEqual(self.word(market=why("master_halt", "The site's master halt is on")), "halt")
        self.assertEqual(self.word(market=why("halt_unknown", "The halt could not be read")), "halt")
        self.assertEqual(self.word(market=why("closed", "The market is not open (holiday)")), "closed")
        self.assertEqual(self.word(worker={"alive": False}), "stale")
        self.assertEqual(self.word(feed={"recorder_on": False}), "stale")
        self.assertEqual(self.word(feed={"age": 400}), "stale")
        self.assertEqual(self.word(feed={"age": None, "last_at": None}), "stale")
        self.assertEqual(self.word(exits=2), "exits")
        self.assertEqual(self.word(at(14, 30)), "late")
        self.assertEqual(self.word(lists=why("mis_unknown", "The intraday (MIS) list is missing")), "blocked")

    def test_the_panel_knows_every_state_and_every_rule_of_the_page_policy(self):
        js, page = (STATIC / "bigbot.js").read_text(), (STATIC / "flow.html").read_text()
        keys = set(re.findall(r'"key": "(\w+)"', (Path(V.__file__)).read_text()))
        tones = set(re.findall(r"(\w+): '(?:ok|warn|fail|skipped)'", re.search(r"const TONE = \{.*?\}", js).group()))
        self.assertEqual(keys - tones, set())
        self.assertNotRegex(js, r"\beval\(|new Function|\son\w+=\"")          # the page allows only its own script files
        radar, bot, river = page.index('class="panel radar"'), page.index('id="bigbot-panel"'), page.index("<b>MARKET RIVER</b>")
        self.assertTrue(radar < bot < river)
        self.assertLess(page.index("/flow.js"), page.index("/bigbot.js"))
        self.assertNotIn("bigbot", (STATIC / "flow.js").read_text())          # the radar's own script does not depend on it


class Supervisor(Web):
    def loop_once(self):
        """The web server's supervisor for exactly one round."""
        class Done(BaseException):
            pass
        with mock.patch.object(app.threading, "Thread") as thread:
            app.bigbot_supervisor()
        with mock.patch.object(app.time, "sleep", side_effect=Done), mock.patch.object(app.subprocess, "Popen") as popen, mock.patch.object(app, "pid_alive", return_value=False):
            popen.return_value.poll.return_value = None
            with self.assertRaises(Done):
                thread.call_args.kwargs["target"]()
        return popen

    def test_no_session_no_process_no_file(self):
        with mock.patch.dict(app.BIGBOT, {"proc": None, "started": 0.0}):
            self.assertEqual(self.loop_once().call_count, 0)
        self.assertEqual(list(self.rt.iterdir()), [])

    def test_one_process_from_a_quarter_of_an_hour_before_the_open_until_the_end(self):
        with mock.patch.dict(app.BIGBOT, {"proc": None, "started": 0.0}):
            self.now = at(8, 0)
            self.start()
            self.assertEqual(self.loop_once().call_count, 0)                 # an hour early: nothing runs yet
            self.now = at(9, 1)
            popen = self.loop_once()
            self.assertEqual(popen.call_args.args[0][1:], ["-m", "india_terminal", "bigbot"])
            self.now = at(9, 2)
            self.assertEqual(self.loop_once().call_count, 0)                 # it is already running
            app.BIGBOT["proc"].poll.return_value = 1                         # it died: started again
            self.assertEqual(self.loop_once().call_count, 1)
            self.do("end")
            app.BIGBOT["proc"].poll.return_value = 1
            self.now = at(10, 0)
            self.assertEqual(self.loop_once().call_count, 0)

    def test_a_day_that_ended_while_nothing_ran_is_settled(self):
        with mock.patch.dict(app.BIGBOT, {"proc": None, "started": 0.0}):
            self.start()
            self.now = at(18, 0)
            self.assertEqual(self.loop_once().call_count, 0)
        self.assertEqual(self.rows("SELECT status, active FROM sessions"), [("ended", None)])


if __name__ == "__main__":
    unittest.main()
