import secrets
import time
from urllib.parse import urlparse

from flask import Flask, abort, current_app, g, request

_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; "
    "base-uri 'self'; object-src 'none'"
)
_UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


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
        source = request.headers.get("Origin") or request.headers.get("Referer")
        if not source:
            if current_app.testing:
                return
            abort(403, "Missing Origin/Referer")
        if urlparse(source).netloc != request.host:
            abort(403, "Cross-origin request rejected")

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
        if request.path.startswith(("/api/", "/login", "/account", "/admin/", "/integrations/", "/stock/", "/links/")):
            h["Cache-Control"] = "no-store"
        if request.path.startswith("/d/"):  # public delivery pages (ADR-009)
            h["Cache-Control"] = "no-store"
            h["Referrer-Policy"] = "no-referrer"
            h["X-Robots-Tag"] = "noindex, nofollow"
        h.pop("Server", None)
        return resp
