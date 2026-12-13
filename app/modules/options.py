"""Choice lists shared by forms, filters and validation."""
from app.extensions import db
from app.models import Integration, Product, Project, User
from app.services.providers import PROVIDER_IDS

STATUSES = ("active", "paused", "deprecated", "archived")
ENVIRONMENTS = ("production", "staging", "development", "test")
#: Single source of truth: the provider catalog in `app/services/providers.py`.
PROVIDERS = PROVIDER_IDS
AUTH_TYPES = ("none", "bearer", "header", "basic", "telegram_bot")
SEVERITIES = ("info", "warning", "critical")
CHANNEL_KINDS = ("email", "telegram_bot")
PRODUCT_KINDS = ("secret_bundle", "action_only", "telegram_account", "file")
BUNDLE_MODES = ("pool", "shared")
ACTION_KINDS = ("webhook", "telegram_message")
STOCK_STATUSES = ("available", "reserved", "delivered", "disabled", "failed")
LINK_STATUSES = ("active", "claimed", "delivered", "failed", "expired", "revoked", "handoff")


def enum(values, prefix: str):
    return lambda: [(v, f"{prefix}.{v}") for v in values]


def projects():
    rows = db.session.execute(db.select(Project.id, Project.name).order_by(Project.name)).all()
    return [(r.id, r.name) for r in rows]


def users():
    rows = db.session.execute(db.select(User.id, User.email).where(User.is_active_flag.is_(True)).order_by(User.email)).all()
    return [(r.id, r.email) for r in rows]


def integrations(provider: str | None = None):
    def _list():
        q = db.select(Integration.id, Integration.name).order_by(Integration.name)
        if provider:
            q = q.where(Integration.provider == provider)
        return [(r.id, r.name) for r in db.session.execute(q).all()]
    return _list


def products(kind: str | None = None):
    def _list():
        q = db.select(Product.id, Product.name).order_by(Product.name)
        if kind:
            q = q.where(Product.kind == kind)
        return [(r.id, r.name) for r in db.session.execute(q).all()]
    return _list


def stock_products():
    """Products that receive manually managed stock through the shared warehouse page."""
    rows = db.session.execute(db.select(Product.id, Product.name)
                              .where(Product.kind.in_(("secret_bundle", "file")))
                              .order_by(Product.name)).all()
    return [(r.id, r.name) for r in rows]
