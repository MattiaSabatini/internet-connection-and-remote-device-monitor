"""Local-only progress tests. No production service or Internet access needed."""
import logging
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

from worker_health import WorkerHealth


class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.log = logging.getLogger("test.health")

    def test_long_delay_keeps_reporting(self):
        now = [0.0]
        ticks = []
        def sleep(seconds):
            now[0] += seconds
        health = WorkerHealth(self.log, path=Path("unused"))
        with patch("worker_health.time.monotonic", side_effect=lambda: now[0]), \
                patch("worker_health.time.sleep", side_effect=sleep), \
                patch("worker_health.retry_io", side_effect=lambda _: ticks.append(now[0])), \
                patch.object(Path, "mkdir"):
            health.wait(300)
        self.assertEqual(ticks, list(range(0, 301, 10)))

    def test_instance_specific_heartbeat(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "runtime" / "worker.heartbeat"
            health = WorkerHealth(self.log, path=path)
            health.pulse()
            self.assertTrue(path.is_file())
            with patch.object(Path, "touch") as touch:
                health.pulse()
                touch.assert_not_called()

    def test_temporary_marker_failure_does_not_stop_monitoring(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "heartbeat"
            health = WorkerHealth(self.log, path=path)
            with self.assertLogs("test.health", level="ERROR"), \
                    patch("worker_health.retry_io", side_effect=OSError("test")):
                health.pulse()
            health.next_beat = 0
            health.pulse()
            self.assertTrue(path.exists())

    def test_no_supervisor_has_no_side_effects(self):
        with patch("worker_health.time.sleep") as sleep, patch.object(Path, "touch") as touch:
            WorkerHealth(self.log).wait(60)
            sleep.assert_called_once_with(60)
            touch.assert_not_called()

    @unittest.skipUnless(hasattr(socket, "AF_UNIX") and sys.platform.startswith("linux"),
                         "Linux systemd notification socket")
    def test_systemd_progress(self):
        with tempfile.TemporaryDirectory() as temp, socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as receiver:
            addr = str(Path(temp) / "notify")
            receiver.bind(addr)
            receiver.settimeout(2)
            WorkerHealth(self.log, notify_socket=addr).pulse()
            self.assertEqual(receiver.recv(100), b"WATCHDOG=1")
