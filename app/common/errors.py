import logging

from flask import Flask, current_app, flash, jsonify, redirect, render_template, request
from flask_wtf.csrf import CSRFError
from werkzeug.exceptions import HTTPException

log = logging.getLogger(__name__)


class ApiError(Exception):
    def __init__(self, code: str, message: str, status: int = 400, fields: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.fields = fields or {}

    def to_dict(self) -> dict:
        body: dict = {"code": self.code, "message": self.message}
        if self.fields:
            body["fields"] = self.fields
        return {"error": body}


def not_found(what: str = "resource") -> ApiError:
    return ApiError("not_found", f"{what} not found", 404)


def _is_api() -> bool:
    return request.path.startswith("/api/")


def _error_page(status: int, code: str) -> str:
    """The error page of this process: the shop (HUB_ROLE=shop) has no panel to link back to."""
    template = "shop/error.html" if current_app.config.get("HUB_ROLE") == "shop" else "errors/error.html"
    return render_template(template, status=status, code=code)


def register_error_handlers(app: Flask) -> None:
    @app.errorhandler(ApiError)
    def _api_error(exc: ApiError):
        if _is_api():
            return jsonify(exc.to_dict()), exc.status
        if exc.status == 422 and request.method == "POST":
            # Pages re-render their own form with field errors; this is the fallback.
            flash("flash.validation_failed", "error")
            return redirect(request.referrer or "/")
        return _error_page(exc.status, exc.code), exc.status

    @app.errorhandler(CSRFError)
    def _csrf_error(exc: CSRFError):
        if _is_api():
            return jsonify(ApiError("csrf_failed", "CSRF token missing or invalid", 400).to_dict()), 400
        return _error_page(400, "csrf_failed"), 400

    @app.errorhandler(HTTPException)
    def _http_error(exc: HTTPException):
        status = exc.code or 500
        code = (exc.name or "error").lower().replace(" ", "_")
        if _is_api():
            return jsonify(ApiError(code, exc.description or exc.name, status).to_dict()), status
        return _error_page(status, code), status

    @app.errorhandler(Exception)
    def _unhandled(exc: Exception):
        log.exception("unhandled error")
        if _is_api():
            return jsonify(ApiError("internal_error", "Internal error", 500).to_dict()), 500
        return _error_page(500, "internal_error"), 500
