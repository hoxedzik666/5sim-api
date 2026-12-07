"""Minimal client for the filtered Docker API behind socket-proxy.

Every call has a connect/read timeout and an overall deadline, never follows redirects, ignores
proxy environment variables and reads at most a fixed number of bytes. Errors are reduced to
``DockerError`` with a short, secret-free reason; response bodies are never logged.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

import requests
import urllib3

CONNECT_TIMEOUT = 2.0
READ_TIMEOUT = 5.0
# POST /containers/<id>/restart?t=10 is synchronous: Docker waits up to 10 s for a graceful stop
# before SIGKILL, then starts the container. A 5 s read timeout would report failure for every
# service that takes more than 5 s to stop, so the restart call alone gets t + 5 s.
RESTART_STOP_TIMEOUT = 10
RESTART_READ_TIMEOUT = RESTART_STOP_TIMEOUT + 5.0
# Overall wall-clock cap per call (a slow drip of bytes cannot hold a worker forever).
CALL_DEADLINE = 10.0

LIST_MAX_BYTES = 4 * 1024 * 1024
INSPECT_MAX_BYTES = 2 * 1024 * 1024
STATS_MAX_BYTES = 1 * 1024 * 1024
_CHUNK = 64 * 1024

DOCKER_ID_RE = re.compile(r"\A[0-9a-f]{12,64}\Z")


class DockerError(Exception):
    """The Docker API could not be used. ``reason`` is short and never contains response data."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _no_nan(value: str) -> Any:
    raise ValueError("non-finite number")


def _parse_json(raw: bytes) -> Any:
    try:
        return json.loads(raw, parse_constant=_no_nan)
    except (ValueError, RecursionError):
        raise DockerError("invalid_json") from None


class DockerClient:
    def __init__(self, base_url: str) -> None:
        self._base = base_url.rstrip("/")

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        max_bytes: int,
        read_timeout: float | None = None,
        deadline: float | None = None,
        expect: tuple[int, ...] = (200,),
    ) -> bytes:
        started = time.monotonic()
        read_timeout = READ_TIMEOUT if read_timeout is None else read_timeout
        deadline = CALL_DEADLINE if deadline is None else deadline
        with requests.Session() as session:
            session.trust_env = False  # never route through HTTP(S)_PROXY or read .netrc
            try:
                resp = session.request(
                    method,
                    self._base + path,
                    params=params,
                    timeout=(CONNECT_TIMEOUT, read_timeout),
                    allow_redirects=False,
                    stream=True,
                    headers={"Accept": "application/json"},
                )
            except requests.Timeout:
                raise DockerError("timeout") from None
            except requests.RequestException:
                raise DockerError("unreachable") from None
            try:
                if resp.status_code not in expect:
                    raise DockerError(f"status_{resp.status_code}")
                declared = resp.headers.get("Content-Length")
                if declared is not None and declared.isdigit() and int(declared) > max_bytes:
                    raise DockerError("response_too_large")
                body = bytearray()
                try:
                    while True:
                        # read1 returns as soon as some bytes arrive, so the deadline is checked
                        # after every partial read (iter_content would block for a full chunk).
                        chunk = resp.raw.read1(_CHUNK)
                        if not chunk:
                            break
                        body.extend(chunk)
                        if len(body) > max_bytes:
                            raise DockerError("response_too_large")
                        if time.monotonic() - started > deadline:
                            raise DockerError("timeout")
                except (urllib3.exceptions.TimeoutError, requests.Timeout, TimeoutError):
                    raise DockerError("timeout") from None
                except (urllib3.exceptions.HTTPError, requests.RequestException, OSError):
                    raise DockerError("unreachable") from None
                return bytes(body)
            finally:
                resp.close()

    def _get_json(self, path: str, params: dict[str, str] | None, max_bytes: int) -> Any:
        return _parse_json(self._request("GET", path, params=params, max_bytes=max_bytes))

    @staticmethod
    def _label_filter(labels: list[str]) -> dict[str, str]:
        return {"filters": json.dumps({"label": labels}, separators=(",", ":"))}

    def list_containers(self, labels: list[str]) -> list[Any]:
        params = {"all": "1", **self._label_filter(labels)}
        data = self._get_json("/containers/json", params, LIST_MAX_BYTES)
        if not isinstance(data, list):
            raise DockerError("unexpected_shape")
        return data

    def inspect_container(self, container_id: str) -> dict[str, Any]:
        _require_id(container_id)
        data = self._get_json(f"/containers/{container_id}/json", None, INSPECT_MAX_BYTES)
        if not isinstance(data, dict):
            raise DockerError("unexpected_shape")
        return data

    def container_stats(self, container_id: str) -> dict[str, Any]:
        _require_id(container_id)
        data = self._get_json(f"/containers/{container_id}/stats", {"stream": "false"}, STATS_MAX_BYTES)
        if not isinstance(data, dict):
            raise DockerError("unexpected_shape")
        return data

    def list_networks(self, labels: list[str]) -> list[Any]:
        data = self._get_json("/networks", self._label_filter(labels), LIST_MAX_BYTES)
        if not isinstance(data, list):
            raise DockerError("unexpected_shape")
        return data

    def inspect_network(self, network_id: str) -> dict[str, Any]:
        _require_id(network_id)
        data = self._get_json(f"/networks/{network_id}", None, INSPECT_MAX_BYTES)
        if not isinstance(data, dict):
            raise DockerError("unexpected_shape")
        return data

    def restart_container(self, container_id: str) -> None:
        _require_id(container_id)
        self._request(
            "POST",
            f"/containers/{container_id}/restart",
            params={"t": str(RESTART_STOP_TIMEOUT)},
            max_bytes=64 * 1024,
            read_timeout=RESTART_READ_TIMEOUT,
            deadline=RESTART_READ_TIMEOUT + 5.0,
            expect=(204,),
        )


def _require_id(value: str) -> None:
    if not DOCKER_ID_RE.match(value):
        raise DockerError("invalid_id")
