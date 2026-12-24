"""Progress signals for Task Scheduler and systemd, independent of network health."""
from __future__ import annotations

import logging
from pathlib import Path
import socket
import time
from typing import Optional

if __package__:
    from .safe_store import retry_io
else:
    from safe_store import retry_io


class WorkerHealth:
    """Only call pulse from the main loop, not from an independent background timer."""

    def __init__(self, logger: logging.Logger, *, path: Optional[Path] = None,
                 notify_socket: Optional[str] = None):
        self.logger = logger
        self.path = path
        self.address = notify_socket
        if notify_socket and notify_socket.startswith("@"):
            self.address = "\0" + notify_socket[1:]
        self.next_beat = self.next_warning = 0.0

    def pulse(self):
        now = time.monotonic()
        if now < self.next_beat:
            return
        self.next_beat = now + 10
        try:
            if self.path is not None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                retry_io(self.path.touch)
            if self.address:
                with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
                    sock.settimeout(1)
                    sock.sendto(b"WATCHDOG=1", self.address)
        except OSError as exc:
            if now >= self.next_warning:
                self.logger.error("Heartbeat failed: %s (errno=%s)", type(exc).__name__, exc.errno)
                self.next_warning = now + 300

    def wait(self, seconds: float):
        """Long check intervals are intentional idle time, not an unresponsive worker."""
        if not (self.path or self.address):
            time.sleep(seconds)
            return
        deadline = time.monotonic() + seconds
        while True:
            self.pulse()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(10, remaining))
