from flask import Blueprint

ui = Blueprint("ui", __name__)
api = Blueprint("api", __name__, url_prefix="/api/v1")


def register_all(app) -> None:
    """Register the blueprints of this process's role (`HUB_ROLE`, ADR-012).

    "shop" gets the Client Hub, the buyer pages and health only: the panel, the JSON API, login and
    the setup wizard are not registered at all, so no URL in that process can reach them.
    """
    # Job handlers register on import. Both roles need them: a claim on /d/* enqueues
    # `delivery.action`, a Telegram handoff its relay job; without them `create_job` fails.
    from app.jobs import handlers  # noqa: F401
    from app.modules.health import bp as health_bp
    from app.modules.public import bp as public_bp

    if app.config.get("HUB_ROLE") == "shop":
        from app.modules.shop import bp as shop_bp

        app.register_blueprint(health_bp)
        app.register_blueprint(public_bp)
        app.register_blueprint(shop_bp)
        return

    from app.modules import (  # noqa: F401  (route registration side effects)
        admin,
        api_tokens,
        dashboard,
        delivery,
        health,
        integrations,
        notifications,
        operations,
    )
    from app.modules.auth_routes import bp as auth_bp
    from app.modules.setup import bp as setup_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(health_bp)
    app.register_blueprint(public_bp)
    app.register_blueprint(setup_bp)
    app.register_blueprint(ui)
    app.register_blueprint(api)
