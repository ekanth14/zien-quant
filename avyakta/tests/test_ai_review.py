"""The AI review of a proposed trade (models.debate). Until 22 Dec 2026 its answers were limited to 350 tokens; a full
answer needs up to about 800, so most stopped in mid-sentence, were not valid JSON and counted as a rejection. No
network: Ollama's answers are faked."""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from india_terminal import models                                         # noqa: E402

FULL = {"bull": "b" * 900, "bear": "c" * 900, "risk": "d" * 900, "verdict": "APPROVE", "conviction": 8}


class Review(unittest.TestCase):
    def review(self, answer, done="stop", exc=None):
        self.sent = []

        def fake(port, route, body=None, token=None, timeout=3):
            self.sent.append((route, body, timeout))
            if exc:
                raise exc
            return {"message": {"content": answer}, "done_reason": done}
        with mock.patch.object(models, "chat_models", lambda: ["qwen3:8b"]), mock.patch.object(models, "local_json", fake):
            return models.debate({"symbol": "AAA", "direction": "LONG"}, "qwen3:8b")

    def test_a_long_complete_answer_is_used(self):
        got = self.review(json.dumps(FULL))
        self.assertEqual((got["verdict"], got["conviction"], got["model"]), ("APPROVE", 8, "qwen3:8b"))

    def test_there_is_room_for_the_longest_answer_seen(self):
        self.review(json.dumps(FULL))
        route, body, timeout = self.sent[0]
        self.assertGreaterEqual(body["options"]["num_predict"], 1200)      # the longest real answer took 787 tokens
        self.assertGreaterEqual(timeout, 120)                              # about 22 tokens a second

    def test_a_low_conviction_or_a_rejection_still_rejects(self):
        self.assertEqual(self.review(json.dumps({**FULL, "conviction": 5}))["verdict"], "REJECT")
        got = self.review(json.dumps({**FULL, "verdict": "REJECT"}))
        self.assertEqual((got["verdict"], "reason" in got), ("REJECT", False))

    def test_a_cut_off_answer_rejects_and_says_so(self):
        # also when the text happens to be valid JSON: an answer that ran out of room is not an opinion
        for text in (json.dumps(FULL)[:700], json.dumps(FULL)):
            got = self.review(text, done="length")
            self.assertEqual((got["verdict"], got["reason"]), ("REJECT", "DEBATE_UNAVAILABLE_OR_INVALID"))
            self.assertIn("cut off", got["detail"])

    def test_ollama_not_answering_rejects_and_says_so(self):
        got = self.review("", exc=ConnectionRefusedError("refused"))
        self.assertEqual((got["verdict"], got["reason"]), ("REJECT", "DEBATE_UNAVAILABLE_OR_INVALID"))
        self.assertIn("ConnectionRefusedError", got["detail"])
        self.assertTrue(models.DEBATE.acquire(blocking=False))             # the lock is free for the next review
        models.DEBATE.release()


if __name__ == "__main__":
    unittest.main()
