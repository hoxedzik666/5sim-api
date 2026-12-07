"""Client Hub routes (stage 7, ADR-012). Registered only when HUB_ROLE=shop (`app/modules/__init__.py`).

GET only: catalogue, contact, the owner's public PGP key and a language switch. No account, no form,
no session; every request is rate limited per client IP and fails closed when Redis is down, like
the buyer pages under /d/.
"""
from __future__ import annotations

from flask import Blueprint, Response, abort, current_app, make_response, redirect, render_template, request, url_for

from app.common import ratelimit
from app.common.i18n import LANGS
from app.services import shop

bp = Blueprint("shop", __name__)


def _ip() -> str:
    return request.remote_addr or "unknown"


@bp.before_request
def _limit():
    cfg = current_app.config
    try:
        allowed = ratelimit.hit(f"shop-ip:{_ip()}", limit=cfg["SHOP_IP_MAX_REQUESTS"], window=cfg["SHOP_WINDOW_SEC"])
    except ratelimit.LimiterUnavailable:
        return render_template("shop/error.html", status=503, code="busy"), 503
    if not allowed:
        return render_template("shop/error.html", status=429, code="too_many_requests"), 429
    return None


@bp.after_request
def _headers(resp):
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers.setdefault("Cache-Control", "no-cache")
    return resp


@bp.route("/")
def catalog():
    texts = shop.settings()
    return render_template("shop/catalog.html", items=shop.catalog(), texts=texts,
                           has_contact=bool(texts["shop.contact_links"] or texts["shop.pgp_public_key"]))


@bp.route("/contact")
def contact():
    texts = shop.settings()
    key = texts["shop.pgp_public_key"]
    fingerprint = ""
    if key:
        try:
            fingerprint = shop.pgp_public_key_info(key)["fingerprint"]
        except ValueError:
            key = ""  # a stored value that no longer validates is not published
    return render_template("shop/contact.html", texts=texts, links=shop.contact_links(texts["shop.contact_links"]),
                           pgp_key=key, fingerprint=fingerprint)


@bp.route("/pgp.asc")
def pgp_key():
    key = shop.settings()["shop.pgp_public_key"]
    try:
        shop.pgp_public_key_info(key)
    except ValueError:
        abort(404)
    return Response(key + "\n", mimetype="application/pgp-keys",
                    headers={"Content-Disposition": "attachment; filename=public-key.asc"})


@bp.route("/lang/<code>")
def set_lang(code: str):
    target = request.referrer or ""
    if not target.startswith(request.host_url):
        target = url_for("shop.catalog")
    resp = make_response(redirect(target))
    if code in LANGS:
        resp.set_cookie("lang", code, max_age=365 * 86400, samesite="Lax", httponly=True,
                        secure=current_app.config["SESSION_COOKIE_SECURE"])
    return resp
