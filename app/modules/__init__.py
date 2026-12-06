from flask import Blueprint

ui = Blueprint("ui", __name__)
api = Blueprint("api", __name__, url_prefix="/api/v1")


def register_all(app) -> None:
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
    from app.modules.health import bp as health_bp
    from app.modules.public import bp as public_bp
    from app.modules.setup import bp as setup_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(health_bp)
    app.register_blueprint(public_bp)
    app.register_blueprint(setup_bp)
    app.register_blueprint(ui)
    app.register_blueprint(api)
