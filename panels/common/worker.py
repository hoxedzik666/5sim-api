"""Loop helper for the heartbeat services (publisher, event-sink): SIGTERM-aware, never crashes on a
transient database/Redis error (logs the exception type only, never values)."""

from __future__ import annotations

import logging
import signal
import time
from collections.abc import Callable

from panels.common.heartbeat import touch


class Loop:
    def __init__(self, name: str, heartbeat_file: str, interval_s: float, log: logging.Logger) -> None:
        self.name, self.heartbeat_file, self.interval_s, self.log = name, heartbeat_file, interval_s, log
        self.stopping = False

    def _stop(self, signum: int, frame: object) -> None:
        self.log.info("%s: signal %s, stopping", self.name, signum)
        self.stopping = True

    def run(self, step: Callable[[], bool]) -> None:
        """Call `step` forever; `step` returns True when it did work (then it runs again at once)."""
        signal.signal(signal.SIGTERM, self._stop)
        signal.signal(signal.SIGINT, self._stop)
        failures = 0
        while not self.stopping:
            touch(self.heartbeat_file)
            try:
                busy = step()
                failures = 0
            except Exception as exc:  # noqa: BLE001 - keep the service alive; the type is logged
                failures += 1
                self.log.error("%s: cycle failed (%s); retry %d", self.name, type(exc).__name__, failures)
                busy = False
                time.sleep(min(20.0, 2.0 ** min(failures, 5)))
            if not busy and not self.stopping:
                time.sleep(self.interval_s)
