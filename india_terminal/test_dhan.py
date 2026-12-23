"""Dhan provider, offline: no network, no real keys. Run: python -m unittest india_terminal.test_dhan"""
import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from . import providers
from .market import IST
from .providers import dhan as D
from .providers.base import ProviderError

AUTO_ENV = {"DHAN_CLIENT_ID": "1100123456", "DHAN_PIN": "135790", "DHAN_TOTP_SECRET": "JBSWY3DPEHPK3PXP"}
MANUAL_ENV = {"DHAN_CLIENT_ID": "1100123456", "DHAN_ACCESS_TOKEN": "dh-SECRET-TOKEN"}
MASTER = ("SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SMST_SECURITY_ID,SEM_INSTRUMENT_NAME,SEM_EXPIRY_CODE,SEM_TRADING_SYMBOL,"
          "SEM_LOT_UNITS,SEM_CUSTOM_SYMBOL,SEM_EXPIRY_DATE,SEM_STRIKE_PRICE,SEM_OPTION_TYPE,SEM_TICK_SIZE,SEM_EXPIRY_FLAG,"
          "SEM_EXCH_INSTRUMENT_TYPE,SEM_SERIES,SM_SYMBOL_NAME\n"
          "NSE,E,2885,EQUITY,0,RELIANCE,1.0,Reliance,,0,XX,0.1,NA,ES,EQ,RELIANCE INDUSTRIES LTD\n"
          "NSE,E,99001,EQUITY,0,ACME,1.0,Acme,,0,XX,0.05,NA,ES,BE,ACME LTD\n"
          "NSE,E,99002,EQUITY,0,ACME,1.0,Acme,,0,XX,0.05,NA,ES,EQ,ACME LTD\n"
          "BSE,E,500325,EQUITY,0,RELIANCE,1.0,Reliance,,0,XX,0.05,NA,ES,A,RELIANCE\n"
          "NSE,D,35000,FUTSTK,0,RELIANCE-Dec2026-FUT,250,Rel fut,2026-12-29,0,XX,0.1,M,FUTSTK,,RELIANCE\n")
QUOTE = {"last_price": 1400.0, "net_change": 20.0, "volume": 123456, "average_price": 1395.5,
         "last_trade_time": "01/12/2026 11:20:05", "ohlc": {"open": 1385.0, "high": 1405.0, "low": 1380.0, "close": 1380.0},
         "lower_circuit_limit": 1242.0, "upper_circuit_limit": 1518.0,
         "depth": {"buy": [{"price": 1399.9, "quantity": 500, "orders": 3}, {"price": 1399.8, "quantity": 800, "orders": 2}],
                   "sell": [{"price": 1400.1, "quantity": 600, "orders": 4}, {"price": 0, "quantity": 0, "orders": 0}]}}


class Dhan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.runtime = Path(self.tmp.name)
        (self.runtime / "dhan_nse.json").write_text(json.dumps(D.parse_master(MASTER)))
        p = patch.object(D, "QUOTE_GAP", 0.0)
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(D, "DATA_GAP", 0.0)
        p.start()
        self.addCleanup(p.stop)
        self.calls = []

    def fake(self, name, url, method="GET", headers=None, body=None, **kw):
        self.calls.append({"url": url, "method": method, "headers": headers, "body": body})
        if url.startswith(D.AUTH):
            return {"accessToken": "dh-AUTO-TOKEN", "expiryTime": "02/12/2026 11:00:00"}
        if url.endswith("/marketfeed/quote"):
            data = {}
            for seg, ids in body.items():
                data[seg] = {str(i): (QUOTE if seg == "NSE_EQ" else {"last_price": 26000.0, "net_change": -100.0,
                                                                      "ohlc": {"open": 26100, "high": 26150, "low": 25950, "close": 26100}})
                             for i in ids}
            return {"status": "success", "data": data}
        if url.endswith("/charts/historical"):
            ts = datetime(2026, 11, 27, 0, 0, tzinfo=IST).timestamp()
            return {"open": [100], "high": [110], "low": [95], "close": [105], "volume": [1000], "timestamp": [ts]}
        if url.endswith("/charts/intraday"):
            ts = datetime(2026, 11, 27, 9, 15, tzinfo=IST).timestamp()
            return {"open": [100], "high": [101], "low": [99], "close": [100.5], "volume": [50], "timestamp": [ts]}
        if url.endswith("/profile"):
            return {"dhanClientId": "1100123456", "tokenValidity": "02/12/2026 11:00", "dataPlan": "Active",
                    "dataValidity": "2026-12-31 09:37:52.0"}
        raise AssertionError(url)

    def make(self, env):
        return patch.dict(os.environ, env, clear=False), patch("india_terminal.providers.dhan.http_json", side_effect=self.fake)

    def test_master_prefers_eq_and_skips_other_exchanges(self):
        self.assertEqual(D.parse_master(MASTER), {"RELIANCE": 2885, "ACME": 99002})

    def test_quotes_depth_rows_and_headers(self):
        e, h = self.make(MANUAL_ENV)
        with e, h:
            p = D.Dhan(runtime=self.runtime)
            q = p.quotes(["NSE:RELIANCE-EQ", "NSE:NIFTY50-INDEX", "NSE:NOSUCH-EQ"])
            rows = p.ohlc_rows(["NSE:RELIANCE-EQ"])
            depth = p.depth("NSE:RELIANCE-EQ")
        quote_call = self.calls[0]
        self.assertEqual(quote_call["body"], {"NSE_EQ": [2885], "IDX_I": [13]})          # one call, both segments
        self.assertEqual(quote_call["headers"], {"access-token": "dh-SECRET-TOKEN", "client-id": "1100123456"})
        self.assertFalse(any("SECRET" in c["url"] for c in self.calls))                    # token only in the header
        r = q["NSE:RELIANCE-EQ"]
        self.assertEqual(r["price"], 1400.0)
        self.assertAlmostEqual(r["change"], 20 / 1380 * 100)
        self.assertEqual(r["stamp"], datetime(2026, 12, 1, 11, 20, 5, tzinfo=IST).timestamp())
        self.assertEqual(r["volume"], 123456)
        self.assertAlmostEqual(q["NSE:NIFTY50-INDEX"]["change"], -100 / 26100 * 100)
        self.assertNotIn("NSE:NOSUCH-EQ", q)
        self.assertEqual(rows["NSE:RELIANCE-EQ"], [1400.0, 1385.0, 1405.0, 1380.0, 1380.0, 1395.5, 123456])
        self.assertEqual((depth["bid"], depth["ask"], depth["lower"], depth["upper"]), (1399.9, 1400.1, 1242.0, 1518.0))

    def test_history_daily_and_chunked_intraday(self):
        e, h = self.make(MANUAL_ENV)
        with e, h:
            p = D.Dhan(runtime=self.runtime)
            daily = p._history("EQ", "RELIANCE", 1440, datetime(2026, 1, 1, tzinfo=IST), datetime(2026, 11, 30, tzinfo=IST))
            intra = p._history("INDEX", "NIFTY50", 15, datetime(2026, 6, 1, tzinfo=IST), datetime(2026, 11, 30, tzinfo=IST))
            with self.assertRaisesRegex(ProviderError, "30-minute"):
                p._history("EQ", "RELIANCE", 30, datetime(2026, 11, 1, tzinfo=IST), datetime(2026, 11, 2, tzinfo=IST))
        self.assertEqual(daily[0]["t"], int(datetime(2026, 11, 27, 9, 15, tzinfo=IST).timestamp()))   # keyed 09:15 IST
        self.assertEqual((daily[0]["o"], daily[0]["c"], daily[0]["v"]), (100.0, 105.0, 1000.0))
        day_calls = [c for c in self.calls if c["url"].endswith("/charts/historical")]
        self.assertEqual(day_calls[0]["body"]["instrument"], "EQUITY")
        self.assertEqual(day_calls[0]["body"]["securityId"], "2885")
        self.assertEqual(day_calls[-1]["body"]["toDate"], "2026-12-01")           # toDate is exclusive
        intra_calls = [c for c in self.calls if c["url"].endswith("/charts/intraday")]
        self.assertEqual(len(intra_calls), 3)                                    # 182 days in 89-day requests
        self.assertEqual(intra_calls[0]["body"]["exchangeSegment"], "IDX_I")
        self.assertEqual(intra_calls[0]["body"]["interval"], "15")
        self.assertEqual(intra[0]["t"], int(datetime(2026, 11, 27, 9, 15, tzinfo=IST).timestamp()))

    @patch("india_terminal.providers.dhan.time.time", new=lambda: datetime(2026,12,1,14,tzinfo=IST).timestamp())
    def test_automatic_login_is_shared_and_renewed_once_after_a_rejection(self):
        e, h = self.make(AUTO_ENV)
        with e, h:
            D.Dhan(runtime=self.runtime).quotes(["NSE:RELIANCE-EQ"])
            D.Dhan(runtime=self.runtime).quotes(["NSE:RELIANCE-EQ"])               # a second process: same token
        logins = [c for c in self.calls if c["url"].startswith(D.AUTH)]
        self.assertEqual(len(logins), 1)
        q = parse_qs(urlsplit(logins[0]["url"]).query)
        self.assertEqual(q["dhanClientId"], ["1100123456"])
        self.assertEqual(len(q["totp"][0]), 6)
        self.assertTrue(all(c["headers"]["access-token"] == "dh-AUTO-TOKEN" for c in self.calls if "marketfeed" in c["url"]))
        state = {"n": 0}

        def rejecting(name, url, **kw):
            if "marketfeed" in url and state["n"] == 0:
                state["n"] += 1
                raise ProviderError("Dhan rejected the request (HTTP 401)")
            return self.fake(name, url, **kw)
        with patch.dict(os.environ, AUTO_ENV), patch("india_terminal.providers.dhan.http_json", side_effect=rejecting):
            q = D.Dhan(runtime=self.runtime).quotes(["NSE:RELIANCE-EQ"])
        self.assertIn("NSE:RELIANCE-EQ", q)
        self.assertEqual(len([c for c in self.calls if c["url"].startswith(D.AUTH)]), 2)   # logged in again once

    def test_missing_keys_status_and_selection(self):
        with patch.dict(os.environ, {"DHAN_CLIENT_ID": ""}, clear=False):
            with self.assertRaisesRegex(ProviderError, "DHAN_CLIENT_ID"):
                D.Dhan(runtime=self.runtime)
        with patch.dict(os.environ, {"DHAN_CLIENT_ID": "1", "DHAN_ACCESS_TOKEN": "", "DHAN_PIN": "", "DHAN_TOTP_SECRET": ""}):
            with self.assertRaisesRegex(ProviderError, "DHAN_ACCESS_TOKEN"):
                D.Dhan(runtime=self.runtime)
        e, h = self.make(MANUAL_ENV)
        with e, h:
            st = D.Dhan(runtime=self.runtime).status()
        self.assertTrue(st["valid"])
        self.assertEqual(st["expires"], datetime(2026, 12, 2, 11, 0, tzinfo=IST).timestamp())

        def inactive(name, url, **kw):
            return {"dataPlan": "Deactive"} if url.endswith("/profile") else self.fake(name, url, **kw)
        with patch.dict(os.environ, MANUAL_ENV), patch("india_terminal.providers.dhan.http_json", side_effect=inactive):
            with self.assertRaisesRegex(ProviderError, "not active"):
                D.Dhan(runtime=self.runtime).status()
        with patch.dict(os.environ, {**MANUAL_ENV, "FYERS_APP_ID": "", "FYERS_ACCESS_TOKEN": ""}), \
             patch("india_terminal.env_loader.load_dotenv", return_value={}), \
             patch("india_terminal.providers.choice", return_value="AUTO"):
            p, why = providers.build()
        self.assertEqual((p.name, why), ("DHAN", None))                          # AUTO tries Dhan first
        self.assertTrue(p.realtime)
        self.assertEqual(p.quote_batch, 1000)
        self.assertIn("DHAN", providers.CHOICES)


if __name__ == "__main__":
    unittest.main()
