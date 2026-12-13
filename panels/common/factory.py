"""Build a panel Flask app from a PanelSpec.

    from panels.common.factory import NavItem, PanelSpec, create_panel_app
    from panels.common.models import make_auth_models

    AUTH = make_auth_models("infra")
    SPEC = PanelSpec(name="infra", schema="infra", title_key="infra.brand", models=AUTH,
                     blueprints=[bp], nav=[NavItem("infra.services", "infra.nav.services")],
                     home_endpoint="infra.services", template_folder=Path(__file__).parent / "templates",
                     totp_issuer="Infra admin")
    app = create_panel_app(SPEC)            # config from the environment (panels.config.load_config)

Every panel gets: /healthz, /login, /login/totp, /logout, /stepup, /account, /lang/<code>, /users
(owner), /audit (operator), the shared base layout (`base.html`), CSS in /static/css, CSRF,
same-origin, client-certificate gate, security headers and the error pages.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import jinja2
from flask import Blueprint, Flask, abort, g, redirect, render_template, request, session, url_for
from flask_login import current_user, logout_user
from flask_wtf.csrf import CSRFError, generate_csrf
from werkzeug.exceptions import HTTPException

from panels.common import admin_views, auth_views, security, setup_views
from panels.common.auth import has_role
from panels.common.extensions import csrf, db, login_manager
from panels.common.i18n import current_lang, t
from panels.common.models import AuthModels
from panels.common.textutil import inert
from panels.config import PanelConfig, load_config

log = logging.getLogger(__name__)
PANELS_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class NavItem:
    endpoint: str
    label_key: str
    role: str = "viewer"
    section_key: str | None = None


@dataclass(frozen=True)
class PanelSpec:
    name: str
    schema: str
    title_key: str
    models: AuthModels
    home_endpoint: str
    totp_issuer: str
    blueprints: Sequence[Blueprint] = ()
    nav: Sequence[NavItem] = ()
    template_folder: Path | None = None
    required_secrets: tuple[str, ...] = ("DB_PASSWORD", "SECRET_KEY", "FERNET_KEY")
    #: Called with the app after the common setup (extra template globals, CLI, ...).
    setup: Callable[[Flask], None] | None = None
    extra_context: dict[str, Any] = field(default_factory=dict)


def _fmt_dt(value: Any) -> str:
    if not isinstance(value, datetime):
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _fmt_num(value: Any) -> str:
    try:
        return f"{int(value):,}".replace(",", " ")
    except (TypeError, ValueError):
        return "—"


def create_panel_app(spec: PanelSpec, config: PanelConfig | None = None) -> Flask:
    cfg = config or load_config(required=spec.required_secrets)
    app = Flask(
        f"panels.{spec.name}",
        static_folder=str(PANELS_ROOT / "static"),
        static_url_path="/static",
        template_folder=None,
    )
    loaders: list[jinja2.BaseLoader] = []
    if spec.template_folder:
        loaders.append(jinja2.FileSystemLoader(str(spec.template_folder)))
    loaders.append(jinja2.FileSystemLoader(str(PANELS_ROOT / "common" / "templates")))
    app.jinja_loader = jinja2.ChoiceLoader(loaders)  # type: ignore[assignment]
    app.jinja_env.autoescape = True

    secure = cfg.production
    app.config.update(
        SECRET_KEY=cfg.secret_key,
        SQLALCHEMY_DATABASE_URI=cfg.database_url(),
        SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True, "pool_size": 5, "max_overflow": 5},
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SESSION_COOKIE_NAME=f"__Host-{spec.name}_panel" if secure else f"{spec.name}_panel",
        SESSION_COOKIE_SECURE=secure,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",  # INFRA_V2 §3; panels are only opened directly, never cross-site
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        WTF_CSRF_TIME_LIMIT=8 * 3600,
        WTF_CSRF_SSL_STRICT=False,  # the same-origin check below covers Referer/Origin for every scheme
        MAX_CONTENT_LENGTH=256 * 1024,
        SEND_FILE_MAX_AGE_DEFAULT=3600,
        TEMPLATES_AUTO_RELOAD=not secure,
        PANEL_LOGIN_MAX_ATTEMPTS=5,
        PANEL_LOGIN_IP_MAX_ATTEMPTS=20,
        PANEL_LOGIN_WINDOW_S=900,
        TESTING=cfg.testing,
    )
    app.config.update(dict(cfg.flask_overrides))
    app.extensions["panel_spec"] = spec
    app.extensions["panel_config"] = cfg

    security.install_proxy_fix(app, cfg.trusted_proxies)
    db.init_app(app)
    login_manager.init_app(app)
    login_manager.session_protection = None  # session_version + client-cert binding instead
    security.register_security(app)  # cert gate and same-origin run before the CSRF check
    csrf.init_app(app)

    @app.before_request
    def _cert_binding() -> None:
        if request.path in security.EXEMPT_PATHS:
            return
        if current_user.is_authenticated and not security.cert_matches(current_user):
            logout_user()
            session.clear()
            abort(403)

    app.register_blueprint(auth_views.bp)
    app.register_blueprint(admin_views.bp)
    app.register_blueprint(setup_views.bp)
    for bp in spec.blueprints:
        app.register_blueprint(bp)

    @app.before_request
    def _first_run_redirect() -> Any:
        # While the panel has no owner yet, send every request to the first-run wizard. Registered
        # after the client-cert gate and CSRF hooks (register_security, csrf.init_app above), so they
        # still run first; /setup, /healthz and static files are exempt. Inert once an owner exists.
        path = request.path
        static_prefix = (app.static_url_path or "/static") + "/"
        if path in security.EXEMPT_PATHS or path.startswith(static_prefix):
            return None
        if path == "/setup" or path.startswith("/setup/"):
            return None
        try:
            initialised = setup_views.users_exist()
        except Exception:
            db.session.rollback()
            return None
        if not initialised:
            return redirect(url_for("setup.welcome"))
        return None

    @app.get("/healthz")
    def healthz() -> Any:
        return {"status": "ok"}

    # Globals (not a context processor) so macros imported without context can use them too.
    app.jinja_env.globals.update(t=t, lang=current_lang, has_role=has_role, csrf_token=generate_csrf, panel=spec,
                                 **spec.extra_context)

    @app.context_processor
    def _ctx() -> dict[str, Any]:
        nav_items = [item for item in spec.nav if has_role(item.role)]
        sections: dict[str, list[NavItem]] = {}
        for item in nav_items:
            if item.section_key is not None:
                sections.setdefault(item.section_key, []).append(item)
        nav_sections = [{"key": key, "items": items} for key, items in sections.items()]
        return {"nav_items": nav_items, "nav_sections": nav_sections,
                "client_cn": g.get("client_cert_cn")}

    app.jinja_env.filters["dt"] = _fmt_dt
    app.jinja_env.filters["num"] = _fmt_num
    app.jinja_env.filters["inert"] = inert

    @app.errorhandler(CSRFError)
    def _csrf_error(exc: CSRFError) -> Any:
        return render_template("errors/error.html", code=400, message="errors.csrf"), 400

    @app.errorhandler(HTTPException)
    def _http_error(exc: HTTPException) -> Any:
        code = exc.code or 500
        if request.path == "/healthz":
            return {"status": "error"}, code
        key = {403: "errors.forbidden", 404: "errors.not_found", 405: "errors.method",
               413: "errors.too_large", 429: "errors.too_many"}.get(code, "errors.generic")
        return render_template("errors/error.html", code=code, message=key), code

    if not cfg.testing:  # tests see the real traceback

        @app.errorhandler(Exception)
        def _unhandled(exc: Exception) -> Any:
            log.error("unhandled %s on %s (request %s)", type(exc).__name__, request.path, g.get("request_id", ""))
            db.session.rollback()
            return render_template("errors/error.html", code=500, message="errors.generic"), 500

    if spec.setup:
        spec.setup(app)
    return app
