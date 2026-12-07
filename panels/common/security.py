"""Request hardening shared by the panels.

- ProxyFix with exactly `TRUSTED_PROXIES` hops (the mgmt-gateway overwrites X-Forwarded-For/Proto).
- Request id from the gateway's `X-Request-Id` (hex/alnum, <= 64) or a fresh one.
- Client-certificate gate (contract section 7): with REQUIRE_CLIENT_CERT=1 every request except
  /healthz needs `X-Client-Verify: SUCCESS`; a user with `client_cert_cn` must present that CN on
  login and on every request (checked in `enforce_cert_binding`).
- Same-origin check on every unsafe method (Origin, else Referer, else Sec-Fetch-Site), in addition
  to Flask-WTF's CSRF token.
- Security headers: CSP without inline script/style, frame-ancestors 'none', no-store on pages.
"""

from __future__ import annotations

import re
import secrets
from urllib.parse import urlsplit

from flask import Flask, abort, current_app, g, request
from werkzeug.middleware.proxy_fix import ProxyFix

from panels.common import runtime

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; "
    "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
)
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
EXEMPT_PATHS = {"/healthz"}
_RID = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_CN = re.compile(r"^[\x20-\x7e]{1,128}$")


def install_proxy_fix(app: Flask, hops: int) -> None:
    if hops > 0:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops, x_host=0, x_port=0, x_prefix=0)  # type: ignore[method-assign]


def client_cert_cn() -> str | None:
    """CN forwarded by the mgmt-gateway, only when the certificate was verified."""
    if request.headers.get("X-Client-Verify") != "SUCCESS":
        return None
    cn = request.headers.get("X-Client-Cert-CN", "").strip()
    return cn if _CN.match(cn) else None


def cert_matches(user: object) -> bool:
    """True when the user has no CN binding or the request carries exactly that CN."""
    bound = getattr(user, "client_cert_cn", None)
    if not bound:
        return True
    presented = getattr(g, "client_cert_cn", None)
    return presented is not None and secrets.compare_digest(presented, bound)


def _expected_origin() -> str:
    base = runtime.config().base_url
    if base:
        parts = urlsplit(base)
        return f"{parts.scheme}://{parts.netloc}"
    return f"{request.scheme}://{request.host}"


def register_security(app: Flask) -> None:
    @app.before_request
    def _request_id() -> None:
        incoming = request.headers.get("X-Request-Id", "")
        g.request_id = incoming if _RID.match(incoming) else secrets.token_hex(12)

    @app.before_request
    def _client_cert_gate() -> None:
        g.client_cert_cn = client_cert_cn()
        if request.path in EXEMPT_PATHS:
            return
        if runtime.config().require_client_cert and request.headers.get("X-Client-Verify") != "SUCCESS":
            abort(403)

    @app.before_request
    def _same_origin() -> None:
        if request.method not in UNSAFE_METHODS:
            return
        origin = request.headers.get("Origin")
        if origin == "null":
            origin = None
        source = origin or request.headers.get("Referer")
        if not source:
            if request.headers.get("Sec-Fetch-Site") == "same-origin":
                return
            abort(403)
        parts = urlsplit(source)
        if f"{parts.scheme}://{parts.netloc}" != _expected_origin():
            abort(403)

    @app.after_request
    def _headers(resp):  # type: ignore[no-untyped-def]
        h = resp.headers
        h["Content-Security-Policy"] = CSP
        h["X-Content-Type-Options"] = "nosniff"
        h["X-Frame-Options"] = "DENY"
        h["Referrer-Policy"] = "same-origin"
        h["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
        h["Cross-Origin-Opener-Policy"] = "same-origin"
        h["Cross-Origin-Resource-Policy"] = "same-origin"
        h["X-Request-Id"] = g.get("request_id", "")
        h["X-Robots-Tag"] = "noindex, nofollow"
        if current_app.config.get("SESSION_COOKIE_SECURE"):
            h["Strict-Transport-Security"] = "max-age=31536000"
        if not request.path.startswith("/static/"):
            h["Cache-Control"] = "no-store"
        h.pop("Server", None)
        return resp
