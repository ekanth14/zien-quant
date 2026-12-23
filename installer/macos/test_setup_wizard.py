"""Tests for the macOS installer pieces that can run anywhere: the setup wizard, the download progress and the zip.
Run: python -m unittest discover -s installer/macos -p "test_*.py"
"""
import io
import json
import os
import plistlib
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE), str(ROOT), str(ROOT / "scripts")]

import pull_progress  # noqa: E402
import setup_wizard as W  # noqa: E402
from india_terminal.ledger import Ledger  # noqa: E402
from india_terminal.passwords import verify_password  # noqa: E402


class FakeUI:
    """Scripted answers: each entry is (button, text) for ask() or a string for choose()."""

    def __init__(self, answers):
        self.answers, self.seen, self.copied = list(answers), [], []

    def ask(self, text, buttons=("Continue",), answer=None, hidden=False, icon="note"):
        self.seen.append((text, tuple(buttons), hidden))
        button, typed = self.answers.pop(0) if self.answers else (buttons[0], None)
        assert button in buttons, (button, buttons, text[:60])
        return button, typed

    def choose(self, text, items, default):
        pick = self.answers.pop(0)
        return next(i for i in items if i.startswith(pick))

    def copy(self, text):
        self.copied.append(text)


class Done:
    def __init__(self, code):
        self.returncode = code


class Env(unittest.TestCase):
    def test_write_keeps_other_lines_replaces_and_removes(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text("# mine\nOTHER=1\nFYERS_APP_ID=OLD-100\nGONE=x\n", encoding="utf-8")
            W.write_env({"FYERS_APP_ID": "NEW1234-100", "ANGEL_PIN": "1234", "GONE": None}, env)
            self.assertEqual(env.read_text(encoding="utf-8"), "# mine\nOTHER=1\nFYERS_APP_ID=NEW1234-100\nANGEL_PIN=1234\n")
            self.assertEqual(W.read_env(env)["ANGEL_PIN"], "1234")
            if os.name != "nt":
                self.assertEqual(env.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(ValueError):
                W.write_env({"X": "a\nB=c"}, env)
            self.assertEqual(len(list(Path(tmp).iterdir())), 1)      # no temporary file left behind

    def test_validation(self):
        self.assertTrue(W.valid("FYERS_APP_ID", W.clean("FYERS_APP_ID", " ab12cd34ef-100 ")))
        self.assertFalse(W.valid("FYERS_APP_ID", "ABCD1234EF"))
        self.assertTrue(W.valid("ANGEL_TOTP_SECRET", W.clean("ANGEL_TOTP_SECRET", "jbsw y3dp ehpk 3pxp")))
        self.assertFalse(W.valid("ANGEL_PIN", "12a4"))
        self.assertTrue(W.valid("INDIA_TELEGRAM_BOT_TOKEN", "123456789:AAH" + "x" * 32))
        self.assertFalse(W.valid("INDIA_TELEGRAM_BOT_TOKEN", "123456789"))

    def test_applescript_quoting(self):
        self.assertEqual(W._q('say "hi" \\ bye'), '"say \\"hi\\" \\\\ bye"')


class Flow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = Path(self.tmp.name)
        (self.app / "scripts").mkdir()
        self.ledger = Ledger(self.app / "work" / "runtime" / "india_terminal.db")
        self.runs = []

    def tearDown(self):
        self.tmp.cleanup()

    def run_cmd(self, code=0):
        def run(cmd, **kw):
            self.runs.append(cmd)
            return Done(code)
        return run

    def wizard(self, answers, code=0):
        self.ui = FakeUI(answers)
        return W.Wizard(self.ui, app=self.app, run=self.run_cmd(code), ledger=self.ledger)

    def test_full_fyers_setup(self):
        pw = "correct horse battery"
        wiz = self.wizard([
            ("Start setup", None),
            ("Next", "short"), ("Save", "short"),                    # too short: asked again
            ("Next", pw), ("Save", pw),
            "FYERS",
            ("Copy redirect URL", None), ("I have them", None),
            ("Save", "bad id"), ("Save", "xy12ab34cd-100"),            # wrong format, then right (made upper-case)
            ("Save", "SECRET123"),
            ("Log in now", None), ("Continue", None),
            ("Skip", None),                                           # Telegram
            ("Yes, at login", None),
            ("Open ZILLERS India", None)])
        agents = self.app / "LaunchAgents"
        wiz.autostart = lambda a=agents, f=W.Wizard.autostart: f(wiz, agents=a)
        summary = wiz.start()
        env = W.read_env(self.app / ".env")
        self.assertEqual((env["FYERS_APP_ID"], env["FYERS_SECRET_ID"]), ("XY12AB34CD-100", "SECRET123"))
        self.assertEqual(self.ui.copied, [W.REDIRECT])
        with self.ledger.tx() as db:
            self.assertTrue(verify_password(pw, db.execute("SELECT hash FROM admins").fetchone()[0]))
        self.assertTrue(str(self.runs[0][1]).endswith("connect_fyers.py"))
        self.assertIn("Market data: FYERS (logged in for today)", summary)
        plist = plistlib.loads((agents / f"{W.AGENT_LABEL}.plist").read_bytes())
        self.assertEqual(plist["ProgramArguments"][1:], [str(self.app / "mac" / "zillers.sh"), "start"])
        self.assertTrue(plist["RunAtLoad"] and plist["AbandonProcessGroup"])
        # the password is only ever asked for in hidden fields
        self.assertTrue(all(hidden for text, _, hidden in self.ui.seen if "password" in text.lower() and "Type" in text))

    def test_rerun_keeps_existing_values_and_changes_nothing(self):
        W.write_env({"ANGEL_API_KEY": "KEY1", "ANGEL_CLIENT_CODE": "A123", "ANGEL_PIN": "1234",
                     "ANGEL_TOTP_SECRET": "JBSWY3DPEHPK3PXP"}, self.app / ".env")
        with self.ledger.tx() as db:
            db.execute("INSERT INTO admins VALUES(1,'old')")
        before = (self.app / ".env").read_text(encoding="utf-8")
        wiz = self.wizard([("Start setup", None), ("Keep it", None), "Angel",
                           ("Keep it", None), ("Keep it", None), ("Keep it", None), ("Keep it", None),
                           ("Skip", None), ("No", None), ("Open ZILLERS India", None)])
        wiz.autostart = lambda f=W.Wizard.autostart: f(wiz, agents=self.app / "LaunchAgents")
        summary = wiz.start()
        self.assertEqual((self.app / ".env").read_text(encoding="utf-8"), before)
        with self.ledger.tx() as db:
            self.assertEqual(db.execute("SELECT hash FROM admins").fetchone()[0], "old")
        self.assertIn("Start at login: off", summary)
        self.assertEqual(self.runs, [])

    def test_telegram_rejected_token_stops_cleanly(self):
        wiz = self.wizard([("Set up", None), ("Save", "123456789:AAH" + "x" * 32), ("Continue", None)])
        orig, W.telegram_bot_name = W.telegram_bot_name, lambda token: None
        try:
            wiz.telegram()
        finally:
            W.telegram_bot_name = orig
        self.assertEqual(wiz.summary, ["Telegram: token not accepted"])
        self.assertEqual(self.runs, [])

    def test_telegram_links_group_then_tests(self):
        wiz = self.wizard([("Set up", None), ("Save", "123456789:AAH" + "x" * 32), ("Wait for /setup", None), ("Continue", None)])
        orig, W.telegram_bot_name = W.telegram_bot_name, lambda token: "zillers_test_bot"
        try:
            wiz.telegram()
        finally:
            W.telegram_bot_name = orig
        self.assertEqual([c[-1] for c in self.runs], ["--setup", "--test"])
        self.assertEqual(wiz.summary, ["Telegram: linked"])


class Progress(unittest.TestCase):
    def test_pull_progress(self):
        lines = [json.dumps(x) for x in ({"status": "pulling manifest"}, {"status": "pulling abc", "total": 200, "completed": 50},
                                          {"status": "success"})]
        self.assertEqual(pull_progress.main(io.StringIO("\n".join(lines)), io.StringIO()), 0)
        self.assertEqual(pull_progress.main(io.StringIO(json.dumps({"error": "pull model manifest: file does not exist"})), io.StringIO()), 1)
        self.assertEqual(pull_progress.main(io.StringIO(""), io.StringIO()), 1)


class Package(unittest.TestCase):
    def test_zip_is_executable_lf_and_secret_free(self):
        import build_mac_installer as B
        with tempfile.TemporaryDirectory() as tmp:
            out = B.build(Path(tmp) / "z.zip", guide=Path(tmp) / "none.pdf")
            with zipfile.ZipFile(out) as z:
                names = z.namelist()
                mode = lambda n: (z.getinfo(n).external_attr >> 16) & 0o777
                top = B.TOP + "/"
                self.assertEqual(mode(top + "Install ZILLERS India.command"), 0o755)
                self.assertEqual(mode(top + "files/mac/zillers.sh"), 0o755)
                self.assertEqual(mode(top + "files/india_terminal/lean/run_lean.sh"), 0o755)
                self.assertEqual(mode(top + "files/india_terminal/__main__.py"), 0o644)
                self.assertNotIn(b"\r\n", z.read(top + "Install ZILLERS India.command"))
                for bad in (".env", "work/", "__pycache__", "test_", ".dll", "risk_gate/risk_gate", "rust/target"):
                    self.assertFalse([n for n in names if bad in n.split(top, 1)[1] and not n.endswith(".ml")], bad)
                for need in ("files/india_terminal/static/flow.html", "files/config/india.json", "files/scripts/connect_fyers.py",
                             "files/india_terminal/native.py", "files/rust/src/lib.rs", "files/rust/.cargo/config.toml", "files/scripts/build_rust.py",
                             "files/ocaml/risk_gate/risk_gate.ml", "files/mac/setup_wizard.py"):
                    self.assertIn(top + need, names)


if __name__ == "__main__":
    unittest.main()
