"""HTTP client for the infra-status sidecar (INFRA_V2_CONTRACTS section 6).

- Bearer token from `INFRA_STATUS_TOKEN_FILE` (PanelConfig.infra_status_token), sent only in the
  Authorization header, never logged, never part of an error or a return value.
- Timeouts on every call, no redirects, no proxies from the environment (`trust_env=False`, so the
  token can never be handed to an HTTP(S)_PROXY), responses capped at MAX_BODY_BYTES.
- Errors are reduced to a short code (`unreachable`, `timeout`, `http_502`, ...) that the pages show
  in a generic banner; nothing from an exception message reaches a page or a log line.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import requests

log = logging.getLogger("panels.infra_admin.client")

CONNECT_TIMEOUT = 3.0
READ_TIMEOUT = 8.0
#: infra-status restart calls take up to ~15 s (gunicorn timeout is 60 s).
RESTART_READ_TIMEOUT = 25.0
MAX_BODY_BYTES = 2 * 1024 * 1024
SERVICE_RE = re.compile(r"\A[a-z0-9][a-z0-9-]{0,62}\Z")
_ERROR_CODE = re.compile(r"\A[a-z][a-z0-9_]{0,39}\Z")
_HOST_RE = re.compile(r"\A[A-Za-z0-9.-]{1,253}\Z")
READ_PATHS = ("/v1/containers", "/v1/stats", "/v1/networks", "/v1/host")


@dataclass(frozen=True)
class Fetch:
    """Result of a GET: `data` (parsed JSON) or `error` (short code), never both."""

    data: Any = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


@dataclass(frozen=True)
class RestartResult:
    status: int | None  # HTTP status from infra-status, None when no response arrived
    outcome: str  # "restarted" or a short error code

    @property
    def ok(self) -> bool:
        return self.status == 202 and self.outcome == "restarted"


class _Failure(Exception):
    def __init__(self, code: str, status: int | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def valid_base_url(url: str) -> bool:
    """http(s)://host[:port] only: no credentials, path, query or fragment."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.hostname or not _HOST_RE.match(parts.hostname):
        return False
    if parts.username or parts.password or parts.path not in ("", "/") or parts.query or parts.fragment:
        return False
    return port is None or 0 < port < 65536


class InfraStatusClient:
    def __init__(self, base_url: str, token: str | None) -> None:
        self._base = base_url.rstrip("/")
        self._token = token
        self._session = requests.Session()
        self._session.trust_env = False  # never use proxy settings or .netrc from the environment

    def __repr__(self) -> str:  # never show the token
        return f"InfraStatusClient({self._base!r})"

    @property
    def configured(self) -> bool:
        return bool(self._token) and valid_base_url(self._base)

    def _call(self, method: str, path: str, *, body: dict[str, Any] | None = None, read_timeout: float = READ_TIMEOUT,
              request_id: str = "") -> tuple[int, Any]:
        if not self.configured:
            raise _Failure("not_configured")
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        if request_id:
            headers["X-Request-Id"] = request_id
        try:
            resp = self._session.request(method, self._base + path, headers=headers, json=body,
                                         timeout=(CONNECT_TIMEOUT, read_timeout), allow_redirects=False, stream=True)
        except requests.Timeout:
            raise _Failure("timeout") from None
        except requests.RequestException:
            raise _Failure("unreachable") from None
        try:
            status = resp.status_code
            if 300 <= status < 400:
                raise _Failure("redirect", status)
            raw = bytearray()
            try:
                for chunk in resp.iter_content(chunk_size=65536):
                    raw.extend(chunk)
                    if len(raw) > MAX_BODY_BYTES:
                        raise _Failure("too_large", status)
            except requests.RequestException:
                raise _Failure("timeout" if status < 400 else f"http_{status}", status) from None
        finally:
            resp.close()
        try:
            data = json.loads(bytes(raw).decode("utf-8")) if raw else None
        except (UnicodeDecodeError, ValueError, RecursionError):
            data = None
            if 200 <= status < 300:
                raise _Failure("invalid_response", status) from None
        return status, data

    def get(self, path: str) -> Fetch:
        if path not in READ_PATHS:  # fixed routes only; nothing from a request becomes a path
            raise ValueError("unknown infra-status route")
        try:
            status, data = self._call("GET", path)
        except _Failure as exc:
            log.warning("infra-status GET %s failed: %s", path, exc.code)
            return Fetch(error=exc.code)
        if status != 200:
            code = "unauthorized" if status == 401 else f"http_{status}"
            log.warning("infra-status GET %s failed: %s", path, code)
            return Fetch(error=code)
        return Fetch(data=data)

    def restart(self, service: str, actor: str, request_id: str) -> RestartResult:
        if not SERVICE_RE.match(service):
            return RestartResult(None, "invalid_service")
        try:
            status, data = self._call("POST", f"/v1/restart/{service}", body={"actor": actor, "request_id": request_id},
                                      read_timeout=RESTART_READ_TIMEOUT, request_id=request_id)
        except _Failure as exc:
            log.warning("infra-status restart %s failed: %s", service, exc.code)
            return RestartResult(exc.status, exc.code)
        if status == 202 and isinstance(data, dict) and data.get("restarted") is True:
            return RestartResult(202, "restarted")
        error = data.get("error") if isinstance(data, dict) else None
        code = error if isinstance(error, str) and _ERROR_CODE.match(error) else f"http_{status}"
        if status == 202:
            code = "invalid_response"
        log.warning("infra-status restart %s refused: %s %s", service, status, code)
        return RestartResult(status, code)
