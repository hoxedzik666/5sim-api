import os
from urllib.parse import quote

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
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True, "connect_args": {"connect_timeout": 5, "options": "-c timezone=UTC"}}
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
    WTF_CSRF_SSL_STRICT = True

    LOGIN_MAX_ATTEMPTS = 5  # per account
    LOGIN_IP_MAX_ATTEMPTS = _int("LOGIN_IP_MAX_ATTEMPTS", 30)  # per client IP (shared behind NAT/proxy)
    LOGIN_WINDOW_SEC = 300

    # Delivery links (ADR-009). PUBLIC_BASE_URL is the public address buyers see, e.g. https://shop.example.com
    PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")
    DELIVERY_IP_MAX_REQUESTS = _int("DELIVERY_IP_MAX_REQUESTS", 60)  # per client IP per window, all /d/* requests
    DELIVERY_TOKEN_MAX_REQUESTS = _int("DELIVERY_TOKEN_MAX_REQUESTS", 30)  # per link per window
    DELIVERY_WINDOW_SEC = 300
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


class TestConfig(Config):
    TESTING = True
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
    SESSIONS_DIR = "/nonexistent-sessions-dir"  # tests point this at a tmp_path when they need it
