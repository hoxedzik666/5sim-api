import secrets
import time
from urllib.parse import urlparse

from flask import Flask, current_app, g, request

from app.common.errors import ApiError

_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; "
    "base-uri 'self'; object-src 'none'"
)
_UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}
#: Attribute set by `token_auth_only` on a view that authenticates by `Authorization: Bearer` alone.
TOKEN_AUTH_MARKER = "_token_auth"


def token_auth_only(view):
    """Mark a view as machine-to-machine: it reads no cookie, so the browser same-origin check
    below does not apply to it. Only views carrying this marker skip `_same_origin`; the view must
    also be `csrf.exempt` and must authenticate every request by its bearer token."""
    setattr(view, TOKEN_AUTH_MARKER, True)  # noqa: B010 - mark the very function object Flask registers
    return view


def register_security(app: Flask) -> None:
    @app.before_request
    def _request_id():
        incoming = request.headers.get("X-Request-ID", "")
        g.request_id = incoming if incoming.isalnum() and len(incoming) <= 40 else secrets.token_hex(8)
        g.request_started = time.monotonic()

    @app.before_request
    def _same_origin():
        if request.method not in _UNSAFE:
            return
        if getattr(current_app.view_functions.get(request.endpoint or ""), TOKEN_AUTH_MARKER, False):
            return  # bearer-token endpoint (no cookie auth): see token_auth_only
        origin = request.headers.get("Origin")
        if origin == "null":  # opaque origin (privacy settings, no-referrer page): not evidence either way
            origin = None
        source = origin or request.headers.get("Referer")
        if not source and request.headers.get("Sec-Fetch-Site") == "same-origin":
            # Fetch Metadata is set by the browser itself and cannot be forged by a page. It covers
            # browsers or extensions that strip Origin/Referer on same-origin form posts.
            return
        if not source:
            if current_app.testing:
                return
            # Distinct code/message from RBAC's "forbidden" (require() in auth.py): this is
            # the browser's own missing Origin/Referer, not a permission problem, and an
            # anonymous buyer on /d/ has no role to be told about.
            raise ApiError("origin_required", "Missing Origin/Referer", 403)
        if urlparse(source).netloc != request.host:
            raise ApiError("origin_required", "Cross-origin request rejected", 403)

    @app.after_request
    def _headers(resp):
        h = resp.headers
        h["X-Content-Type-Options"] = "nosniff"
        h["X-Frame-Options"] = "DENY"
        h["Referrer-Policy"] = "same-origin"
        h["Content-Security-Policy"] = _CSP
        h["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
        h["Cross-Origin-Opener-Policy"] = "same-origin"
        h["X-Request-ID"] = g.get("request_id", "")
        if current_app.config.get("ENABLE_HSTS"):
            h["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if request.path.startswith(("/api/", "/login", "/account", "/admin/", "/integrations/", "/stock/", "/links/", "/setup",
                                         "/settings/api-tokens")):
            h["Cache-Control"] = "no-store"
        if request.path.startswith("/d/"):  # public delivery pages (ADR-009)
            h["Cache-Control"] = "no-store"
            # same-origin, not no-referrer: per the Fetch spec, a "no-referrer" page also
            # strips the Origin header from that page's own POSTs, which made every buyer's
            # own claim/start-handoff/session POST fail _same_origin() below. same-origin
            # still keeps the link's token out of any third-party Referer.
            h["Referrer-Policy"] = "same-origin"
            h["X-Robots-Tag"] = "noindex, nofollow"
        h.pop("Server", None)
        return resp
