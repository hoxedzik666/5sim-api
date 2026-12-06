from __future__ import annotations

import os

import click
from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix

from app.config import Config


def create_app(config_object: type[Config] | Config | None = None) -> Flask:
    from app.common import i18n
    from app.common.auth import can, permissions_for
    from app.common.errors import register_error_handlers
    from app.common.logs import configure_logging
    from app.common.security import register_security
    from app.extensions import csrf, db, login_manager, migrate

    cfg = config_object() if isinstance(config_object, type) else (config_object or Config())
    cfg.validate()
    configure_logging(os.getenv("LOG_LEVEL", "INFO"), json_logs=os.getenv("LOG_FORMAT", "json") == "json")

    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.config.from_object(cfg)
    if app.config["TRUSTED_PROXIES"]:
        n = app.config["TRUSTED_PROXIES"]
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=n, x_proto=n, x_host=n)  # type: ignore[method-assign]

    db.init_app(app)
    migrate.init_app(app, db, directory=os.path.join(os.path.dirname(os.path.dirname(__file__)), "migrations"))
    csrf.init_app(app)
    login_manager.init_app(app)
    login_manager.session_protection = "basic"

    register_security(app)
    register_error_handlers(app)

    from app.modules import register_all

    register_all(app)

    from app.common import ui_helpers
    from app.common.crud import iso
    from app.modules.auth_routes import current_theme

    app.jinja_env.globals.update(t=i18n.t, t_or=i18n.t_or, can=can, lang=i18n.current_lang, iso=iso,
                                 permissions_for=permissions_for, theme=current_theme)
    ui_helpers.register(app)
    app.jinja_env.policies["json.dumps_kwargs"] = {"sort_keys": True, "default": str}
    _register_cli(app)
    return app


def _register_cli(app: Flask) -> None:
    from app.common import crypto

    @app.cli.group("users")
    def users_cli():
        """User administration."""

    @users_cli.command("create-admin")
    @click.option("--email", required=True)
    @click.option("--name", default="")
    def create_admin(email: str, name: str):
        """Create an admin with a one-time password (must be changed at first login)."""
        from app.modules.admin import create_user

        with app.test_request_context():
            user, password = create_user({"email": email, "display_name": name, "role": "admin"})
        click.echo(f"Created admin {user.email}. One-time password: {password}")

    @users_cli.command("reset-mfa")
    @click.option("--email", required=True)
    def reset_mfa(email: str):
        """Remove a user's authenticator; the next login asks to set it up again."""
        from app.common import audit
        from app.extensions import db
        from app.models import User

        user = db.session.scalar(db.select(User).where(User.email == email.lower()))
        if user is None:
            raise click.ClickException("no such user")
        user.mfa_secret_enc = None
        user.mfa_last_step = None
        user.session_version += 1
        audit.record("user.mfa_reset", "user", user.id, {"via": "cli"}, actor_label="cli")
        db.session.commit()
        click.echo(f"MFA reset for {user.email}")

    @app.cli.group("security")
    def security_cli():
        """Keys and encryption."""

    @security_cli.command("gen-key")
    def gen_key():
        """Print a new APP_ENCRYPTION_KEY value for .env."""
        click.echo(crypto.generate_key())

    @security_cli.command("rotate-encryption")
    def rotate_encryption():
        """Re-encrypt stored secrets with the current primary key (after setting APP_ENCRYPTION_KEY)."""
        from app.extensions import db
        from app.models import SecretRef, User

        n = 0
        for ref in db.session.scalars(db.select(SecretRef)):
            ref.ciphertext = crypto.rotate(ref.ciphertext)
            n += 1
        for user in db.session.scalars(db.select(User).where(User.mfa_secret_enc.is_not(None))):
            user.mfa_secret_enc = crypto.rotate(user.mfa_secret_enc)
            n += 1
        db.session.commit()
        click.echo(f"Re-encrypted {n} value(s)")

    @app.cli.group("jobs")
    def jobs_cli():
        """Background jobs."""

    @jobs_cli.command("scheduler")
    @click.option("--interval", default=30, show_default=True)
    def scheduler(interval: int):
        """Run the scheduler loop (enqueue due schedules, monitors and system jobs)."""
        from app.jobs import handlers  # noqa: F401
        from app.jobs.scheduler import run_forever

        run_forever(interval)

    @jobs_cli.command("tick")
    def tick():
        """Run one scheduler tick."""
        from app.jobs import handlers  # noqa: F401
        from app.jobs.scheduler import tick as do_tick

        click.echo(f"enqueued {len(do_tick())} job(s)")

    @jobs_cli.command("worker")
    @click.option("--burst", is_flag=True)
    @click.option("--queue", default=None, help="Override RQ queue name (default: derived from DB name).")
    def worker(burst: bool, queue: str | None):
        """Run an RQ worker with the built-in delayed-job scheduler."""
        from rq import Queue, Worker

        from app.extensions import get_redis
        from app.jobs import handlers  # noqa: F401

        redis = get_redis()
        q_name = queue or app.config["RQ_QUEUE"]
        Worker([Queue(q_name, connection=redis)], connection=redis).work(
            with_scheduler=True, burst=burst, logging_level="INFO")
