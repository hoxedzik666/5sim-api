"""Infra admin application (`panels.infra_admin.wsgi:app`, INFRA_V2 7.2, contract sections 2 and 7)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from flask import Flask

from panels.common.factory import NavItem, PanelSpec, create_panel_app
from panels.config import PanelConfig
from panels.infra_admin import views
from panels.infra_admin.models import AUTH

NAV = (
    NavItem("infra.services", "infra.nav.services"),
    NavItem("infra.resources", "infra.nav.resources"),
    NavItem("infra.networks", "infra.nav.networks"),
    NavItem("infra.wireguard", "infra.nav.wireguard"),
    NavItem("infra.backups", "infra.nav.backups"),
    NavItem("infra.certificates", "infra.nav.certs"),
    NavItem("infra.apps", "infra.nav.apps"),
    NavItem("admin.audit_log", "nav.audit", role="operator"),
    NavItem("admin.users", "nav.users", role="owner"),
)

def _fmt_epoch(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return "—"
    try:
        return datetime.fromtimestamp(value, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (OverflowError, OSError, ValueError):
        return "—"


def _setup(app: Flask) -> None:
    app.jinja_env.filters["epoch"] = _fmt_epoch


SPEC = PanelSpec(
    name="infra",
    schema="infra",
    title_key="infra.brand",
    models=AUTH,
    home_endpoint="infra.services",
    totp_issuer="Infra admin",
    blueprints=(views.bp,),
    nav=NAV,
    template_folder=Path(__file__).resolve().parent / "templates",
    required_secrets=("DB_PASSWORD", "SECRET_KEY", "FERNET_KEY", "INFRA_STATUS_TOKEN"),
    setup=_setup,
)


def create_app(config: PanelConfig | None = None) -> Flask:
    return create_panel_app(SPEC, config)
