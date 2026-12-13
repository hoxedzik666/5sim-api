"""Catalog of integration providers: what each one is for, what it needs, how it is verified.

Only providers with a working implementation belong here. Every entry is backed by a real consumer
in this app and by a branch in `outbound.test_integration`, so the panel never advertises a
connection the hub cannot actually make.

The catalog is data for the UI (icon, purpose, setup steps, example) and for the server (fixed
endpoint defaults, whether a secret is needed, whether a test message can be sent). Prose lives in
`app/i18n/{pl,en}.json` under `provider.<id>.*`; nothing user-visible is hard-coded here.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.extensions import db
from app.models import Integration

#: Maximum configurations per provider. Counted globally over `integrations.provider` and enforced
#: in `integrations._before_save`, which is the single save path for the panel form and for
#: `POST /api/v1/integrations` alike. The UI shows the count; it is not the only guard.
MAX_PER_PROVIDER = 3
MONEROPAY_ID = "moneropay"


@dataclass(frozen=True)
class Provider:
    id: str
    #: Bootstrap Icons class (the font is already vendored; no new asset).
    icon: str
    #: Integration columns the owner fills in. Everything else is either optional or in `defaults`.
    fields: tuple[str, ...]
    #: True when the connection cannot work without a credential in `secret_refs`.
    needs_secret: bool
    #: True when `integration.send_test` can deliver a real message for this provider.
    can_send_test: bool
    #: Values written on save so the owner cannot mistype an endpoint.
    defaults: dict[str, str] = field(default_factory=dict)
    #: How many numbered "where to get the data" steps exist as `provider.<id>.step<n>` keys.
    steps: int = 3

    @property
    def name_key(self) -> str:
        return f"provider.{self.id}"

    @property
    def purpose_key(self) -> str:
        return f"provider.{self.id}.purpose"

    @property
    def example_key(self) -> str:
        return f"provider.{self.id}.example"

    @property
    def step_keys(self) -> list[str]:
        return [f"provider.{self.id}.step{n}" for n in range(1, self.steps + 1)]

    def field_help_key(self, name: str) -> str:
        return f"provider.{self.id}.field.{name}"


CATALOG: dict[str, Provider] = {
    # The owner's own bot: product actions after a delivery, and the notification channel.
    "telegram_bot": Provider(
        id="telegram_bot", icon="bi-telegram",
        fields=("name", "secret", "project_id"),
        needs_secret=True, can_send_test=True, steps=4,
        defaults={"auth_type": "telegram_bot", "base_url": "https://api.telegram.org", "health_path": ""},
    ),
    # Signed HMAC-SHA256 webhook fired by `delivery.action` after a buyer claims a link.
    "generic_rest": Provider(
        id="generic_rest", icon="bi-hdd-network",
        fields=("name", "base_url", "auth_type", "secret", "project_id"),
        needs_secret=True, can_send_test=True, steps=3,
    ),
    # Virtual numbers for the Telegram account generator (ADR-011).
    "fivesim": Provider(
        id="fivesim", icon="bi-sim",
        fields=("name", "secret", "project_id"),
        needs_secret=True, can_send_test=False, steps=3,
        defaults={"auth_type": "bearer", "base_url": "https://5sim.net/v1", "health_path": "/user/profile"},
    ),
    # Public XMR/USD rate used to price products in Monero. Keyless: no secret field.
    "coingecko": Provider(
        id="coingecko", icon="bi-currency-exchange",
        fields=("name", "project_id"),
        needs_secret=False, can_send_test=False, steps=2,
        defaults={"auth_type": "none", "base_url": "https://api.coingecko.com/api/v3",
                  "health_path": "/simple/price"},
    ),
    MONEROPAY_ID: Provider(
        id=MONEROPAY_ID, icon="bi-wallet2", fields=("name", "project_id"),
        needs_secret=False, can_send_test=False, steps=0,
        defaults={"base_url": "", "health_path": "", "auth_type": "none", "auth_header": ""},
    ),
}

#: Stable order for the provider grid and for the `provider` choice list.
PROVIDER_IDS: tuple[str, ...] = tuple(CATALOG)


def get(provider_id: str | None) -> Provider | None:
    return CATALOG.get(provider_id or "")


def counts() -> dict[str, int]:
    """How many configurations exist per provider, including providers no longer in the catalog."""
    rows = db.session.execute(
        db.select(Integration.provider, db.func.count()).group_by(Integration.provider)).all()
    result = dict.fromkeys(PROVIDER_IDS, 0)
    for provider, total in rows:
        result[provider] = int(total)
    return result


def over_limit() -> dict[str, list[int]]:
    """Providers already past `MAX_PER_PROVIDER`, with the ids of their configurations.

    Nothing is deleted or disabled automatically: the owner decides which rows to retire. Creating
    further configurations for such a provider is refused, editing existing ones is not.
    """
    result: dict[str, list[int]] = {}
    for provider, total in counts().items():
        if total > MAX_PER_PROVIDER:
            result[provider] = [
                row.id for row in db.session.execute(
                    db.select(Integration.id).where(Integration.provider == provider)
                    .order_by(Integration.id)).all()
            ]
    return result


def grid() -> list[dict]:
    """Rows for the provider grid: catalog metadata plus the live count and limit state."""
    live = counts()
    return [
        {
            "provider": p,
            "count": live.get(p.id, 0),
            "limit": MAX_PER_PROVIDER,
            "full": live.get(p.id, 0) >= MAX_PER_PROVIDER,
            "over": live.get(p.id, 0) > MAX_PER_PROVIDER,
        }
        for p in CATALOG.values()
    ]
