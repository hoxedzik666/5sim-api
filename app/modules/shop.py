"""Client Hub routes (stage 7, ADR-012). Registered only when HUB_ROLE=shop (`app/modules/__init__.py`).

GET only: the published site (ADR-019: `/` = the published home page, `/p/<slug>` = other published
pages), the catalogue (`/shop`, and `/` while no home page is published), contact, the owner's public
PGP key and a language switch. No account, no form, no session; every request is rate limited per
client IP and fails closed when Redis is down, like the buyer pages under /d/.

Published site pages and `/shop` are indexable (no `X-Robots-Tag`, `Cache-Control: public, max-age=60`,
`Vary` on the language inputs); everything else keeps `noindex` and `no-cache`.
"""
from __future__ import annotations

from typing import Any

from flask import Blueprint, Response, abort, current_app, g, make_response, redirect, render_template, request, url_for

from app.common import ratelimit
from app.common.i18n import LANGS
from app.services import shop, site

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
    if g.get("shop_indexable") and resp.status_code == 200:
        resp.headers.pop("X-Robots-Tag", None)
        resp.headers["Cache-Control"] = "public, max-age=60"
        resp.headers["Vary"] = "Cookie, Accept-Language"  # the language comes from either
        return resp
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers.setdefault("Cache-Control", "no-cache")
    return resp


def _layout(texts: dict[str, str] | None = None) -> dict[str, Any]:
    """What shop/_layout.html needs on every page: shop texts, theme/brand and the site navigation."""
    return {"texts": texts if texts is not None else shop.settings(), "site": site.public_settings(),
            "nav": site.nav_links()}


def _render_catalog():
    ctx = _layout()
    texts = ctx["texts"]
    return render_template("shop/catalog.html", items=shop.catalog(),
                           has_contact=bool(texts["shop.contact_links"] or texts["shop.pgp_public_key"]), **ctx)


def _render_page(page):
    g.shop_indexable = True
    return render_template("shop/page.html", page=page, blocks=site.prepare_blocks(page.published_blocks),
                           preview=False, indexable=True, **_layout())


@bp.route("/")
def index():
    """The published home page; the catalogue while there is none (the pre-ADR-019 behaviour)."""
    home = site.published_home()
    if home is None:
        # Preserve the existing noindex policy until the owner publishes a home page.
        return _render_catalog()
    return _render_page(home)


@bp.route("/shop")
def catalog():
    g.shop_indexable = True
    return _render_catalog()


@bp.route("/p/<slug>")
def page(slug: str):
    found = site.published_page(slug)
    if found is None:
        abort(404)
    if found.is_home:
        return redirect(url_for("shop.index"))
    return _render_page(found)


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
    return render_template("shop/contact.html", links=shop.contact_links(texts["shop.contact_links"]),
                           pgp_key=key, fingerprint=fingerprint, **_layout(texts))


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
        target = url_for("shop.index")
    resp = make_response(redirect(target))
    if code in LANGS:
        resp.set_cookie("lang", code, max_age=365 * 86400, samesite="Lax", httponly=True,
                        secure=current_app.config["SESSION_COOKIE_SECURE"])
    return resp
