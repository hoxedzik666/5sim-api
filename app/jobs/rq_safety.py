"""Hardened RQ wiring: JSON payloads and an allow-list of callables.

RQ's default serializer is pickle, and a worker imports whatever dotted name a queued job names.
Anyone who can write to Redis could then run code in the worker. Here RQ only carries the job id
(the Postgres row is the source of truth), so the payload is plain JSON and the worker runs only
`app.jobs.core.run_job`. Job callbacks are never used, so any callback name found on a job is ignored.
"""
from __future__ import annotations

import logging
from typing import Any

from rq.job import Job as RqJob
from rq.serializers import JSONSerializer

log = logging.getLogger(__name__)

SERIALIZER = JSONSerializer
ALLOWED_FUNCS = frozenset({"app.jobs.core.run_job"})


class UntrustedJobError(Exception):
    """A queued RQ job names a callable outside the allow-list (or an instance method)."""


class SafeJob(RqJob):
    """An RQ job that refuses to resolve any callable outside ALLOWED_FUNCS."""

    @property
    def func(self) -> Any:
        name = self.func_name
        if self.instance is not None or name not in ALLOWED_FUNCS:
            log.error("refused rq job %s: callable is not allow-listed", self.id)
            raise UntrustedJobError("job callable is not allow-listed")
        return super().func

    def _no_callback(self, kind: str) -> None:
        if getattr(self, f"_{kind}_callback_name", None):
            log.error("ignored %s callback on rq job %s: callbacks are not allowed", kind, self.id)
        return None

    @property
    def success_callback(self) -> None:  # type: ignore[override]
        return self._no_callback("success")

    @property
    def failure_callback(self) -> None:  # type: ignore[override]
        return self._no_callback("failure")

    @property
    def stopped_callback(self) -> None:  # type: ignore[override]
        return self._no_callback("stopped")
