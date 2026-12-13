"""Select the configured payment integration without contacting the provider."""
from __future__ import annotations

from app.extensions import db
from app.models import Integration
from app.services.payments import ProviderUnavailable, policy
from app.services.payments.providers.base import PaymentProvider
from app.services.payments.providers.moneropay import MoneroPay
from app.services.providers import MONEROPAY_ID


def _configured():
    return db.select(Integration).where(Integration.provider == MONEROPAY_ID, Integration.status == "active")


def select_integration() -> Integration:
    """Choose one integration for a new order. Do not autoflush the caller's transaction."""
    policy.ensure_enabled()
    with db.session.no_autoflush:
        rows = db.session.scalars(_configured().limit(2)).all()
    if not rows:
        raise ProviderUnavailable("provider_not_configured")
    if len(rows) != 1:
        raise ProviderUnavailable("provider_ambiguous")
    return rows[0]


def active(integration_id: int | None = None) -> PaymentProvider:
    """Build the adapter without I/O to MoneroPay. Pinned invoices can still be polled after intake stops."""
    if integration_id is None:
        select_integration()
    else:
        if type(integration_id) is not int or integration_id <= 0:
            raise ProviderUnavailable("provider_integration_unavailable")
        with db.session.no_autoflush:
            integration = db.session.scalar(_configured().where(Integration.id == integration_id))
        if integration is None:
            raise ProviderUnavailable("provider_integration_unavailable")
    return MoneroPay()
