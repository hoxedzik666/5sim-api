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

    _register_cli(app)
    if cfg.HUB_ROLE == "bot":
        return app

    from app.common import ui_helpers
    from app.common.crud import iso
    from app.modules.auth_routes import current_theme

    app.jinja_env.globals.update(t=i18n.t, t_or=i18n.t_or, can=can, lang=i18n.current_lang, iso=iso,
                                 permissions_for=permissions_for, theme=current_theme)
    ui_helpers.register(app)
    app.jinja_env.policies["json.dumps_kwargs"] = {"sort_keys": True, "default": str}
    return app


def _register_cli(app: Flask) -> None:
    from app.common import crypto

    @app.cli.group("bot")
    def bot_cli():
        """Telegram merchant bot commands."""

    @bot_cli.command("run")
    @click.option("--once", is_flag=True, help="Run at most one poll cycle.")
    def bot_run(once: bool):
        if app.config["HUB_ROLE"] != "bot":
            raise click.ClickException("set HUB_ROLE=bot for this process")
        from app.bot.runner import Runner

        raise SystemExit(Runner(app).run(once=once))

    @bot_cli.command("status")
    def bot_status():
        """Print the runner's stored progress and heartbeat."""
        from sqlalchemy.exc import SQLAlchemyError

        from app.extensions import db
        from app.models import BotRunnerState

        try:
            state = db.session.get(BotRunnerState, 1)
        except SQLAlchemyError:
            raise click.ClickException("bot status unavailable") from None
        if state is None:
            raise click.ClickException("bot runner state is missing")
        heartbeat = state.heartbeat_at.isoformat() if state.heartbeat_at is not None else "never"
        click.echo(f"fence={state.fence} offset={state.update_offset} heartbeat={heartbeat}")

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

    @app.cli.group("setup")
    def setup_cli():
        """First-run setup wizard (/setup)."""

    @setup_cli.command("code")
    def setup_code():
        """Print a one-time code for the /setup wizard (valid 30 minutes, replaces any earlier code).

        Only works while no user exists. The code is shown here once and never logged; Redis keeps only
        its SHA-256.
        """
        from datetime import datetime, timedelta, timezone

        from app.modules import setup

        try:
            present = setup.users_exist()
        except Exception as exc:
            raise click.ClickException(f"database unavailable or not migrated ({type(exc).__name__})") from None
        if present:
            raise click.ClickException("setup is closed: a user already exists (use `flask users create-admin`)")
        try:
            code = setup.generate_code()
        except Exception as exc:
            raise click.ClickException(f"Redis unavailable ({type(exc).__name__})") from None
        expires = datetime.now(timezone.utc) + timedelta(seconds=setup.CODE_TTL_SEC)
        click.echo(f"Setup code: {code}")
        click.echo(f"Valid once, until {expires:%Y-%m-%d %H:%M} UTC. Open /setup/ in the browser and enter it.")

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

    @app.cli.group("integrations")
    def integrations_cli():
        """Integration configuration."""

    @integrations_cli.command("report-limits")
    def report_limits():
        """Report providers configured above the per-provider limit. Changes nothing.

        Existing rows are never removed automatically: this lists what to retire by hand.
        """
        from app.extensions import db
        from app.models import Integration
        from app.services import providers

        over = providers.over_limit()
        if not over:
            click.echo(f"All providers are within the limit of {providers.MAX_PER_PROVIDER}.")
            return
        for provider, ids in over.items():
            rows = db.session.scalars(
                db.select(Integration).where(Integration.provider == provider).order_by(Integration.id)).all()
            click.echo(f"{provider}: {len(ids)} configurations, limit {providers.MAX_PER_PROVIDER}")
            for row in rows:
                click.echo(f"  #{row.id}  {row.name}  status={row.status}  created={row.created_at:%Y-%m-%d}")
        click.echo("\nNothing was changed. Retire the extra rows in Settings -> Integrations, "
                   "or set their status to 'archived'. Creating new ones is already refused.")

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
        from app.jobs.rq_safety import SERIALIZER, SafeJob

        q_name = queue or app.config["RQ_QUEUE"]
        if q_name == "payments" and app.config.get("PAYMENTS_ENABLED") is True:
            from app.services.payments.chain import nodes
            from app.services.payments.chain.rpc_transport import RpcTransport

            try:
                nodes.from_config(app.config)
                RpcTransport.from_config(app.config)
            except nodes.NodeConfigError as exc:
                raise click.ClickException(f"Invalid payments worker configuration ({exc})") from None
        from app.jobs.core import bind_worker_queues

        bind_worker_queues([q_name])  # the queue guard trusts this list, not the job's origin in Redis
        redis = get_redis()
        # JSON payloads and an allow-listed callable: a Redis write must not become code execution.
        Worker([Queue(q_name, connection=redis, serializer=SERIALIZER, job_class=SafeJob)], connection=redis,
               serializer=SERIALIZER, job_class=SafeJob).work(
            with_scheduler=True, burst=burst, logging_level="INFO")
