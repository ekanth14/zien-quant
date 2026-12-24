"""Status files are read by one program while another replaces them. Windows refuses either side for a moment."""
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from . import service


class StatusFiles(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        state = patch.object(service, "STATE", Path(folder.name))
        state.start()
        self.addCleanup(state.stop)
        service.write("startup.json", {"n": 1})

    def test_a_reader_does_not_break_the_writer(self):
        reader = (service.STATE / "startup.json").open(encoding="utf8")
        timer = threading.Timer(.2, reader.close)
        timer.start()
        self.addCleanup(timer.join)
        service.write("startup.json", {"n": 2})
        self.assertEqual(service.read("startup.json", {}), {"n": 2})

    def test_a_refused_read_is_tried_again(self):
        real, refusals = Path.read_text, [PermissionError(13, "Permission denied")] * 2
        def read(path, *args, **kwargs):
            if refusals:
                raise refusals.pop()
            return real(path, *args, **kwargs)
        with patch.object(Path, "read_text", read):
            self.assertEqual(service.read("startup.json", {}), {"n": 1})

    def test_a_lasting_refusal_is_reported_and_leaves_no_temporary_file(self):
        began = time.monotonic()
        with patch.object(os, "replace", side_effect=PermissionError(13, "Permission denied")), self.assertRaises(PermissionError):
            service.write("startup.json", {"n": 3})
        self.assertLess(time.monotonic() - began, 5)
        self.assertEqual([f.name for f in service.STATE.iterdir()], ["startup.json"])

    def test_a_missing_file_gives_the_default_at_once(self):
        self.assertEqual(service.read("none.json", {"a": 1}), {"a": 1})


if __name__ == "__main__":
    unittest.main()
