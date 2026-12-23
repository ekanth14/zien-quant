"""NSE's own MCP servers and the index board they fill. Run: python -m unittest india_terminal.test_nse_mcp"""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from . import nse_mcp, service
from .fake_network import FakeNetwork
from .market import IST

CLOSES = {"2026-12-23": 110.0, "2026-12-16": 100.0, "2026-11-23": 88.0, "2025-12-23": 220.0, "2026-12-22": 105.0}


def at(day, clock):
    return datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=IST)


class Nse:
    """NSE's two servers: each answers like the real ones did on 23 December 2026."""
    def __init__(self):
        self.asked, self.latest, self.live, self.broken = [], "2026-12-23", 111.0, set()

    def __call__(self, call):
        body = call["body"]
        if body["method"] != "tools/call":
            return {"jsonrpc": "2.0", "id": body.get("id"), "result": {}}
        name, args = body["params"]["name"], body["params"]["arguments"]
        self.asked.append((call["url"], name, args))
        if "all" in self.broken:
            return 503
        text = "java.lang.NullPointerException: null" if name in self.broken else json.dumps(self.answer(name, args))
        reply = {"jsonrpc": "2.0", "id": body["id"], "result": {"content": [{"type": "text", "text": text}], "isError": False}}
        return f"event: message\ndata: {json.dumps(reply)}\n\n".encode() if name == "get_market_mood" else reply

    def answer(self, name, args):
        if name == "get_index_snapshot":
            day = args["date"] or self.latest
            return {"date": day, "indices": [{"indexName": n, "close": CLOSES[day], "pctChange": 1.5, "pe": 20.5, "pb": 3.1, "divYield": 1.3}
                                             for n in ("Nifty 50", "Nifty Private Bank", "Nifty Unlisted Thing")]
                    + [{"indexName": "India VIX", "close": 13.07, "pctChange": -2.28}]}
        if name == "get_market_mood":
            return {"date": self.latest, "india_vix": {"level": 13.07, "range": {"percentile": 34.1}}}
        if name == "get_index_valuation":
            return {"date": self.latest, "pe": {"current": 20.79, "percentile": 33.4}, "window_from": "2024-12-23"}
        row = lambda n, last, prev: {"indexName": n, "last": last, "previousClose": prev, "percChange": round((last / prev - 1) * 100, 2)}
        return {"nseTimestamp": "23-Dec-2026 11:02:00",
                "indices": {"broad": [row("NIFTY 50", self.live, 100), row("INDIA VIX", 14, 13)], "sectoral": [row("NIFTY PVT BANK", 99, 100)]}}


class IndexBoard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        replaced = patch.object(service, "STATE", Path(tmp.name))
        replaced.start()
        self.addCleanup(replaced.stop)
        self.nse, self.net = Nse(), FakeNetwork()
        self.net.__enter__()
        self.addCleanup(self.net.__exit__)
        self.net.answers = self.nse

    def rows(self, now):
        return {r["name"]: r for r in nse_mcp.board(now)["rows"]}

    def test_a_closed_day(self):
        self.assertEqual(nse_mcp.board(at("2026-12-23", "18:00"))["rows"], [])
        self.assertTrue(nse_mcp.refresh(at("2026-12-23", "18:00")))
        found = nse_mcp.board(at("2026-12-23", "18:00"))
        nifty = self.rows(at("2026-12-23", "18:00"))["Nifty 50"]
        self.assertEqual({k: round(nifty[k], 6) for k in ("last", "change", "w1", "m1", "y1", "pe", "pb", "yield")},
                         {"last": 110, "change": .015, "w1": .1, "m1": .25, "y1": -.5, "pe": 20.5, "pb": 3.1, "yield": .013})
        self.assertEqual([(r["name"], r["group"]) for r in found["rows"]], [("Nifty 50", "Market"), ("Nifty Private Bank", "Sector")])
        self.assertEqual((found["day"], found["live"], found["problem"]), ("2026-12-23", None, None))
        self.assertEqual({k: round(v, 6) for k, v in found["vix"].items()}, {"last": 13.07, "change": -.0228, "above": .341})
        self.assertEqual(found["valuation"], {"above": .334, "since": "2024-12-23"})

    def test_it_sends_nothing_about_the_user_and_asks_nobody_else(self):
        nse_mcp.refresh(at("2026-12-23", "11:03"))
        self.assertTrue(all(url.startswith("https://mcp.nseindia.in/") for url, _, _ in self.nse.asked))
        self.assertEqual({k for _, _, args in self.nse.asked for k in args}, {"date", "filter", "indexName", "months", "group", "nameFilter"})
        self.assertFalse(any("zien" in json.dumps(c).lower() or "ziller" in json.dumps(c).lower() for c in self.net.calls))

    def test_it_asks_seldom(self):
        self.assertTrue(nse_mcp.refresh(at("2026-12-23", "18:00")))
        self.assertFalse(nse_mcp.due(at("2026-12-23", "23:00")) or nse_mcp.due(at("2026-12-24", "08:59")))
        self.assertTrue(nse_mcp.due(at("2026-12-24", "09:20")))                        # the market is open: live values

    def test_live_values_while_the_market_is_open(self):
        self.nse.latest = "2026-12-22"
        CLOSES.update({"2026-12-15": 100.0, "2026-11-22": 88.0, "2025-12-22": 220.0})
        nse_mcp.refresh(at("2026-12-23", "11:03"))
        found, rows = nse_mcp.board(at("2026-12-23", "11:03")), self.rows(at("2026-12-23", "11:03"))
        self.assertEqual((rows["Nifty 50"]["last"], round(rows["Nifty 50"]["change"], 4), round(rows["Nifty 50"]["m1"], 4)), (111, .11, .2614))
        self.assertEqual((rows["Nifty Private Bank"]["last"], found["vix"]["last"], found["live"]), (99, 14, at("2026-12-23", "11:02").timestamp()))
        asked = len(self.nse.asked)
        self.assertFalse(nse_mcp.due(at("2026-12-23", "11:03")))
        nse_mcp.refresh(at("2026-12-23", "11:05"))
        self.assertEqual([n for _, n, _ in self.nse.asked[asked:]], ["cm_get_live_indices"])
        self.assertIsNone(nse_mcp.board(at("2026-12-24", "09:01"))["live"])            # yesterday's value is not live today
        self.nse.latest = "2026-12-23"
        nse_mcp.refresh(at("2026-12-23", "18:00"))
        self.assertEqual((self.rows(at("2026-12-23", "18:00"))["Nifty 50"]["last"], nse_mcp.board(at("2026-12-23", "18:00"))["live"]), (110, None))

    def test_trouble_keeps_what_it_has(self):
        nse_mcp.refresh(at("2026-12-23", "18:00"))
        self.nse.broken = {"all"}
        self.assertFalse(nse_mcp.refresh(at("2026-12-24", "16:00")))
        found = nse_mcp.board(at("2026-12-24", "16:00"))
        self.assertEqual((found["day"], len(found["rows"]), found["problem"]), ("2026-12-23", 2, "HTTPError"))
        self.assertFalse(nse_mcp.due(at("2026-12-24", "16:14")))
        self.assertTrue(nse_mcp.due(at("2026-12-24", "16:15")))

    def test_an_error_text_is_not_an_answer(self):
        self.nse.broken = {"get_index_valuation"}                                      # NSE's server answers with a Java error
        self.assertTrue(nse_mcp.refresh(at("2026-12-23", "18:00")))
        found = nse_mcp.board(at("2026-12-23", "18:00"))
        self.assertEqual((len(found["rows"]), found["valuation"], found["vix"]["above"]), (2, None, .341))
        self.nse.broken = {"get_index_snapshot"}
        self.assertFalse(nse_mcp.refresh(at("2026-12-24", "18:00")))
        self.assertEqual(nse_mcp.board(at("2026-12-24", "18:00"))["problem"], "ValueError")

    def test_the_page_never_waits_for_nse(self):
        with patch.object(nse_mcp, "refresh", side_effect=lambda now: None) as read:
            first = nse_mcp.view(at("2026-12-23", "18:00"))
            self.assertEqual((first["rows"], first["reading"]), ([], True))
            nse_mcp.WORKER.join(5)
            read.assert_called_once()

    def test_no_bot_uses_it(self):
        """NSE offers this data for information, not for trading, and it is up to 3 minutes late."""
        users = [f.name for f in Path(nse_mcp.__file__).parent.rglob("*.py") if "nse_mcp" in f.read_text(encoding="utf8")]
        self.assertEqual(sorted(users), ["__main__.py", "nse_mcp.py", "test_nse_mcp.py"])


if __name__ == "__main__":
    unittest.main()
