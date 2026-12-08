"""Flask app for the infra-status sidecar (INFRA_V2_CONTRACTS section 6).

The only client of socket-proxy. Every route except ``GET /healthz`` needs
``Authorization: Bearer <infra_status_token>`` (constant-time compare). Responses are JSON only and
never contain Env, command lines, mounts, other label values, logs or file contents.

Exception (D9): ``GET /metrics`` answers in the Prometheus text format, built from the same reduced
data (see :mod:`metrics`). It takes the main token or, when ``INFRA_STATUS_METRICS_TOKEN_FILE`` is
set, a separate metrics-only token that no other route accepts.
"""

from __future__ import annotations

import hmac
import json
import logging
import unicodedata
from typing import Any

from flask import Flask, Response, g, jsonify, request
from werkzeug.exceptions import HTTPException, MethodNotAllowed, RequestEntityTooLarge

from . import inventory, metrics
from .config import RESTART_DENY_LIST, SERVICE_RE, Settings, load_settings
from .docker_api import DockerClient, DockerError
from .host_status import host_status

log = logging.getLogger("panels.infra_status")

MAX_BODY_BYTES = 4096
ACTOR_MAX = 128
REQUEST_ID_MAX = 64
SERVICE_LOG_MAX = 64

_SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "Cross-Origin-Resource-Policy": "same-origin",
}


def clean_text(value: str, limit: int) -> str:
    """Drop control, format, private-use and line/paragraph separator characters; cap the length."""
    kept = "".join(ch for ch in value if not unicodedata.category(ch).startswith(("C", "Zl", "Zp")))
    return kept.strip()[:limit]


def _json_error(error: str, status: int) -> tuple[Response, int]:
    return jsonify({"error": error}), status


def create_app(settings: Settings | None = None, docker: DockerClient | None = None) -> Flask:
    cfg = settings if settings is not None else load_settings()
    client = docker if docker is not None else DockerClient(cfg.docker_proxy_url)
    expected = cfg.token.encode("ascii")
    # D9: an optional token that authorises GET /metrics and nothing else (Prometheus never holds the
    # token that can restart services). Without it, /metrics takes the main token.
    expected_metrics = cfg.metrics_token.encode("ascii") if cfg.metrics_token else None

    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=MAX_BODY_BYTES)
    app.json.sort_keys = True  # type: ignore[attr-defined]

    @app.before_request
    def _authenticate() -> tuple[Response, int] | None:
        if request.path == "/healthz" and request.method in ("GET", "HEAD"):
            return None
        header = request.headers.get("Authorization", "")
        scheme, _, provided = header.partition(" ")
        given = provided.strip().encode("latin-1", "replace")
        # Compare even on a malformed header so timing does not depend on the failure reason.
        ok = hmac.compare_digest(given, expected)
        if expected_metrics is not None:
            # Always computed (uniform timing); grants only the read-only metrics route.
            metrics_ok = hmac.compare_digest(given, expected_metrics)
            if request.path == "/metrics" and request.method in ("GET", "HEAD"):
                ok = ok or metrics_ok
        if scheme.lower() != "bearer" or not ok:
            resp, status = _json_error("unauthorized", 401)
            resp.headers["WWW-Authenticate"] = "Bearer"
            return resp, status
        return None

    @app.after_request
    def _headers(resp: Response) -> Response:
        for name, value in _SECURITY_HEADERS.items():
            resp.headers[name] = value
        if request.path == "/metrics" and resp.status_code == 200 and resp.mimetype == "text/plain":
            return resp  # the only non-JSON response: Prometheus text exposition, built by metrics.render
        if not resp.mimetype or resp.mimetype != "application/json":
            # JSON only: anything else (should not happen) is replaced by a generic error.
            resp.set_data(json.dumps({"error": "internal_error"}))
            resp.mimetype = "application/json"
            resp.status_code = 500
        return resp

    @app.errorhandler(HTTPException)
    def _http_error(exc: HTTPException) -> Response:
        code = exc.code or 500
        name = (exc.name or "error").lower().replace(" ", "_")
        resp = jsonify({"error": name})
        resp.status_code = code
        if isinstance(exc, MethodNotAllowed) and exc.valid_methods:
            resp.headers["Allow"] = ", ".join(exc.valid_methods)
        return resp

    @app.errorhandler(Exception)
    def _unexpected(exc: Exception) -> tuple[Response, int]:
        log.error("internal_error type=%s", type(exc).__name__)
        return _json_error("internal_error", 500)

    def _docker_failed(route: str, exc: DockerError) -> tuple[Response, int]:
        log.warning("docker_error route=%s reason=%s", route, exc.reason)
        return _json_error("docker_unavailable", 502)

    @app.get("/healthz")
    def healthz() -> Response:
        return jsonify({"status": "ok"})

    @app.get("/v1/containers")
    def containers() -> Any:
        try:
            return jsonify(inventory.containers(client, cfg.compose_project))
        except DockerError as exc:
            return _docker_failed("containers", exc)

    @app.get("/v1/stats")
    def stats() -> Any:
        try:
            return jsonify(inventory.stats(client, cfg.compose_project))
        except DockerError as exc:
            return _docker_failed("stats", exc)

    @app.get("/v1/networks")
    def networks() -> Any:
        try:
            return jsonify(inventory.networks(client, cfg.compose_project))
        except DockerError as exc:
            return _docker_failed("networks", exc)

    @app.get("/metrics")
    def prometheus_metrics() -> Response:
        # Docker failures do not fail the scrape: platform_docker_up 0, host metrics still served.
        body = metrics.render(client, cfg.compose_project, cfg.host_status_dir)
        return Response(body, status=200, content_type=metrics.CONTENT_TYPE)

    @app.get("/v1/host")
    def host() -> Response:
        return jsonify(host_status(cfg.host_status_dir))

    def _restart_body() -> tuple[str | None, str | None, bool]:
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return None, None, False
        actor_raw = body.get("actor")
        rid_raw = body.get("request_id")
        actor = clean_text(actor_raw, ACTOR_MAX) if isinstance(actor_raw, str) else None
        if rid_raw is not None and not isinstance(rid_raw, str):
            return actor or None, None, False
        request_id = clean_text(rid_raw, REQUEST_ID_MAX) if isinstance(rid_raw, str) else None
        return actor or None, request_id or None, bool(actor)

    def _log_restart(outcome: str) -> None:
        line = json.dumps(
            {
                "service": g.restart_service,
                "actor": g.restart_actor,
                "request_id": g.restart_request_id,
                "outcome": outcome,
            },
            ensure_ascii=True,
            sort_keys=True,
        )
        log.info("restart_attempt %s", line)

    @app.post("/v1/restart/<path:service>")
    def restart(service: str) -> Any:
        try:
            actor, request_id, body_ok = _restart_body()
        except RequestEntityTooLarge:
            actor, request_id, body_ok = None, None, False
        g.restart_service = clean_text(service, SERVICE_LOG_MAX)
        g.restart_actor = actor
        g.restart_request_id = request_id

        def done(outcome: str, status: int) -> tuple[Response, int]:
            _log_restart(outcome)
            if status == 202:
                return jsonify({"service": service, "restarted": True}), 202
            return _json_error(outcome, status)

        if not cfg.allow_restarts:
            return done("restarts_disabled", 403)
        # Strict name check before any lookup (blocks "../", "%2F", label-filter injection, ...).
        if not SERVICE_RE.match(service):
            return done("invalid_service", 400)
        if service not in cfg.restart_allow or service in RESTART_DENY_LIST:
            return done("service_not_allowed", 403)
        if not body_ok:
            return done("invalid_body", 400)
        try:
            inventory.restart_service(client, cfg.compose_project, service)
        except inventory.RestartLookupError as exc:
            return done(exc.outcome, 404 if exc.outcome == "unknown_service" else 409)
        except DockerError as exc:
            log.warning("docker_error route=restart reason=%s", exc.reason)
            return done("docker_unavailable", 502)
        return done("restarted", 202)

    return app
