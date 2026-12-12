"""First-run setup wizard (/setup): create the first owner from the browser.

Mirrors the Delivery Hub wizard (`app/modules/setup.py`) so the panels share its security bar:

- Available only while the panel schema has zero users; every route redirects to the login page as
  soon as any user exists (the empty-users gate). The mgmt-gateway mTLS client-cert gate and the
  security headers still run first (they are registered before this blueprint in `create_panel_app`).
- The operator proves access to the server with a one-time code printed by
  `python -m panels.<panel>.cli setup-code`; only its SHA-256 is kept in Redis (30 minutes, single
  use). The code gate is step one; the owner's e-mail and password are step two.
- Creating the owner takes a `pg_advisory_xact_lock`, so only one wizard finish runs at a time; a
  second attempt that lost the race sees the row and backs off to the login page.
- TOTP enrolment is the mandatory last step: the wizard establishes the pre-auth session exactly as
  `auth.login` does and redirects to the existing first-login enrolment at `auth.totp`. There is no
  second TOTP path.

Nothing secret is ever rendered, logged or returned: not the one-time code, not the password, not a
TOTP seed. User-supplied values are echoed through Jinja autoescaping only (never ``|safe``).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import time
from typing import Any

import sqlalchemy as sa
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for

from panels.common import audit, ratelimit, runtime
from panels.common.auth import hash_password, password_problem
from panels.common.cli import _EMAIL
from panels.common.extensions import db

log = logging.getLogger(__name__)

bp = Blueprint("setup", __name__, url_prefix="/setup")

CODE_TTL_SEC = 30 * 60
STAGE_MAX_AGE_SEC = 30 * 60
SETUP_LOCK_KEY = 0x5E7A0002  # pg_advisory_xact_lock: one owner creation at a time
# Crockford base32: no I, L, O, U, so the code survives being read aloud or typed from a terminal.
CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_CODE_ALIASES = str.maketrans({"O": "0", "I": "1", "L": "1"})


class RedisUnavailable(RuntimeError):
    """This panel has no writable Redis to hold the one-time setup code."""


# ── one-time code (hash only, in Redis) ──────────────────────────────────────────────────────────
def _setup_redis() -> Any:
    ext = current_app.extensions
    if "setup_redis" not in ext:
        from panels.common.redisconn import make_redis

        ext["setup_redis"] = make_redis(runtime.config())
    client = ext["setup_redis"]
    if client is None:
        raise RedisUnavailable("no Redis configured for this panel")
    return client


def code_key() -> str:
    return f"setup:code:{runtime.spec().schema}"


def normalise_code(raw: str) -> str:
    return "".join(ch for ch in (raw or "").upper() if ch not in "- \t").translate(_CODE_ALIASES)[:64]


def _digest(code: str) -> str:
    return hashlib.sha256(normalise_code(code).encode()).hexdigest()


def generate_code() -> str:
    """Store a new one-time code (hash only, overwriting any previous one) and return it in clear."""
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(12))
    _setup_redis().set(code_key(), _digest(raw), ex=CODE_TTL_SEC)
    return "-".join(raw[i:i + 4] for i in range(0, 12, 4))


def consume_code(candidate: str) -> bool:
    """True once for the right code: a match deletes it, and only the request whose DELETE won wins."""
    redis = _setup_redis()
    stored = redis.get(code_key())
    if not stored or not candidate:
        return False
    stored_hex = stored.decode() if isinstance(stored, bytes) else str(stored)
    if not hmac.compare_digest(stored_hex, _digest(candidate)):
        return False
    return int(redis.delete(code_key())) == 1


# ── gate and session stage ───────────────────────────────────────────────────────────────────────
def users_exist() -> bool:
    user = runtime.User()
    return db.session.scalar(sa.select(user.id).limit(1)) is not None


@bp.before_request
def _only_without_users() -> Any:
    try:
        present = users_exist()
    except Exception:
        db.session.rollback()
        log.error("setup: cannot tell whether users exist (database unavailable or not migrated)")
        abort(503)
    if present:  # the wizard is a one-time path; once an owner exists, sign in normally
        return redirect(url_for("auth.login"))
    return None


def _stage_ok() -> bool:
    started = session.get("setup_at")
    return isinstance(started, (int, float)) and 0 <= time.time() - started <= STAGE_MAX_AGE_SEC


def _ip() -> str:
    return request.remote_addr or "unknown"


# ── routes ───────────────────────────────────────────────────────────────────────────────────────
@bp.route("/", methods=["GET", "POST"])
def welcome() -> Any:
    error, status = None, 200
    if request.method == "POST":
        cfg = current_app.config
        if not ratelimit.hit(f"setup:ip:{_ip()}", cfg["PANEL_LOGIN_IP_MAX_ATTEMPTS"], cfg["PANEL_LOGIN_WINDOW_S"]):
            error, status = "setup.error.locked", 429
        else:
            try:
                accepted = consume_code(request.form.get("code", ""))
            except RedisUnavailable:
                error, status = "setup.error.unavailable", 503
            except Exception as exc:  # Redis reachable at boot, failing now
                log.error("setup: code check failed: %s", type(exc).__name__)
                error, status = "setup.error.unavailable", 503
            else:
                if accepted:
                    session.clear()
                    session["setup_at"] = time.time()
                    return redirect(url_for("setup.admin"))
                # Same answer for a wrong, expired or never-generated code.
                error, status = "setup.error.code_invalid", 401
    return render_template("setup/welcome.html", error=error, code_ttl_minutes=CODE_TTL_SEC // 60), status


@bp.route("/admin", methods=["GET", "POST"])
def admin() -> Any:
    if not _stage_ok():
        return redirect(url_for("setup.welcome"))
    values = {"email": ""}
    errors: dict[str, str] = {}
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()[:254]
        password = request.form.get("password", "")[:512]
        confirm = request.form.get("confirm_password", "")[:512]
        values["email"] = email
        if not _EMAIL.match(email):
            errors["email"] = "setup.error.email"
        problem = password_problem(password)
        if problem:
            errors["password"] = problem
        elif not hmac.compare_digest(password.encode(), confirm.encode()):
            errors["confirm_password"] = "auth.password.differ"
        if not errors:
            return _create_owner(email, password)
    return render_template("setup/admin.html", values=values, errors=errors), (422 if errors else 200)


def _create_owner(email: str, password: str) -> Any:
    db.session.execute(sa.text("SELECT pg_advisory_xact_lock(:key)"), {"key": SETUP_LOCK_KEY})
    if users_exist():  # someone finished first while we waited for the lock
        db.session.rollback()
        session.clear()
        return redirect(url_for("auth.login"))
    user = runtime.User()(email=email, role="owner", password_hash=hash_password(password))
    db.session.add(user)
    db.session.flush()
    uid = int(user.id)
    audit.record("users.created", f"user:{uid}", None, {"email": email, "role": "owner"}, actor_label="setup")
    db.session.commit()
    try:  # an unused newer code must not outlive setup
        _setup_redis().delete(code_key())
    except Exception:
        log.warning("setup: could not remove the setup code key")
    session.clear()
    session["pre_uid"] = uid
    session["pre_at"] = time.time()
    flash("setup.flash.created", "success")
    return redirect(url_for("auth.totp"))  # existing first-login TOTP enrolment
