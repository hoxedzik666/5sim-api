"""Environment configuration for the infra-status sidecar (INFRA_V2_CONTRACTS section 2 and 6).

The bearer token is read from the file named by ``INFRA_STATUS_TOKEN_FILE``; it is never taken from a
plain environment variable, never logged and never part of an error message.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

# Contract section 6: the code constant. The environment may only narrow it (intersection).
RESTART_ALLOW_LIST: frozenset[str] = frozenset(
    {
        "waf-gateway",
        "shop",
        "web",
        "worker",
        "worker-telegram",
        "scheduler",
        "waf-panel",
        "event-sink",
        "waf-publisher",
    }
)

# Never restartable, whatever the configuration says. Kept as a second, explicit guard so that a
# future edit of RESTART_ALLOW_LIST cannot silently add one of these.
RESTART_DENY_LIST: frozenset[str] = frozenset(
    {
        "cloudflared",
        "socket-proxy",
        "infra-status",
        "infra-admin",
        "mgmt-gateway",
        "db",
        "redis",
        "waf-redis",
        "waf-db",
        "migrate",
        "panels-migrate",
    }
)

DEFAULT_DOCKER_PROXY_URL = "http://socket-proxy:2375"
DEFAULT_COMPOSE_PROJECT = "platform"
DEFAULT_HOST_STATUS_DIR = "/host-status"
# Contract section 2: INFRA_ALLOW_RESTARTS defaults to 1 (owner decision D2).
DEFAULT_ALLOW_RESTARTS = "1"

TOKEN_FILE_MAX_BYTES = 4096
TOKEN_MIN_LENGTH = 16

# Compose project names: lowercase letters, digits, dashes and underscores, starting alphanumeric.
PROJECT_RE = re.compile(r"\A[a-z0-9][a-z0-9_-]{0,62}\Z")
# Strict service-name pattern used before any lookup (allow-list entries all match it).
SERVICE_RE = re.compile(r"\A[a-z0-9][a-z0-9-]{0,62}\Z")
# A bearer token goes into an HTTP header: visible ASCII only, no whitespace.
_TOKEN_RE = re.compile(r"\A[\x21-\x7e]+\Z")


class ConfigError(RuntimeError):
    """Raised when the sidecar cannot start. Messages never contain secret values."""


@dataclass(frozen=True)
class Settings:
    docker_proxy_url: str
    compose_project: str
    allow_restarts: bool
    restart_allow: frozenset[str]
    host_status_dir: str
    token: str = field(repr=False)
    # Optional second token that authorises GET /metrics only (D9: Prometheus never holds the token
    # that can restart services). None = /metrics accepts the main token only.
    metrics_token: str | None = field(default=None, repr=False)


def _read_token(path: str, var: str = "INFRA_STATUS_TOKEN_FILE") -> str:
    if not path:
        raise ConfigError(f"{var} is required")
    try:
        with open(path, "rb") as fh:
            raw = fh.read(TOKEN_FILE_MAX_BYTES + 1)
    except OSError as exc:
        raise ConfigError(f"{var} cannot be read ({type(exc).__name__})") from None
    if len(raw) > TOKEN_FILE_MAX_BYTES:
        raise ConfigError(f"{var} is too large")
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        raise ConfigError(f"{var} must contain ASCII only") from None
    # Strip exactly one trailing newline (LF or CRLF), nothing else.
    if text.endswith("\r\n"):
        text = text[:-2]
    elif text.endswith("\n"):
        text = text[:-1]
    if not _TOKEN_RE.match(text):
        raise ConfigError(f"{var} must hold one token without whitespace")
    if len(text) < TOKEN_MIN_LENGTH:
        raise ConfigError(f"{var} token must be at least {TOKEN_MIN_LENGTH} characters")
    return text


def _docker_url(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError("DOCKER_PROXY_URL must be an http(s) URL with a host")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ConfigError("DOCKER_PROXY_URL must not contain credentials, a query or a fragment")
    return value.rstrip("/")


def _restart_allow(value: str | None) -> frozenset[str]:
    """Unset or blank -> the full constant; otherwise the intersection with the constant."""
    base = RESTART_ALLOW_LIST - RESTART_DENY_LIST
    if value is None or not value.strip():
        return base
    wanted = {item.strip() for item in value.split(",") if item.strip()}
    return frozenset(wanted) & base


def load_settings(environ: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if environ is None else environ
    project = env.get("COMPOSE_PROJECT", DEFAULT_COMPOSE_PROJECT)
    if not PROJECT_RE.match(project):
        raise ConfigError("COMPOSE_PROJECT is not a valid Compose project name")
    host_dir = env.get("HOST_STATUS_DIR", DEFAULT_HOST_STATUS_DIR)
    if not host_dir or not os.path.isabs(host_dir):
        raise ConfigError("HOST_STATUS_DIR must be an absolute path")
    return Settings(
        docker_proxy_url=_docker_url(env.get("DOCKER_PROXY_URL", DEFAULT_DOCKER_PROXY_URL)),
        compose_project=project,
        allow_restarts=env.get("INFRA_ALLOW_RESTARTS", DEFAULT_ALLOW_RESTARTS).strip() == "1",
        restart_allow=_restart_allow(env.get("INFRA_RESTART_ALLOW")),
        host_status_dir=host_dir,
        token=_read_token(env.get("INFRA_STATUS_TOKEN_FILE", "")),
        metrics_token=_metrics_token(env.get("INFRA_STATUS_METRICS_TOKEN_FILE", "")),
    )


def _metrics_token(path: str) -> str | None:
    """Unset or blank -> None; otherwise the same rules as the main token."""
    if not path.strip():
        return None
    return _read_token(path, "INFRA_STATUS_METRICS_TOKEN_FILE")
