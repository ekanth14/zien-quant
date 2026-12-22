"""Connecting Dhan and Angel One from Terminal (india_terminal/mdcli.py, `python -m india_terminal marketdata ...`):
keys typed into .env without being shown, owner-only and without touching other lines; nothing saved on bad input;
Dhan PIN + TOTP only together; every route active only after a passed test (no shadow stage, the owner's choice on
2 Dec 2026), through the System page's own rules; Dhan first for the bulk routes. No network."""
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fleet_directions import _stub_missing                     # noqa: E402

_stub_missing("numpy", "pandas", "scipy", "scipy.stats", "scipy.optimize", "sklearn")
from india_terminal import __main__ as main                         # noqa: E402
from india_terminal import mdcli, mdconfig                          # noqa: E402

TOKEN = "eyJhbGciOiJIUzUxMiJ9.eyJleHAiOjE3OTY0MDAwMDB9.c2lnbmF0dXJl"
TOTP = "JBSW Y3DP EHPK 3PXP"                                       # as shown in groups of four


def answers(*values):
    it = iter(values)
    return lambda prompt: next(it)


class EnterKeys(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.env = Path(self.dir.name) / ".env"
        self.env.write_text("# Avyakta keys\nFYERS_APP_ID=ABCD1234EF-100\nFYERS_ACCESS_TOKEN=keep.me.please\n", encoding="utf-8")
        self.said = []

    def tearDown(self):
        self.dir.cleanup()

    def run_keys(self, name, visible, hidden, environ=None):
        return mdcli.enter_keys(name, ask=answers(*visible), secret=answers(*hidden), path=self.env,
                                out=self.said.append, environ={} if environ is None else environ)

    def test_dhan_keys_are_saved_privately_and_never_shown(self):
        environ = {}
        saved = self.run_keys("DHAN", ["1100123456"], [TOKEN, "123456", TOTP.lower()], environ)
        self.assertEqual(saved, ["DHAN_CLIENT_ID", "DHAN_ACCESS_TOKEN", "DHAN_PIN", "DHAN_TOTP_SECRET"])
        env = mdcli.read_env(self.env)
        self.assertEqual(env["DHAN_ACCESS_TOKEN"], TOKEN)
        self.assertEqual(env["DHAN_TOTP_SECRET"], "JBSWY3DPEHPK3PXP")          # spaces gone, upper case
        self.assertEqual(env["FYERS_ACCESS_TOKEN"], "keep.me.please")          # other keys untouched
        self.assertTrue(self.env.read_text().startswith("# Avyakta keys\n"))
        self.assertEqual(stat.S_IMODE(self.env.stat().st_mode), 0o600)
        self.assertEqual(environ["DHAN_ACCESS_TOKEN"], TOKEN)                  # the test right after uses them
        for secret in (TOKEN, "123456", "JBSWY3DPEHPK3PXP"):
            self.assertFalse(any(secret in line for line in self.said), secret)

    def test_enter_keeps_what_is_saved(self):
        self.run_keys("ANGEL", ["a123456"], ["AbCd1234", "1234", TOTP])
        before = self.env.read_bytes()
        self.assertEqual(self.run_keys("ANGEL", [""], ["", "", ""]), [])
        self.assertEqual(self.env.read_bytes(), before)
        self.assertEqual(mdcli.read_env(self.env)["ANGEL_CLIENT_CODE"], "A123456")

    def test_bad_input_is_asked_again_then_nothing_is_saved(self):
        self.run_keys("DHAN", ["11001X", "1100123456"], [TOKEN, "", ""])
        self.assertTrue(any("does not look right" in line for line in self.said))
        self.assertEqual(mdcli.read_env(self.env)["DHAN_CLIENT_ID"], "1100123456")
        before = self.env.read_bytes()
        with self.assertRaises(SystemExit):
            self.run_keys("ANGEL", ["A123456"], ["key!", "key?", "key#"])
        self.assertEqual(self.env.read_bytes(), before)                        # no half-saved provider

    def test_required_key_cannot_be_skipped(self):
        with self.assertRaises(SystemExit):
            self.run_keys("DHAN", ["", "", ""], [])
        self.assertNotIn("DHAN_CLIENT_ID", mdcli.read_env(self.env))

    def test_dhan_pin_and_totp_only_together(self):
        saved = self.run_keys("DHAN", ["1100123456"], [TOKEN, "123456", ""])
        self.assertNotIn("DHAN_PIN", saved)
        self.assertNotIn("DHAN_PIN", mdcli.read_env(self.env))
        self.assertTrue(any("work only together" in line for line in self.said))

    def test_repeated_lines_are_merged(self):
        self.env.write_text("A=1\nDHAN_CLIENT_ID=1\n# note\nDHAN_CLIENT_ID=2\n", encoding="utf-8")
        mdcli.write_env({"DHAN_CLIENT_ID": "1100123456"}, self.env)
        self.assertEqual(self.env.read_text(), "A=1\nDHAN_CLIENT_ID=1100123456\n# note\n")


class Switches(unittest.TestCase):
    def store(self):
        box = {}
        read = lambda name, default=None: box.get(name, default)
        write = lambda name, value: box.__setitem__(name, value)
        change = lambda doc, actor, smoke, sessions: mdconfig.change(doc, actor, smoke, sessions, read=read, write=write)
        return box, change

    def test_activate_needs_a_passed_test_and_changes_nothing_otherwise(self):
        box, change = self.store()
        said = []
        ok = mdcli.activate(["dhan", "ANGEL"], out=said.append, change=change,
                            results={"DHAN": {"ok": True}, "ANGEL": {"ok": False}}, sessions={})
        self.assertFalse(ok)
        self.assertEqual(box, {})
        self.assertIn("--keys ANGEL", said[0])

    def test_dhan_free_plan_is_explained_and_angel_alone_can_go_active(self):
        box, change = self.store()
        said = []
        no_data = {"ok": False, "checks": [{"name": "Credentials", "status": "ok"}, {"name": "Login", "status": "ok"},
                                           {"name": "Entitlement", "status": "fail", "detail": "not entitled"}]}
        results = {"DHAN": no_data, "ANGEL": {"ok": True}}
        self.assertFalse(mdcli.activate(["DHAN", "ANGEL"], out=said.append, change=change, results=results, sessions={}))
        self.assertIn("Trading APIs only", " ".join(said))
        self.assertEqual(box, {})                                                          # nothing half-switched
        self.assertTrue(mdcli.activate(["ANGEL"], out=lambda s: None, change=change, results=results, sessions={}))
        s = mdconfig.settings(read=lambda name, default=None: box.get(name, default))
        self.assertEqual(mdconfig.providers_for("history", "active", s), ["ANGEL"])
        self.assertEqual(mdconfig.route_state("DHAN", "history", s), "off")

    def test_angel_ab1021_is_a_throttle_not_a_failure(self):
        from india_terminal import netio
        self.assertEqual(netio.classify("ANGEL", 403, {"errorcode": "AB1021", "message": "Access denied"})[0], "throttled")
        self.assertEqual(netio.classify("ANGEL", 200, {"errorcode": "AB1021", "message": "x"})[0], "throttled")

    def test_activate_turns_every_route_on_without_a_shadow_stage(self):
        box, change = self.store()
        self.assertTrue(mdcli.activate(["ANGEL", "DHAN"], out=lambda s: None, change=change,
                                       results={"DHAN": {"ok": True}, "ANGEL": {"ok": True}}, sessions={}))
        doc = box[mdconfig.FILE]
        self.assertEqual(doc["mode"], "multi")
        self.assertEqual(doc["by"], mdcli.ACTOR)
        for p in ("DHAN", "ANGEL"):
            self.assertEqual(doc["providers"][p], {r: "active" for r in mdconfig.ROUTES})
        s = mdconfig.settings(read=lambda name, default=None: box.get(name, default))
        self.assertEqual(mdconfig.providers_for("history", "active", s), ["DHAN", "ANGEL"])  # bulk: Dhan first
        self.assertEqual(mdconfig.providers_for("scanner", "active", s), ["DHAN", "ANGEL"])
        self.assertEqual(mdconfig.providers_for("marks", "active", s), ["ANGEL", "DHAN"])
        mdcli.single(out=lambda s: None, change=change)
        s = mdconfig.settings(read=lambda name, default=None: box.get(name, default))
        self.assertEqual(box[mdconfig.FILE]["mode"], "single")
        self.assertEqual(mdconfig.route_state("DHAN", "marks", s), "off")                   # one switch back

    def test_status_names_keys_not_values(self):
        with tempfile.TemporaryDirectory() as d:
            env = Path(d) / ".env"
            env.write_text(f"DHAN_CLIENT_ID=1100123456\nDHAN_ACCESS_TOKEN={TOKEN}\n", encoding="utf-8")
            said = []
            mdcli.status(out=said.append, path=env, settings=mdconfig.settings(read=lambda n, d=None: d),
                         results={"DHAN": {"ok": True, "at": 1796200000}}, sessions={"DHAN": 1})
        text = "\n".join(said)
        self.assertIn("Dhan: keys in .env · test PASSED", text)
        self.assertNotIn("Angel One:", text)                     # dormant (no keys, no test, every route off): hidden
        self.assertIn("sessions compared with FYERS 1", text)
        self.assertNotIn(TOKEN, text)


class CommandLine(unittest.TestCase):
    def test_lower_case_names_reach_the_switch(self):
        seen = []
        with mock.patch.object(sys, "argv", ["india_terminal", "marketdata", "--activate", "dhan", "angel"]), \
                mock.patch("india_terminal.env_loader.load_dotenv", lambda *a, **k: {}), \
                mock.patch.object(mdcli, "activate", lambda names: seen.append(names) or True):
            with self.assertRaises(SystemExit) as end:
                main.main()
        self.assertEqual(end.exception.code, 0)
        self.assertEqual(seen, [["DHAN", "ANGEL"]])

    def test_cancelled_key_entry_saves_nothing(self):
        def cancel(name):
            raise KeyboardInterrupt
        with mock.patch.object(sys, "argv", ["india_terminal", "marketdata", "--keys", "DHAN"]), \
                mock.patch("india_terminal.env_loader.load_dotenv", lambda *a, **k: {}), \
                mock.patch.object(mdcli, "enter_keys", cancel), mock.patch.object(mdcli, "test") as tested:
            with self.assertRaises(SystemExit) as end:
                main.main()
        self.assertEqual(end.exception.code, 1)
        tested.assert_not_called()


if __name__ == "__main__":
    unittest.main()
