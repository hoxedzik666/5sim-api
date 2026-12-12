"""Panel configuration from the environment (INFRA_V2_CONTRACTS section 2).

Secrets are read only from the file named by `<NAME>_FILE` (Compose file secrets mounted at
`/run/secrets/<name>`); a plain `<NAME>` environment variable is never consulted. In production
(`PANELS_ENV` unset or `production`) a missing required secret stops the process at start-up with
the variable *name* only. Values are never logged, printed or put into exception messages.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy.engine import URL

log = logging.getLogger(__name__)

#: Upper bound for a secret file: keys and passwords are short; anything bigger is a mistake.
MAX_SECRET_BYTES = 16384

#: Compose project names (same rule as infra-status `COMPOSE_PROJECT`).
_PROJECT_RE = re.compile(r"\A[a-z0-9][a-z0-9_-]{0,62}\Z")

#: Secret names understood by the panels (the `*_FILE` env var names without the suffix).
SECRET_NAMES = (
    "DB_PASSWORD",
    "REDIS_PASSWORD",
    "SECRET_KEY",
    "FERNET_KEY",
    "SIGNING_KEY",
    "INFRA_STATUS_TOKEN",
)


class ConfigError(RuntimeError):
    """Configuration problem. The message names variables, never their values."""


def read_secret(name: str, environ: Mapping[str, str] | None = None) -> str | None:
    """Return the content of the file named by `<name>_FILE`, without the trailing newline.

    None when the variable is unset. Raises ConfigError (name only) when the file cannot be read,
    is empty or is suspiciously large.
    """
    env = os.environ if environ is None else environ
    path = env.get(f"{name}_FILE", "").strip()
    if not path:
        return None
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_SECRET_BYTES + 1)
    except OSError as exc:
        raise ConfigError(f"{name}_FILE cannot be read ({type(exc).__name__})") from None
    if len(raw) > MAX_SECRET_BYTES:
        raise ConfigError(f"{name}_FILE is larger than {MAX_SECRET_BYTES} bytes")
    try:
        value = raw.decode("utf-8").rstrip("\r\n")
    except UnicodeDecodeError:
        raise ConfigError(f"{name}_FILE is not UTF-8 text") from None
    if not value.strip():
        raise ConfigError(f"{name}_FILE is empty")
    return value


def _flag(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{name} must be 0 or 1")


def _int(env: Mapping[str, str], name: str, default: int, lo: int, hi: int) -> int:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        raise ConfigError(f"{name} must be an integer") from None
    if not lo <= value <= hi:
        raise ConfigError(f"{name} must be between {lo} and {hi}")
    return value


@dataclass(frozen=True)
class PanelConfig:
    """Everything a panel process needs. Secret fields are excluded from repr()."""

    env: str = "production"
    db_host: str = "localhost"
    db_port: int = 5432
    db_name: str = "waf"
    db_user: str = "waf_panel"
    db_password: str | None = field(default=None, repr=False)
    redis_host: str | None = None
    redis_port: int = 6379
    redis_user: str | None = None
    redis_password: str | None = field(default=None, repr=False)
    secret_key: str | None = field(default=None, repr=False)
    fernet_keys: tuple[str, ...] = field(default=(), repr=False)
    signing_key_pem: str | None = field(default=None, repr=False)
    infra_status_token: str | None = field(default=None, repr=False)
    waf_key_id: str | None = None
    trusted_proxies: int = 0
    require_client_cert: bool = True
    base_url: str = ""
    infra_status_url: str = ""
    heartbeat_file: str = "/tmp/heartbeat"  # noqa: S108 - tmpfs in the container (contract section 1)  # nosec B108
    payload_cache_role: str = "owner"
    #: Compose project (top-level `name:`) the infra admin compares networks for; infra-status has
    #: the same variable. Docker prefixes network names with it.
    compose_project: str = "platform"
    #: Extra Flask settings (tests only); never read from the environment.
    flask_overrides: Mapping[str, Any] = field(default_factory=dict, repr=False)

    @property
    def production(self) -> bool:
        return self.env == "production"

    @property
    def testing(self) -> bool:
        return self.env == "test"

    def database_url(self) -> URL:
        """SQLAlchemy URL; its str()/repr() masks the password."""
        return URL.create(
            "postgresql+psycopg2",
            username=self.db_user,
            password=self.db_password,
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        )

    def with_overrides(self, **kwargs: Any) -> PanelConfig:
        return replace(self, **kwargs)


def load_config(
    required: Iterable[str] = (),
    environ: Mapping[str, str] | None = None,
) -> PanelConfig:
    """Build a PanelConfig from the environment.

    `required` lists secret names (from SECRET_NAMES) the calling process cannot run without. In
    production a missing one raises ConfigError. Outside production (`PANELS_ENV=development` or
    `test`), SECRET_KEY and FERNET_KEY fall back to random per-process values with a warning, so a
    developer can start a panel without creating files; other secrets stay missing.
    """
    env = os.environ if environ is None else environ
    mode = (env.get("PANELS_ENV") or "production").strip().lower()
    if mode not in {"production", "development", "test"}:
        raise ConfigError("PANELS_ENV must be production, development or test")

    values = {name: read_secret(name, env) for name in SECRET_NAMES}
    missing = [name for name in required if not values.get(name)]
    if missing:
        if mode == "production":
            raise ConfigError("missing secrets: " + ", ".join(f"{n}_FILE" for n in missing))
        for name in missing:
            if name == "SECRET_KEY":
                values[name] = secrets.token_urlsafe(48)
            elif name == "FERNET_KEY":
                from cryptography.fernet import Fernet

                values[name] = Fernet.generate_key().decode()
            else:
                log.warning("%s_FILE is not set (%s mode)", name, mode)
                continue
            log.warning("%s_FILE is not set: using an ephemeral value (%s mode only)", name, mode)

    fernet_keys = tuple(
        line.strip() for line in (values.get("FERNET_KEY") or "").splitlines() if line.strip()
    )
    payload_role = (env.get("PAYLOAD_CACHE_ROLE") or "owner").strip()
    if payload_role not in {"owner", "operator"}:
        raise ConfigError("PAYLOAD_CACHE_ROLE must be owner or operator")
    project = (env.get("COMPOSE_PROJECT") or "platform").strip()
    if not _PROJECT_RE.match(project):
        raise ConfigError("COMPOSE_PROJECT is not a valid Compose project name")
    key_id = (env.get("WAF_KEY_ID") or "").strip() or None
    if key_id is not None and not _valid_key_id(key_id):
        raise ConfigError("WAF_KEY_ID must match [A-Za-z0-9_-]{1,32}")

    return PanelConfig(
        env=mode,
        db_host=(env.get("DB_HOST") or "localhost").strip(),
        db_port=_int(env, "DB_PORT", 5432, 1, 65535),
        db_name=(env.get("DB_NAME") or "waf").strip(),
        db_user=(env.get("DB_USER") or "waf_panel").strip(),
        db_password=values["DB_PASSWORD"],
        redis_host=(env.get("REDIS_HOST") or "").strip() or None,
        redis_port=_int(env, "REDIS_PORT", 6379, 1, 65535),
        redis_user=(env.get("REDIS_USER") or "").strip() or None,
        redis_password=values["REDIS_PASSWORD"],
        secret_key=values["SECRET_KEY"],
        fernet_keys=fernet_keys,
        signing_key_pem=values["SIGNING_KEY"],
        infra_status_token=values["INFRA_STATUS_TOKEN"],
        waf_key_id=key_id,
        trusted_proxies=_int(env, "TRUSTED_PROXIES", 0, 0, 5),
        require_client_cert=_flag(env, "REQUIRE_CLIENT_CERT", True),
        base_url=(env.get("PANEL_BASE_URL") or "").strip().rstrip("/"),
        infra_status_url=(env.get("INFRA_STATUS_URL") or "").strip().rstrip("/"),
        heartbeat_file=(env.get("HEARTBEAT_FILE") or "/tmp/heartbeat").strip(),  # noqa: S108 - tmpfs default  # nosec B108
        payload_cache_role=payload_role,
        compose_project=project,
    )


def _valid_key_id(value: str) -> bool:
    return re.fullmatch(r"[A-Za-z0-9_-]{1,32}", value) is not None
