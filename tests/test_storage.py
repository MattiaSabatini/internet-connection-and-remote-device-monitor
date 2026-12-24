"""No live service, production files or Telegram recipients are used."""
from pathlib import Path
import logging
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from safe_store import StateWriter, atomic, load


class StorageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "status.json"
        self.writer = StateWriter(logging.getLogger("test.storage"))
        atomic(self.file, {"v": 1})

    def test_temporary_denial(self):
        replace = os.replace
        calls = []
        def replace_after_two(source, target):
            calls.append(source)
            if len(calls) <= 2:
                raise PermissionError("locked")
            return replace(source, target)
        with patch("safe_store.os.replace", replace_after_two):
            self.assertTrue(self.writer.write(self.file, {"v": 2}))
        self.assertEqual(len(calls), 3)
        self.assertEqual(load(self.file), {"v": 2})

    def test_persistent_denial_keeps_old_data_and_recovers(self):
        with self.assertLogs("test.storage") as logged:
            with patch("safe_store.os.replace", side_effect=PermissionError("locked")), \
                    patch("safe_store.time.sleep"):
                self.assertFalse(self.writer.write(self.file, {"v": 2}))
                self.assertFalse(self.writer.write(self.file, {"v": 3}))
            self.assertEqual(load(self.file), {"v": 1})
            self.assertTrue(self.writer.write(self.file, {"v": 4}))
        self.assertEqual(len(logged.output), 2)
        self.assertEqual(load(self.file), {"v": 4})
        self.assertFalse(list(self.file.parent.glob("*.next")))

    @unittest.skipUnless(os.name == "nt", "Windows sharing semantics")
    def test_real_windows_lock(self):
        held = self.file.open("rb")
        release = threading.Timer(0.20, held.close)
        release.start()
        try:
            self.assertTrue(self.writer.write(self.file, {"v": 2}))
        finally:
            release.join()
            held.close()
        self.assertEqual(load(self.file), {"v": 2})

    def test_read_retry(self):
        with patch.object(Path, "read_text", side_effect=[PermissionError(), '{"v": 1}']):
            self.assertEqual(load(self.file), {"v": 1})


if __name__ == "__main__":
    unittest.main()
