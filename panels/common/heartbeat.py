"""Heartbeat file for the worker services (contract section 1: touched at least every 30 s)."""

from __future__ import annotations

import os
import time


def touch(path: str) -> None:
    try:
        with open(path, "a"):
            pass
        now = time.time()
        os.utime(path, (now, now))
    except OSError:
        pass  # a missing tmpfs must not crash the loop; the healthcheck reports it
