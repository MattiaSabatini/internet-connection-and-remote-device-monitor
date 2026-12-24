"""Atomic JSON storage and bounded retries for transient Windows file locks."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import time


def retry_io(operation):
    for delay in (0.05, 0.1, 0.2, 0.4, 0.8, None):
        try:
            return operation()
        except OSError as exc:
            if delay is None or not (
                isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in (5, 32, 33)
            ):
                raise
            time.sleep(delay)


def atomic(path, data):
    path = Path(path)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=path.name + ".", suffix=".next", delete=False) as temp:
        tmp = Path(temp.name)
        try:
            temp.write(text)
            temp.flush()
            temp.close()
            retry_io(lambda: os.replace(tmp, path))
        finally:
            if not temp.closed:
                temp.close()
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass  # Only this attempt's staging file; never remove the last good state.


def load(path, default=None):
    try:
        return json.loads(retry_io(lambda: path.read_text(encoding="utf-8-sig")))
    except FileNotFoundError:
        return default


class StateWriter:
    """Keep live state in memory when the on-disk snapshot cannot be replaced."""
    def __init__(self, logger):
        self.logger = logger
        self.failures = {}

    def write(self, path, data):
        now = time.monotonic()
        try:
            atomic(path, data)
        except OSError as exc:
            if path not in self.failures or now - self.failures[path] >= 300:
                self.logger.error("STATE WRITE FAILED | %s | %s | winerror=%s errno=%s; "
                                  "keeping live data and retrying", path.name, type(exc).__name__,
                                  getattr(exc, "winerror", None), exc.errno)
                self.failures[path] = now
            return False
        if self.failures.pop(path, None) is not None:
            self.logger.warning("STATE WRITE RESTORED | %s", path.name)
        return True
