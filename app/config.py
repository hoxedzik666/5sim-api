import os
from urllib.parse import quote, urlsplit

from dotenv import load_dotenv

load_dotenv()


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    return int(raw) if raw not in (None, "") else default


def _database_url() -> str:
    if os.getenv("DATABASE_URL"):
        return os.environ["DATABASE_URL"]
    user = quote(os.getenv("POSTGRES_USER", "appuser"), safe="")
    password = quote(os.getenv("POSTGRES_PASSWORD", "password"), safe="")
    host = os.getenv("POSTGRES_HOST", "db")
    port = os.getenv("POSTGRES_PORT", "5432")
    name = os.getenv("POSTGRES_DB", "appdb")
    return f"postgresql+psycopg2://{user}:{password}@{host}:{port}/{name}"


def _queue_name(database_url: str) -> str:
    """One queue per database, so two installs sharing a Redis never run each other's jobs."""
    if os.getenv("RQ_QUEUE"):
        return os.environ["RQ_QUEUE"]
    name = database_url.rsplit("/", 1)[-1].split("?", 1)[0] or "default"
    return f"hub-{name}"


def _redis_url() -> str:
    if os.getenv("REDIS_URL"):
        return os.environ["REDIS_URL"]
    password = os.getenv("REDIS_PASSWORD", "")
    auth = f":{quote(password, safe='')}@" if password else ""
    return f"redis://{auth}{os.getenv('REDIS_HOST', 'redis')}:{os.getenv('REDIS_PORT', '6379')}/0"


HUB_ROLES = ("panel", "shop", "bot")
MONERO_NETWORKS = ("stagenet", "testnet", "mainnet")


def valid_http_base_url(value: str, *, origin_only: bool = False, https_only: bool = False) -> bool:
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 or c in "\\?#\x7f" for c in value):
        return False
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return False
    host = parts.hostname
    if not host or not host.isascii() or "%" in host:
        return False
    authority = f"[{host}]" if ":" in host else host
    if port is not None:
        authority += f":{port}"
    return (
        parts.scheme in (("https",) if https_only else ("http", "https"))
        and parts.netloc.lower() == authority
        and port != 0
        and (not origin_only or parts.path in ("", "/"))
    )


class Config:
    APP_ENV = os.getenv("FLASK_ENV", "production")
    DEBUG = _bool("FLASK_DEBUG", False)
    TESTING = False

    SECRET_KEY = os.getenv("FLASK_SECRET_KEY", "")
    APP_ENCRYPTION_KEY = os.getenv("APP_ENCRYPTION_KEY", "")
    BOOTSTRAP_PASSWORD = os.getenv("PANEL_PASSWORD", "")
    BOOTSTRAP_EMAIL = os.getenv("ADMIN_EMAIL", "admin@localhost")

    SQLALCHEMY_DATABASE_URI = _database_url()
    # Sessions run in UTC so timestamps round-trip through forms and exports without a server-dependent offset.
    # hide_parameters: a failed statement's bound values (addresses, tx hashes, token hashes) must not
    # reach exception text, which ends up in jobs.error and alert notifications.
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True, "hide_parameters": True,
                                 "connect_args": {"connect_timeout": 5, "options": "-c timezone=UTC"}}
    REDIS_URL = _redis_url()
    RQ_QUEUE = _queue_name(SQLALCHEMY_DATABASE_URI)

    PERMANENT_SESSION_LIFETIME = _int("SESSION_LIFETIME_HOURS", 8) * 3600
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE", APP_ENV == "production")
    SESSION_COOKIE_NAME = "hub_session"
    ENABLE_HSTS = _bool("ENABLE_HSTS", False)
    TRUSTED_PROXIES = _int("TRUSTED_PROXIES", 0)

    WTF_CSRF_TIME_LIMIT = None
    # Default True (production). Can be disabled by env only for local HTTP testing behind a proxy
    # that reports https (e.g. the v2test browse on http://shop.localhost:8088), where the browser's
    # Referer is http:// and would never match the https host the app sees.
    WTF_CSRF_SSL_STRICT = _bool("WTF_CSRF_SSL_STRICT", True)

    LOGIN_MAX_ATTEMPTS = 5  # per account
    LOGIN_IP_MAX_ATTEMPTS = _int("LOGIN_IP_MAX_ATTEMPTS", 30)  # per client IP (shared behind NAT/proxy)
    LOGIN_WINDOW_SEC = 300

    # Process role (stage 7, ADR-012). "panel": the owner's panel, API and buyer pages, as before.
    # "shop": the public Client Hub only (catalogue, contact, /d/* buyer pages, health) - no panel,
    # no /api/v1, no login: those routes do not exist in that process. One code base, two processes.
    HUB_ROLE = os.getenv("HUB_ROLE", "panel").strip().lower()

    PAYMENTS_ENABLED = _bool("PAYMENTS_ENABLED", False)
    MONERO_NETWORK = os.getenv("MONERO_NETWORK", "").strip().lower() or "stagenet"
    MONERO_AMOUNT_WITNESS = _bool("MONERO_AMOUNT_WITNESS", False)
    MONEROPAY_URL = os.getenv("MONEROPAY_URL", "")
    MONERO_NODES_FILE = os.getenv("MONERO_NODES_FILE", "")
    MONERO_TOR_SOCKS = os.getenv("MONERO_TOR_SOCKS", "")
    MONERO_SECRETS_DIR = os.getenv("MONERO_SECRETS_DIR", "/run/secrets")
    MONERO_NODE_TIMEOUT_SEC = _int("MONERO_NODE_TIMEOUT_SEC", 30)
    MONERO_NODE_MAX_BYTES = _int("MONERO_NODE_MAX_BYTES", 4_194_304)
    BOT_TELEGRAM_TOKEN = os.getenv("BOT_TELEGRAM_TOKEN", "")

    # Delivery links (ADR-009). PUBLIC_BASE_URL is the public address buyers see, e.g. https://shop.example.com
    PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")
    DELIVERY_IP_MAX_REQUESTS = _int("DELIVERY_IP_MAX_REQUESTS", 60)  # per client IP per window, all /d/* requests
    DELIVERY_TOKEN_MAX_REQUESTS = _int("DELIVERY_TOKEN_MAX_REQUESTS", 30)  # per link per window
    DELIVERY_WINDOW_SEC = 300
    # Client Hub (HUB_ROLE=shop): read-only pages, so a looser per-IP budget than /d/*.
    SHOP_IP_MAX_REQUESTS = _int("SHOP_IP_MAX_REQUESTS", 120)
    SHOP_WINDOW_SEC = 300
    # Machine link endpoint POST /api/v1/external/links (stage F): per client IP and per API token.
    API_TOKEN_IP_MAX_FAILURES = _int("API_TOKEN_IP_MAX_FAILURES", 20)  # failed token checks per client IP
    API_TOKEN_MAX_REQUESTS = _int("API_TOKEN_MAX_REQUESTS", 60)
    API_TOKEN_WINDOW_SEC = _int("API_TOKEN_WINDOW_SEC", 300)
    MFA_STAGE_MAX_AGE = 300

    SMTP_HOST = os.getenv("SMTP_HOST", "")
    SMTP_PORT = _int("SMTP_PORT", 587)
    SMTP_USER = os.getenv("SMTP_USER", "")
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
    SMTP_FROM = os.getenv("SMTP_FROM", "")
    SMTP_STARTTLS = _bool("SMTP_STARTTLS", True)

    BACKUP_DIR = os.getenv("BACKUP_DIR", os.path.join(os.path.dirname(os.path.dirname(__file__)), "backups"))
    OUTBOUND_TIMEOUT_SEC = _int("OUTBOUND_TIMEOUT_SEC", 10)

    # Stage D — Telegram account delivery (ADR-011)
    FIVESIM_API_KEY: str = os.getenv("FIVESIM_API_KEY", "")
    TELEGRAM_API_ID: str = os.getenv("TELEGRAM_API_ID", "")
    TELEGRAM_API_HASH: str = os.getenv("TELEGRAM_API_HASH", "")
    # Only directory session files may be imported from (created on demand, mode 0700).
    SESSIONS_DIR = os.getenv("SESSIONS_DIR") or os.path.join(os.path.dirname(os.path.dirname(__file__)), "sessions")

    def validate(self) -> None:
        if not self.SECRET_KEY:
            raise RuntimeError("FLASK_SECRET_KEY is required — set it in .env")
        if self.DEBUG and self.APP_ENV == "production":
            raise RuntimeError("FLASK_DEBUG cannot be enabled in production (FLASK_ENV=production)")
        if self.HUB_ROLE not in HUB_ROLES:
            raise RuntimeError(f"HUB_ROLE must be one of {', '.join(HUB_ROLES)}")
        if self.MONERO_NETWORK not in MONERO_NETWORKS:
            raise RuntimeError(f"MONERO_NETWORK must be one of {', '.join(MONERO_NETWORKS)}")
        if self.PAYMENTS_ENABLED is True and self.MONERO_NETWORK == "mainnet":
            raise RuntimeError("Mainnet payments require implemented amount-witness verification and persisted subaddress indices")
        if (self.PAYMENTS_ENABLED is True or self.HUB_ROLE == "bot") and not valid_http_base_url(
            self.PUBLIC_BASE_URL, https_only=self.APP_ENV == "production"
        ):
            raise RuntimeError("Payments and HUB_ROLE=bot require a valid PUBLIC_BASE_URL (HTTPS in production)")
        if self.MONEROPAY_URL and not valid_http_base_url(self.MONEROPAY_URL, origin_only=True):
            raise RuntimeError("MONEROPAY_URL must be an HTTP(S) origin without credentials")
        if self.HUB_ROLE == "shop":
            # The shop never signs anyone in; a separate cookie name keeps it from ever reading a
            # panel session that a browser sends to the same host on another port.
            self.SESSION_COOKIE_NAME = "hub_shop_session"
        if self.HUB_ROLE == "bot":
            if not self.APP_ENCRYPTION_KEY:
                raise RuntimeError("APP_ENCRYPTION_KEY is required for HUB_ROLE=bot")
            self.SESSION_COOKIE_NAME = "hub_bot_session"


class TestConfig(Config):
    TESTING = True
    PAYMENTS_ENABLED = False
    MONERO_NETWORK = "stagenet"
    MONERO_AMOUNT_WITNESS = False
    MONEROPAY_URL = ""
    MONERO_NODES_FILE = ""
    MONERO_TOR_SOCKS = ""
    MONERO_SECRETS_DIR = "/run/secrets"
    MONERO_NODE_TIMEOUT_SEC = 30
    MONERO_NODE_MAX_BYTES = 4_194_304
    BOT_TELEGRAM_TOKEN = ""
    HUB_ROLE = "panel"  # tests build a "shop" app explicitly (tests/test_shop.py)
    APP_ENV = "testing"
    SECRET_KEY = "test-secret-key-0123456789abcdef0123456789"
    APP_ENCRYPTION_KEY = ""
    SESSION_COOKIE_SECURE = False
    WTF_CSRF_ENABLED = True
    BOOTSTRAP_PASSWORD = ""
    SQLALCHEMY_DATABASE_URI = os.getenv("TEST_DATABASE_URL") or _database_url().rsplit("/", 1)[0] + "/" + (
        os.getenv("POSTGRES_DB", "appdb") + "_test"
    )
    RQ_QUEUE = _queue_name(SQLALCHEMY_DATABASE_URI)
    BACKUP_DIR = "/nonexistent-backup-dir"
    # Under a character device: no one can create it, not even root (tests point it at tmp_path when needed).
    SESSIONS_DIR = "/dev/null/hub-sessions"
