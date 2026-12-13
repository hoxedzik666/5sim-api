"""API tokens (stage F): a shop or bot creates a delivery link by itself after a payment.

Two halves:

* Panel pages under `/settings/api-tokens` (admin only, `api_tokens.manage`): create, enable or
  disable, delete. The raw token (`dhk_...`) is shown exactly once, in the response that created
  it; the database keeps only its SHA-256 (`token_hash`) and a masked `hint`. It is never logged,
  audited, flashed or stored anywhere else.
* The machine endpoint `POST /api/v1/external/links`, authenticated by `Authorization: Bearer` only.

Why a separate path rather than bearer auth on the existing `POST /api/v1/links` (session + CSRF):
Flask-WTF exempts CSRF per view, so one view accepting both cookie and bearer auth would have to be
CSRF-exempt for the cookie path as well, which reopens CSRF for logged-in browsers. A separate view
keeps the session API fully protected. It also lets the reverse proxy expose exactly the prefix
`/api/v1/external/` to a shop outside the VPN while the panel and the rest of `/api/v1` stay private.

The external view never reads the session cookie: it pins the request to an anonymous user before
anything (audit, `created_by`) could resolve `current_user`.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
from typing import Any

from flask import Response, current_app, flash, g, jsonify, make_response, redirect, render_template, request, url_for
from sqlalchemy.orm import selectinload

from app.common import audit, crypto, ratelimit
from app.common.auth import require
from app.common.crud import ensure_exists, iso
from app.common.errors import ApiError, not_found
from app.common.security import token_auth_only
from app.common.validation import F, validate
from app.extensions import csrf, db, get_redis, login_manager
from app.jobs.core import now
from app.models import ApiToken, DeliveryLink, Integration, Product
from app.modules import api, ui
from app.modules.delivery import LINK_SCHEMA
from app.services import delivery, file_delivery

TOKEN_PREFIX = "dhk_"
TOKEN_MAX_LEN = 200
SCOPE_LINKS_CREATE = "links.create"
#: A shop retrying after a timeout sends the same `Idempotency-Key` and gets the same link back.
IDEMPOTENCY_TTL_SEC = 24 * 3600
_IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{1,100}$")

log = logging.getLogger(__name__)

TOKEN_SCHEMA = {
    "name": F("str", required=True, max_len=120),
    "integration_id": F("id"),
}


def new_raw_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def find_token(raw: str | None) -> ApiToken | None:
    """The enabled token matching `raw`, or None for anything else (missing, malformed, unknown, off)."""
    if not raw or len(raw) > TOKEN_MAX_LEN or not raw.startswith(TOKEN_PREFIX):
        return None
    token = db.session.scalar(db.select(ApiToken).where(ApiToken.token_hash == delivery.hash_token(raw)))
    if token is None or not token.enabled:
        return None
    return token


# ── Panel ────────────────────────────────────────────────────────────────────
def _token_or_404(token_id: int) -> ApiToken:
    token = db.session.get(ApiToken, token_id)
    if token is None:
        raise not_found("api_token")
    return token


def _integrations() -> list[Integration]:
    return list(db.session.scalars(db.select(Integration).order_by(Integration.name)))


@ui.route("/settings/api-tokens")
@require("api_tokens.manage")
def api_tokens_list():
    tokens = db.session.scalars(db.select(ApiToken).options(selectinload(ApiToken.integration))
                                .order_by(ApiToken.id.desc())).all()
    # Same base as the buyer links (`delivery.public_url`), not the request's Host header.
    api_base = current_app.config.get("PUBLIC_BASE_URL") or request.host_url.rstrip("/")
    return render_template("api_tokens/list.html", tokens=list(tokens), api_base=api_base)


@ui.route("/settings/api-tokens/new", methods=["GET", "POST"])
@require("api_tokens.manage")
def api_tokens_new():
    values: dict[str, str] = {"name": "", "integration_id": ""}
    errors: dict[str, str] = {}
    if request.method == "POST":
        values = {k: request.form.get(k, "") for k in TOKEN_SCHEMA}
        try:
            data = validate(values, TOKEN_SCHEMA)
            ensure_exists(Integration, data.get("integration_id"), "integration_id")
        except ApiError as exc:
            if exc.status != 422:
                raise
            errors = exc.fields or {"_form": exc.code}
        else:
            raw = new_raw_token()
            token = ApiToken(name=data["name"], integration_id=data.get("integration_id"),
                             token_hash=delivery.hash_token(raw), hint=crypto.hint(raw),
                             scopes=[SCOPE_LINKS_CREATE], enabled=True, created_by=_user_id())
            db.session.add(token)
            db.session.flush()
            audit.record("api_token.created", "api_token", token.id,
                         {"name": token.name, "integration_id": token.integration_id})
            db.session.commit()
            # The raw token exists only in this response body.
            resp = make_response(render_template("api_tokens/created.html", token_obj=token, raw_token=raw), 200)
            resp.headers["Cache-Control"] = "no-store"
            return resp
    return render_template("api_tokens/form.html", values=values, errors=errors,
                           integrations=_integrations()), (422 if errors else 200)


@ui.route("/settings/api-tokens/<int:token_id>/toggle", methods=["POST"])
@require("api_tokens.manage")
def api_token_toggle(token_id: int):
    """Set the state the button showed (`enabled=1|0`), so a double click or a stale tab cannot
    flip a disabled token back on. Without the parameter the state is flipped."""
    token = _token_or_404(token_id)
    wanted = request.values.get("enabled")
    target = (wanted == "1") if wanted in ("0", "1") else not token.enabled
    if token.enabled != target:
        token.enabled = target
        audit.record("api_token.enabled" if target else "api_token.disabled", "api_token", token.id)
        db.session.commit()
    flash("flash.api_token_enabled" if target else "flash.api_token_disabled", "success")
    return redirect(url_for("ui.api_tokens_list"))


@ui.route("/settings/api-tokens/<int:token_id>/delete", methods=["POST"])
@require("api_tokens.manage")
def api_token_delete(token_id: int):
    token = _token_or_404(token_id)
    audit.record("api_token.deleted", "api_token", token.id, {"name": token.name})
    db.session.delete(token)
    db.session.commit()
    flash("flash.api_token_deleted", "success")
    return redirect(url_for("ui.api_tokens_list"))


def _user_id() -> int | None:
    from flask_login import current_user

    return current_user.id if current_user.is_authenticated else None


# ── Machine endpoint ─────────────────────────────────────────────────────────
def _error(code: str, message: str, status: int, headers: dict[str, str] | None = None) -> Response:
    resp = jsonify(ApiError(code, message, status).to_dict())
    resp.status_code = status
    for key, value in (headers or {}).items():
        resp.headers[key] = value
    return resp


def _bearer() -> str | None:
    header = request.headers.get("Authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer":
        return None
    return value.strip() or None


def _ip() -> str:
    return request.remote_addr or "unknown"


def _link_payload(link: DeliveryLink, url: str | None) -> dict[str, Any]:
    return {"id": link.id, "product_id": link.product_id, "status": link.status,
            "expires_at": iso(link.expires_at), "max_views": link.max_views, "url": url}


def _request_fingerprint(data: dict[str, Any]) -> str:
    """Digest the canonical validated request; never persist the recipient's public key."""
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _replay(token: ApiToken, stored: bytes | str, request_fingerprint: str) -> Response:
    """Answer a repeated `Idempotency-Key` with the link the first request created."""
    value = stored.decode() if isinstance(stored, bytes) else str(stored)
    if value == "pending":  # compatibility with in-flight records written by the old version
        return _error("idempotency_in_progress", "A request with this Idempotency-Key is still running", 409)
    if value.startswith("pending:"):
        stored_fingerprint = value.partition(":")[2]
        if stored_fingerprint != request_fingerprint:
            return _error("idempotency_conflict", "This Idempotency-Key was already used for a different request", 409)
        return _error("idempotency_in_progress", "A request with this Idempotency-Key is still running", 409)
    link_id_text, separator, stored_fingerprint = value.partition(":")
    if not separator or stored_fingerprint != request_fingerprint:
        # A legacy numeric cache record has no request binding, so it cannot be replayed safely.
        return _error("idempotency_conflict", "This Idempotency-Key was already used for a different request", 409)
    link = db.session.get(DeliveryLink, int(link_id_text)) if link_id_text.isdigit() else None
    if link is None:
        return _error("idempotency_link_gone", "The link created for this Idempotency-Key no longer exists", 409)
    url = delivery.public_url(crypto.decrypt(link.token_enc)) if link.token_enc else None
    audit.record("link.revealed", "delivery_link", link.id, {"via": "idempotency_replay"},
                 actor_label=f"api_token:{token.id}")
    db.session.commit()
    resp = jsonify(_link_payload(link, url))
    resp.headers["Idempotent-Replayed"] = "true"
    return resp


@api.route("/external/links", methods=["POST"])
@csrf.exempt
@token_auth_only
def external_links_create():
    # Bearer auth only: whatever session cookie came along is ignored for the whole request, so the
    # audit trail and `created_by` never attribute this call to a panel user.
    g._login_user = login_manager.anonymous_user()
    cfg = current_app.config
    window = cfg["API_TOKEN_WINDOW_SEC"]
    ip_key = f"apitok:ipfail:{_ip()}"
    try:
        token = find_token(_bearer())
        if token is None:  # one answer for missing, malformed, unknown and disabled tokens
            # Only failed attempts count per IP: behind a proxy without TRUSTED_PROXIES every client
            # shares one address, and garbage requests must not lock out a shop with a valid token.
            if ratelimit.is_blocked(ip_key, cfg["API_TOKEN_IP_MAX_FAILURES"]):
                return _error("rate_limited", "Too many requests", 429)
            ratelimit.hit(ip_key, cfg["API_TOKEN_IP_MAX_FAILURES"], window)
            return _error("invalid_token", "Invalid or missing API token", 401, {"WWW-Authenticate": "Bearer"})
        if not ratelimit.hit(f"apitok:tok:{token.id}", cfg["API_TOKEN_MAX_REQUESTS"], window):
            return _error("rate_limited", "Too many requests", 429)
    except ratelimit.LimiterUnavailable:
        return _error("limiter_unavailable", "Rate limiter unavailable, try again later", 503)
    if SCOPE_LINKS_CREATE not in (token.scopes or []):
        return _error("insufficient_scope", "This token cannot create links", 403)

    body = request.get_json(silent=True)
    data = validate(body if isinstance(body, dict) else {}, LINK_SCHEMA)
    product = db.session.get(Product, data["product_id"])
    if product is None:
        raise ApiError("validation_error", "Validation failed", 422, fields={"product_id": "not_found"})
    if product.kind == "file":
        data["recipient_public_key"] = file_delivery.validate_recipient_public_key(data["recipient_public_key"])
    request_fingerprint = _request_fingerprint(data)

    idem_key = None
    header = request.headers.get("Idempotency-Key")
    if header is not None:
        if not _IDEMPOTENCY_KEY_RE.match(header):
            return _error("invalid_idempotency_key", "Idempotency-Key: 1-100 characters [A-Za-z0-9._:-]", 400)
        idem_key = f"apitok:idem:{token.id}:{header}"
        try:
            redis = get_redis()
            if not redis.set(idem_key, f"pending:{request_fingerprint}", nx=True, ex=IDEMPOTENCY_TTL_SEC):
                stored = redis.get(idem_key)
                if stored is not None:
                    return _replay(token, stored, request_fingerprint)
                redis.set(idem_key, f"pending:{request_fingerprint}", nx=True, ex=IDEMPOTENCY_TTL_SEC)
        except Exception:
            log.error("idempotency store unavailable")
            return _error("limiter_unavailable", "Rate limiter unavailable, try again later", 503)

    # One transaction: `create_link` commits the link, the reservation, the audit and this field together.
    token.last_used_at = now()
    try:
        link, raw_link_token = delivery.create_link(product, ttl_h=data.get("ttl_h"), max_views=data.get("max_views"),
                                                    note=data.get("note") or "", actor_label=f"api_token:{token.id}",
                                                    recipient_public_key=data.get("recipient_public_key", ""))
    except Exception:
        if idem_key:
            try:
                get_redis().delete(idem_key)
            except Exception:
                log.warning("could not release the idempotency key")
        raise
    if idem_key:
        try:
            get_redis().set(idem_key, f"{link.id}:{request_fingerprint}", ex=IDEMPOTENCY_TTL_SEC)
        except Exception:  # the link exists; a retry with this key gets 409 in progress until the TTL ends
            log.warning("could not store the idempotency result")
    return jsonify(_link_payload(link, delivery.public_url(raw_link_token))), 201
