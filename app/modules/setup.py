"""First-run setup wizard (/setup).

Available only while the `users` table is empty; every route answers 404 as soon as any user exists.
The operator proves access to the server with a one-time code printed by `flask setup code` (only its
SHA-256 is kept in Redis, 30 minutes, single use), chooses the first admin's e-mail, name and password,
reviews the environment checks and finishes; TOTP enrolment (auth.mfa) is the mandatory last step.

Secrets are generated before boot by `scripts/setup_env.py`: FLASK_SECRET_KEY is required to start the
app at all, so the wizard only verifies the configuration and never displays a secret value.
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import logging
import secrets
import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from flask import Blueprint, abort, current_app, redirect, render_template, request, session, url_for
from sqlalchemy import text

from app.common import audit, crypto, ratelimit
from app.common.auth import hash_password, password_problem, role
from app.common.errors import ApiError
from app.common.validation import F, validate
from app.extensions import db, get_redis
from app.models import User

log = logging.getLogger(__name__)

bp = Blueprint("setup", __name__, url_prefix="/setup")

CODE_TTL_SEC = 30 * 60
STAGE_MAX_AGE_SEC = 30 * 60
SETUP_LOCK_KEY = 0x5E7A0001  # pg_advisory_xact_lock: one wizard finish at a time
# Crockford base32: no I, L, O, U, so the code survives being read aloud or typed from a terminal.
CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_CODE_ALIASES = str.maketrans({"O": "0", "I": "1", "L": "1"})
REDIS_PROBE_TIMEOUT_SEC = 1.0

_PLACEHOLDER_KEYS = {
    "change-me", "changeme", "change_me", "change-this", "replace-me", "secret", "secret-key", "secretkey",
    "dev", "development", "test", "testing", "password", "flask-secret-key", "your-secret-key",
}


# ── one-time code ───────────────────────────────────────────────────────────
def code_key() -> str:
    return f"setup:code:{current_app.config['RQ_QUEUE']}"


def normalise_code(raw: str) -> str:
    return "".join(ch for ch in (raw or "").upper() if ch not in "- \t").translate(_CODE_ALIASES)[:64]


def _digest(code: str) -> str:
    return hashlib.sha256(normalise_code(code).encode()).hexdigest()


def generate_code() -> str:
    """Store a new one-time code (hash only, overwriting any previous one) and return it for the operator."""
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(12))
    get_redis().set(code_key(), _digest(raw), ex=CODE_TTL_SEC)
    return "-".join(raw[i:i + 4] for i in range(0, 12, 4))


def consume_code(candidate: str) -> bool:
    """True once for the right code: a match deletes it, and only the request whose DELETE removed it wins."""
    stored = get_redis().get(code_key())
    if not stored or not candidate:
        return False
    stored_hex = stored.decode() if isinstance(stored, bytes) else str(stored)
    if not hmac.compare_digest(stored_hex, _digest(candidate)):
        return False
    return int(get_redis().delete(code_key())) == 1


# ── gate and session stages ─────────────────────────────────────────────────
def users_exist() -> bool:
    return bool(db.session.execute(text("SELECT EXISTS(SELECT 1 FROM users)")).scalar())


@bp.before_request
def _only_without_users():
    try:
        present = users_exist()
    except Exception:
        db.session.rollback()
        log.error("setup: cannot tell whether users exist (database unavailable or not migrated)")
        abort(503)
    if present:
        abort(404)


def _stage_ok() -> bool:
    started = session.get("setup_at")
    return isinstance(started, (int, float)) and 0 <= time.time() - started <= STAGE_MAX_AGE_SEC


def _pending_admin() -> dict[str, str] | None:
    token = session.get("setup_admin")
    if not isinstance(token, str):
        return None
    try:
        data = json.loads(crypto.decrypt(token))
    except (crypto.InvalidToken, ValueError):
        session.pop("setup_admin", None)
        return None
    if not isinstance(data, dict) or not all(isinstance(data.get(k), str) for k in ("email", "display_name", "password_hash")):
        session.pop("setup_admin", None)
        return None
    return data


def _ip() -> str:
    return request.remote_addr or "unknown"


# ── environment checks ──────────────────────────────────────────────────────
def _check(key: str, state: str, variant: str) -> dict[str, str]:
    return {"key": key, "state": state, "detail": f"setup.check.{key}.{variant}"}


def _migration_heads() -> set[str]:
    from alembic.script import ScriptDirectory

    directory = current_app.extensions["migrate"].directory
    return set(ScriptDirectory(directory).get_heads())


def _url_has_credentials(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return bool(parts.password or parts.username)
    except ValueError:
        return False


def _probe_redis_auth(url: str) -> str:
    """Ask the configured Redis host, without credentials, whether it answers PING.

    Returns "required" (NOAUTH), "open" (PONG without credentials) or "unreachable". The URL and any
    password stay inside this function: nothing here is logged or returned except the verdict.
    """
    import redis
    from redis.exceptions import AuthenticationError, ResponseError

    try:
        parts = urlsplit(url)
        if parts.scheme not in {"redis", "rediss"} or not parts.hostname:
            return "unreachable"
        host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
        netloc = f"{host}:{parts.port}" if parts.port else host
        bare = urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    except ValueError:
        return "unreachable"
    client = redis.Redis.from_url(bare, socket_timeout=REDIS_PROBE_TIMEOUT_SEC,
                                  socket_connect_timeout=REDIS_PROBE_TIMEOUT_SEC)
    try:
        client.ping()
        return "open"
    except AuthenticationError:  # NOAUTH (a subclass of ConnectionError, so it must come first)
        return "required"
    except ResponseError as exc:
        return "required" if "NOAUTH" in str(exc).upper() else "unreachable"
    except Exception:
        return "unreachable"
    finally:
        with contextlib.suppress(Exception):  # best-effort close of a probe connection
            client.close()


def _secret_key_weak(key: str) -> bool:
    cfg = current_app.config
    lowered = key.strip().lower()
    if len(key) < 32 or len(set(key)) < 8:
        return True
    if lowered in _PLACEHOLDER_KEYS or "change-me" in lowered or "changeme" in lowered:
        return True
    return lowered.startswith("test-secret-key") and not cfg.get("TESTING")


def run_checks() -> list[dict[str, str]]:
    """Environment checks shown on the welcome and security steps. Details are i18n keys, never values."""
    cfg = current_app.config
    production = cfg.get("APP_ENV") == "production"
    checks: list[dict[str, str]] = []

    db_ok = True
    try:
        db.session.execute(text("SELECT 1"))
        checks.append(_check("database", "ok", "ok"))
    except Exception:
        db.session.rollback()
        db_ok = False
        checks.append(_check("database", "error", "error"))

    if db_ok:
        try:
            current = set(db.session.scalars(text("SELECT version_num FROM alembic_version")).all())
            heads = _migration_heads()
            checks.append(_check("migrations", "ok", "ok") if current == heads else _check("migrations", "warning", "outdated"))
        except Exception:
            db.session.rollback()
            checks.append(_check("migrations", "warning", "unknown"))
    else:
        checks.append(_check("migrations", "warning", "unknown"))

    try:
        get_redis().ping()
        checks.append(_check("redis", "ok", "ok"))
    except Exception:
        checks.append(_check("redis", "error", "error"))

    has_credentials = _url_has_credentials(cfg.get("REDIS_URL", ""))
    probe = _probe_redis_auth(cfg.get("REDIS_URL", ""))
    if probe == "required":
        checks.append(_check("redis_auth", "ok", "required") if has_credentials
                      else _check("redis_auth", "error", "credentials_missing"))
    elif probe == "open":
        checks.append(_check("redis_auth", "warning", "open_production") if production
                      else _check("redis_auth", "info", "open_dev"))
    else:
        checks.append(_check("redis_auth", "warning", "unknown"))

    if not _secret_key_weak(cfg.get("SECRET_KEY") or ""):
        checks.append(_check("secret_key", "ok", "ok"))
    else:
        checks.append(_check("secret_key", "error" if production else "warning", "weak"))

    enc = cfg.get("APP_ENCRYPTION_KEY") or ""
    if not enc:
        checks.append(_check("encryption_key", "warning", "missing"))
    else:
        from cryptography.fernet import Fernet

        try:
            Fernet(enc.encode())
            checks.append(_check("encryption_key", "ok", "ok"))
        except Exception:
            checks.append(_check("encryption_key", "error", "invalid"))

    if cfg.get("SESSION_COOKIE_SECURE"):
        checks.append(_check("cookie_secure", "ok", "ok"))
    elif production:
        checks.append(_check("cookie_secure", "warning", "insecure_production"))
    else:
        checks.append(_check("cookie_secure", "info", "insecure_dev"))

    checks.append(_check("public_url", "ok", "ok") if cfg.get("PUBLIC_BASE_URL") else _check("public_url", "warning", "missing"))
    checks.append(_check("bootstrap_password", "warning", "set") if cfg.get("BOOTSTRAP_PASSWORD")
                  else _check("bootstrap_password", "ok", "ok"))
    checks.append(_check("debug", "warning", "enabled") if cfg.get("DEBUG") else _check("debug", "ok", "ok"))
    return checks


def _blocking(checks: list[dict[str, str]]) -> bool:
    return any(c["state"] == "error" for c in checks)


# ── routes ──────────────────────────────────────────────────────────────────
@bp.route("/", methods=["GET", "POST"])
def welcome():
    error, status = None, 200
    if request.method == "POST":
        try:
            allowed = ratelimit.hit(f"setup:ip:{_ip()}")
            if not allowed:
                error, status = "setup.error.locked", 429
            elif consume_code(request.form.get("code", "")):
                session.clear()
                session["setup_at"] = time.time()
                return redirect(url_for("setup.admin"))
            else:
                # Same answer for a wrong, expired or never-generated code.
                error, status = "setup.error.code_invalid", 401
        except ratelimit.LimiterUnavailable:
            error, status = "setup.error.unavailable", 503
        except Exception as exc:  # Redis failed after the limiter succeeded
            log.error("setup: code check failed: %s", type(exc).__name__)
            error, status = "setup.error.unavailable", 503
    return render_template("setup/welcome.html", step=1, checks=run_checks(), error=error,
                           code_ttl_minutes=CODE_TTL_SEC // 60), status


@bp.route("/admin", methods=["GET", "POST"])
def admin():
    if not _stage_ok():
        return redirect(url_for("setup.welcome"))
    pending = _pending_admin() or {}
    values = {"display_name": pending.get("display_name", ""), "email": pending.get("email", "")}
    errors: dict[str, str] = {}
    if request.method == "POST":
        form = request.form
        values = {"display_name": form.get("display_name", "").strip()[:200], "email": form.get("email", "").strip()[:300]}
        cleaned: dict[str, Any] = {}
        try:
            cleaned = validate(values, {"display_name": F("str", required=True, max_len=120),
                                        "email": F("email", required=True)})
        except ApiError as exc:
            errors.update(exc.fields)
        if "email" in cleaned and len(cleaned["email"]) > 254:
            errors["email"] = "too_long"
        password = form.get("password", "")
        confirm = form.get("confirm_password", "")
        if not password:
            errors["password"] = "required"
        else:
            problem = password_problem(password)
            if problem:
                errors["password"] = problem
            elif not confirm:
                errors["confirm_password"] = "required"
            elif not hmac.compare_digest(password.encode(), confirm.encode()):
                errors["confirm_password"] = "passwords_differ"
        if not errors:
            session["setup_admin"] = crypto.encrypt(json.dumps({
                "email": cleaned["email"], "display_name": cleaned["display_name"],
                "password_hash": hash_password(password),
            }))
            return redirect(url_for("setup.security"))
    return render_template("setup/admin.html", step=2, values=values, errors=errors), (422 if errors else 200)


def _require_stages():
    if not _stage_ok():
        return None, redirect(url_for("setup.welcome"))
    pending = _pending_admin()
    if pending is None:
        return None, redirect(url_for("setup.admin"))
    return pending, None


def _render_security(pending: dict[str, str], checks: list[dict[str, str]], error: str | None, status: int = 200):
    return render_template("setup/security.html", step=3, checks=checks, blocking=_blocking(checks),
                           admin={"email": pending["email"], "display_name": pending["display_name"]},
                           error=error), status


@bp.route("/security")
def security():
    pending, back = _require_stages()
    if back is not None:
        return back
    assert pending is not None
    return _render_security(pending, run_checks(), None)


@bp.route("/finish", methods=["POST"])
def finish():
    pending, back = _require_stages()
    if back is not None:
        return back
    assert pending is not None
    checks = run_checks()
    if _blocking(checks):
        return _render_security(pending, checks, "setup.error.blocking", 409)

    db.session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": SETUP_LOCK_KEY})
    if users_exist():  # someone finished first while we waited for the lock
        db.session.rollback()
        session.clear()
        abort(404)
    user = User(email=pending["email"], display_name=pending["display_name"], password_hash=pending["password_hash"],
                is_active_flag=True, must_change_password=False, session_version=1, mfa_secret_enc=None)
    user.roles = [role("admin")]
    db.session.add(user)
    db.session.flush()
    audit.record("user.created", "user", user.id, {"role": "admin", "via": "setup_wizard"}, actor_label="setup")
    audit.record("setup.completed", "user", user.id,
                 {"warnings": [c["key"] for c in checks if c["state"] == "warning"]}, actor_label="setup")
    db.session.commit()
    try:
        get_redis().delete(code_key())  # an unused newer code must not outlive setup
    except Exception:
        log.warning("setup: could not remove the setup code key")

    session.clear()
    session["pre_uid"] = user.id
    session["pre_at"] = time.time()
    return redirect(url_for("auth.mfa"))
