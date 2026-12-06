"""5SIM API client for buying virtual phone numbers (Stage D)."""
import logging
from typing import Any

import requests as _requests

log = logging.getLogger(__name__)
_BASE = "https://5sim.net/v1"
_GUEST_HEADERS = {"Accept": "application/json"}


class FiveSimClient:
    def __init__(self, api_key: str) -> None:
        self._s = _requests.Session()
        self._s.headers.update({"Authorization": f"Bearer {api_key}", "Accept": "application/json"})

    def buy_number(self, country: str, operator: str, product: str = "telegram") -> dict:
        r = self._s.get(f"{_BASE}/user/buy/activation/{country}/{operator}/{product}", timeout=15)
        r.raise_for_status()
        return r.json()

    def check_order(self, order_id: int) -> dict:
        r = self._s.get(f"{_BASE}/user/check/{order_id}", timeout=15)
        r.raise_for_status()
        return r.json()

    def finish_order(self, order_id: int) -> None:
        try:
            self._s.get(f"{_BASE}/user/finish/{order_id}", timeout=10)
        except Exception:
            log.warning("finish_order %s failed (non-fatal)", order_id)

    def cancel_order(self, order_id: int) -> None:
        try:
            self._s.get(f"{_BASE}/user/cancel/{order_id}", timeout=10)
        except Exception:
            log.warning("cancel_order %s failed (non-fatal)", order_id)


def guest_countries() -> dict[str, Any]:
    """All countries available on 5SIM. No API key required.

    Returns a dict keyed by the country slug used in other API calls, e.g.
    ``{"russia": {"iso": "ru", "prefix": "+7", "text_en": "Russia", ...}, ...}``.
    """
    r = _requests.get(f"{_BASE}/guest/countries", headers=_GUEST_HEADERS, timeout=15)
    r.raise_for_status()
    return r.json()


def guest_operators(country: str) -> dict[str, Any]:
    """Operators and their product catalogue for *country*. No API key required.

    Returns a dict keyed by operator slug.  Each value has a ``"products"`` dict keyed by
    product name (e.g. ``"telegram"``) with ``"Category"``, ``"Qty"`` and ``"Price"`` fields.
    """
    r = _requests.get(f"{_BASE}/guest/operators/{country}", headers=_GUEST_HEADERS, timeout=15)
    r.raise_for_status()
    return r.json()


def resolve_api_key() -> str:
    """The 5SIM key, from the panel first and the environment second.

    An active `fivesim` integration (Settings -> Integrations) lets the owner rotate the key and
    test it from the panel, with an audit trail. Installations that only ever set `FIVESIM_API_KEY`
    keep working unchanged. The value is returned to the caller and never logged.
    """
    from flask import current_app

    from app.extensions import db
    from app.models import Integration
    from app.services import outbound

    integration = db.session.scalar(
        db.select(Integration).where(Integration.provider == "fivesim", Integration.status == "active")
        .order_by(Integration.id))
    if integration is not None:
        key = outbound.integration_secret(integration)
        if key:
            return key
    return str(current_app.config.get("FIVESIM_API_KEY") or "")
