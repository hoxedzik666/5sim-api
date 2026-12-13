"""Public buyer pages for delivery links (ADR-009). The only part of the app meant to be reachable from
the internet; the proxy should expose `/d/` and `/static/` only.

- GET never consumes anything (chat apps fetch link previews with GET).
- POST /d/<token>/claim delivers atomically and sets a claim cookie scoped to this link's path.
- Content is shown only to the holder of that cookie, at most `max_views` times, until expiry.
- Every request is rate limited per client IP and per link; Redis down = 503 (fails closed).
"""
from __future__ import annotations

import contextlib
import logging
import re
from typing import Any

from flask import Blueprint, Response, abort, current_app, jsonify, make_response, redirect, render_template, request, url_for

from app.common import audit, ratelimit
from app.common.errors import ApiError
from app.extensions import db
from app.jobs.core import now
from app.models import DeliveryLink, Job
from app.services import delivery

log = logging.getLogger(__name__)
bp = Blueprint("public", __name__, url_prefix="/d")
COOKIE = "hub_claim"
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{20,100}$")


def _ip() -> str:
    return request.remote_addr or "unknown"


@bp.before_request
def _limit():
    token = (request.view_args or {}).get("token", "")
    cfg = current_app.config
    try:
        allowed = all([  # noqa: C419 - count every key, no short-circuit
            ratelimit.hit(f"d-ip:{_ip()}", limit=cfg["DELIVERY_IP_MAX_REQUESTS"], window=cfg["DELIVERY_WINDOW_SEC"]),
            ratelimit.hit(f"d-tok:{delivery.hash_token(token)[:24]}", limit=cfg["DELIVERY_TOKEN_MAX_REQUESTS"],
                          window=cfg["DELIVERY_WINDOW_SEC"]),
        ])
    except ratelimit.LimiterUnavailable:
        return _unavailable("busy", 503)
    if not allowed:
        return _unavailable("rate_limited", 429)
    return None


@bp.after_request
def _no_store_buyer_response(response: Response) -> Response:
    """Buyer pages can contain issued secrets, including file passphrases; never cache them."""
    response.headers["Cache-Control"] = "no-store"
    return response


def _unavailable(reason: str, status: int):
    return render_template("public/unavailable.html", reason=reason), status


def _link(token: str) -> DeliveryLink:
    link = delivery.find_link(token) if _TOKEN.match(token) else None
    if link is None:
        abort(404)
    return link


def _claim_cookie() -> str | None:
    return request.cookies.get(COOKIE)


@bp.errorhandler(404)
def _not_found(_exc):
    return _unavailable("missing", 404)


@bp.context_processor
def _public_context() -> dict[str, Any]:
    """Owner-configured support contact (Settings: `public.support_contact`), shown on buyer pages."""
    try:
        contact = str(delivery.setting("public.support_contact", "") or "")
    except Exception:  # a buyer page must render even when the settings table is unreachable
        db.session.rollback()
        contact = ""
    return {"support_contact": contact}


def _wants_html() -> bool:
    """A plain form post from the page (no-JS fallback) rather than a fetch() from app.js."""
    return request.accept_mimetypes.best_match(["application/json", "text/html"]) == "text/html"


def _back_to_landing(token: str):
    return redirect(url_for("public.landing", token=token), code=303)


def _no_store(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store"
    return response


def _json_error(code: str, message: str, status: int):
    """JSON error for fetch() callers (the app-wide handler renders HTML outside /api/)."""
    return _no_store(jsonify(ApiError(code, message, status).to_dict())), status


@bp.route("/<token>")
def landing(token: str):
    link = _link(token)
    product = link.product
    if link.status == "active":
        if link.expires_at <= now():
            return _unavailable("expired", 410)
        audit.record("link.opened", "delivery_link", link.id, actor_label="buyer")
        db.session.commit()
        return render_template("public/landing.html", link=link, product=product, token=token)
    if link.status in ("expired", "revoked", "failed"):
        return _unavailable(link.status, 410)
    if product.kind == "telegram_account" and link.status in delivery.TG_VIEW_STATUSES:
        # A Telegram account is handed over on this page (code relay or session file): it is
        # polled while the buyer logs in, so it does not count views.
        tg = delivery.telegram_view(link, _claim_cookie())
        if tg is None:
            return render_template("public/claimed.html", link=link, product=product)
        return render_template("public/telegram.html", link=link, product=product, token=token, tg=tg,
                               timeout_min=delivery.handoff_timeout_min())
    content = delivery.open_view(link, _claim_cookie())
    if content is None:
        return render_template("public/claimed.html", link=link, product=product)
    ctx: dict[str, Any] = {"link": link, "product": product, "token": token, "content": content,
                           "progress": delivery.action_progress(link), "views_left": max(link.max_views - link.views, 0)}
    return render_template("public/content.html", **ctx)


@bp.route("/<token>/claim", methods=["POST"])
def claim(token: str):
    link = _link(token)
    claim_token = delivery.claim(link)
    resp = make_response(redirect(url_for("public.landing", token=token), code=303))
    if claim_token:
        max_age = max(int((link.expires_at - now()).total_seconds()), 60)
        resp.set_cookie(COOKIE, claim_token, max_age=max_age, path=f"/d/{token}", httponly=True,
                        secure=current_app.config.get("SESSION_COOKIE_SECURE", False), samesite="Strict")
    return resp


@bp.route("/<token>/status")
def status(token: str):
    link = _link(token)
    if not delivery.holds_claim(link, _claim_cookie()):
        abort(401)
    if link.product.kind == "telegram_account":
        tg = delivery.telegram_view(link, _claim_cookie())
        if tg is None:
            abort(401)
        return _no_store(jsonify({"status": tg["status"], "code": tg["code"], "delivered": tg["delivered"]}))
    return jsonify({"status": link.status, "actions": delivery.action_progress(link),
                    "results": len(delivery.link_results(link))})


def _tg_link(token: str) -> DeliveryLink:
    """A claimed Telegram-account link of the cookie holder (401 / 404 / 410 otherwise)."""
    link = _link(token)
    if not delivery.holds_claim(link, _claim_cookie()):
        abort(401)
    if link.product.kind != "telegram_account":
        abort(404)
    if link.expires_at <= now():
        abort(410)
    return link


def _handoff_job(link: DeliveryLink) -> Job | None:
    """The link's handoff job while it is still queued or running."""
    if not (link.tg_job_id or "").isdigit():
        return None
    job = db.session.get(Job, int(link.tg_job_id or 0))
    return job if job is not None and job.type == "tg_handoff" and job.status in ("queued", "running") else None


@bp.route("/<token>/start-handoff", methods=["POST"])
def start_handoff(token: str):
    """Start the code relay (tg_handoff job) for a claimed Telegram account.

    A double click, or a second tab, gets the job that is already queued or running. After a
    timeout the buyer can start again: each attempt has its own idempotency key.
    Form post (no JS) → 303 back to the page; fetch() → JSON {ok, job_id, status}.
    """
    from app.extensions import get_redis
    from app.jobs.core import create_job, push

    link = _tg_link(token)
    if link.status not in ("claimed", "handoff") or link.stock_item_id is None:
        if _wants_html():
            return _back_to_landing(token)
        return _json_error("not_claimable", "This account was already handed over", 409)
    item = link.stock_item
    if item is None or not item.payload_enc:
        abort(410)
    job = _handoff_job(link)
    if job is None:
        attempt = int(db.session.scalar(db.select(db.func.count(Job.id)).where(
            Job.type == "tg_handoff", Job.idempotency_key.like(f"tg_handoff:{link.id}:%"))) or 0) + 1
        job, created = create_job("tg_handoff", {"link_id": link.id, "item_id": link.stock_item_id},
                                  idempotency_key=f"tg_handoff:{link.id}:{attempt}")
        if created:
            # Written before the push: with a synchronous queue the job finishes inside push().
            db.session.execute(db.update(DeliveryLink).where(DeliveryLink.id == link.id)
                               .values(tg_job_id=str(job.id)).execution_options(synchronize_session=False))
            audit.record("link.handoff_started", "delivery_link", link.id, {"attempt": attempt}, actor_label="buyer")
            db.session.flush()
            get_redis().setex(f"tg:status:{link.id}", (delivery.handoff_timeout_min() + 5) * 60, "listening")
            db.session.commit()
            push(job)
        else:
            db.session.commit()
    if _wants_html():
        return _back_to_landing(token)
    db.session.refresh(link)
    tg = delivery.telegram_view(link, _claim_cookie())
    return _no_store(jsonify({"ok": True, "job_id": job.id, "status": tg["status"] if tg else "waiting"}))


#: The owner's Telegram app credentials: never part of the buyer's file.
_OWNER_ONLY_FIELDS = ("api_id", "api_hash")


@bp.route("/<token>/session", methods=["POST"])
def session_download(token: str):
    """Hand over the account as a session file (alternative to the code relay).

    Only while the link is `claimed` and no relay job is running. Other sessions of the account are
    revoked, the stored session is purged and the link becomes `delivered`.
    """
    import json as _json

    from app.common import crypto
    from app.extensions import get_redis
    from app.models import StockItem
    from app.services.telegram import prepare_session_for_download

    link = _tg_link(token)
    item = link.stock_item
    if link.status != "claimed" or _handoff_job(link) is not None:
        if _wants_html():
            return _back_to_landing(token)
        return _json_error("not_available", "The session file is not available for this link now", 409)
    if item is None or not item.payload_enc:
        abort(410)  # already purged

    full = _json.loads(crypto.decrypt(item.payload_enc))
    phone = str(full.get("phone", ""))
    session_string = str(full.get("session_string", ""))
    del full
    try:
        result = prepare_session_for_download(session_string, phone, current_app.config)
    except Exception as exc:  # session no longer valid, Telegram unreachable: keep the item
        log.warning("session download failed for link %s: %s", link.id, type(exc).__name__)
        db.session.rollback()
        return _unavailable("busy", 503)
    finally:
        del session_string
    result = {k: v for k, v in result.items() if k not in _OWNER_ONLY_FIELDS}

    current = now()
    # The link transition is the gate: only the request that moves claimed -> delivered may return
    # the file. A parallel request on the same link matches no row here (the second UPDATE waits for
    # the first to commit, then sees `delivered`) and gets a 409 instead of a second copy.
    won = db.session.execute(db.update(DeliveryLink)
                             .where(DeliveryLink.id == link.id, DeliveryLink.status == "claimed")
                             .values(status="delivered", delivered_at=current)
                             .execution_options(synchronize_session=False)).rowcount  # type: ignore[attr-defined]
    if not won:
        db.session.rollback()
        if _wants_html():
            return _back_to_landing(token)
        return _json_error("not_available", "The session file is not available for this link now", 409)
    db.session.execute(db.update(StockItem).where(StockItem.id == item.id)
                       .values(payload_enc="", status="delivered", delivered_at=current, purge_after=current)
                       .execution_options(synchronize_session=False))
    audit.record("link.delivered", "delivery_link", link.id, {"product_id": link.product_id,
                                                               "via": "session_download"}, actor_label="buyer")
    db.session.commit()
    with contextlib.suppress(Exception):
        get_redis().setex(f"tg:status:{link.id}", 3600, "delivered")

    name = f"session_{phone[-4:]}.json" if phone else "session.json"
    return Response(_json.dumps(result), mimetype="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{name}"',
                             "Cache-Control": "no-store"})


@bp.route("/<token>/key.asc")
def key_download(token: str):
    link = _link(token)
    if not delivery.can_download(link, _claim_cookie()):
        abort(404)
    content = delivery.buyer_content(link)
    key = content["payload"].get("key_asc")
    if not key:
        abort(404)
    audit.record("link.key_downloaded", "delivery_link", link.id, actor_label="buyer")
    db.session.commit()
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", link.product.name).strip("-")[:60] or "key"
    return Response(key, mimetype="application/pgp-keys",
                    headers={"Content-Disposition": f'attachment; filename="{name}.asc"'})


@bp.route("/<token>/file")
def file_download(token: str):
    """Download the per-buyer PGP ciphertext after claiming the one-time link."""
    link = _link(token)
    if link.product.kind != "file" or not delivery.can_download(link, _claim_cookie()):
        abort(404)
    content, name = delivery.file_for_download(link)
    audit.record("link.file_downloaded", "delivery_link", link.id, {"product_id": link.product_id},
                 actor_label="buyer")
    db.session.commit()
    return Response(content, mimetype="application/pgp-encrypted",
                    headers={"Content-Disposition": f'attachment; filename="{name}"',
                             "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
