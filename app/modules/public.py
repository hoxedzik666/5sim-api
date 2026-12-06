"""Public buyer pages for delivery links (ADR-009). The only part of the app meant to be reachable from
the internet; the proxy should expose `/d/` and `/static/` only.

- GET never consumes anything (chat apps fetch link previews with GET).
- POST /d/<token>/claim delivers atomically and sets a claim cookie scoped to this link's path.
- Content is shown only to the holder of that cookie, at most `max_views` times, until expiry.
- Every request is rate limited per client IP and per link; Redis down = 503 (fails closed).
"""
from __future__ import annotations

import re
from typing import Any

from flask import Blueprint, Response, abort, current_app, jsonify, make_response, redirect, render_template, request, url_for

from app.common import audit, ratelimit
from app.extensions import db
from app.jobs.core import now
from app.models import DeliveryLink
from app.services import delivery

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
        from app.extensions import get_redis
        r = get_redis()
        status_raw = r.get(f"tg:status:{link.id}")
        tg_status = status_raw.decode() if status_raw else "waiting"
        tg_code = None
        if tg_status == "code_shown":
            code_raw = r.get(f"tg:code:{link.id}")
            tg_code = code_raw.decode() if code_raw else None
        response = jsonify({"status": tg_status, "code": tg_code})
        response.headers["Cache-Control"] = "no-store"
        return response
    return jsonify({"status": link.status, "actions": delivery.action_progress(link),
                    "results": len(delivery.link_results(link))})


@bp.route("/<token>/start-handoff", methods=["POST"])
def start_handoff(token: str):
    """Enqueue tg_handoff for a claimed telegram_account link (buyer triggers code-relay mode)."""
    link = _link(token)
    if not delivery.holds_claim(link, _claim_cookie()):
        abort(401)
    if link.product.kind != "telegram_account":
        abort(404)
    if link.stock_item_id is None:
        abort(409)
    from app.extensions import get_redis
    from app.jobs.core import enqueue as _enqueue
    r = get_redis()
    tg_job, created = _enqueue("tg_handoff", {"link_id": link.id, "item_id": link.stock_item_id})
    if created:
        from app.extensions import db as _db
        from app.models import DeliveryLink as _DL
        _db.session.execute(
            _db.update(_DL).where(_DL.id == link.id).values(tg_job_id=str(tg_job.id))
        )
        r.setex(f"tg:status:{link.id}", 1200, "listening")
        _db.session.commit()
    response = jsonify({"ok": True, "job_id": tg_job.id})
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.route("/<token>/session", methods=["POST"])
def session_download(token: str):
    """Synchronously prepare and return the session JSON for a claimed telegram_account link."""
    link = _link(token)
    if not delivery.holds_claim(link, _claim_cookie()):
        abort(401)
    if link.product.kind != "telegram_account":
        abort(404)
    item = link.stock_item
    if item is None or not item.payload_enc:
        abort(410)  # already purged
    import json as _json

    from app.common import crypto
    from app.extensions import db as _db
    from app.extensions import get_redis
    from app.models import DeliveryLink as _DL
    from app.models import StockItem as _SI
    from app.services.telegram import prepare_session_for_download

    full = _json.loads(crypto.decrypt(item.payload_enc))
    phone = full.get("phone", "")
    session_string = full.get("session_string", "")
    del full  # clear references

    result = prepare_session_for_download(session_string, phone, current_app.config)
    del session_string  # clear from local scope

    # Purge the session from DB and mark delivered
    _db.session.execute(
        _db.update(_SI).where(_SI.id == item.id).values(payload_enc="", status="delivered")
        .execution_options(synchronize_session=False)
    )
    _db.session.execute(
        _db.update(_DL).where(_DL.id == link.id, _DL.status == "claimed")
        .values(status="delivered").execution_options(synchronize_session=False)
    )
    r = get_redis()
    r.setex(f"tg:status:{link.id}", 60, "delivered")
    audit.record("link.delivered", "delivery_link", link.id, {"product_id": link.product_id,
                                                               "via": "session_download"}, actor_label="buyer")
    _db.session.commit()

    import json as _json2
    name = f"session_{phone[-4:]}.json" if phone else "session.json"
    return Response(_json2.dumps(result), mimetype="application/json",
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
