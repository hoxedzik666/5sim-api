"""WAF panel application (`panels.waf_panel.wsgi:app`)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from flask import Flask

from panels.common.factory import NavItem, PanelSpec, create_panel_app
from panels.config import PanelConfig, load_config
from panels.waf_panel import views, views_config  # noqa: F401 - views_config registers routes on views.bp
from panels.waf_panel.models import AUTH

NAV = (
    NavItem("waf.overview", "nav.overview"),
    NavItem("waf.apps", "nav.apps"),
    NavItem("waf.rules", "nav.rules"),
    NavItem("waf.events", "nav.events"),
    NavItem("waf.ips", "nav.ips"),
    NavItem("waf.payloads", "nav.payloads", role="owner"),
    NavItem("waf.deception", "nav.deception"),
    NavItem("waf.ddos", "nav.ddos"),
    NavItem("waf.config", "nav.config"),
    NavItem("admin.audit_log", "nav.audit", role="operator"),
    NavItem("admin.users", "nav.users", role="owner"),
)

SPEC = PanelSpec(
    name="waf",
    schema="waf",
    title_key="waf.brand",
    models=AUTH,
    home_endpoint="waf.overview",
    totp_issuer="WAF panel",
    blueprints=(views.bp,),
    nav=NAV,
    template_folder=Path(__file__).resolve().parent / "templates",
)


def create_app(config: PanelConfig | None = None) -> Flask:
    cfg = config or load_config(required=SPEC.required_secrets)
    nav = tuple(replace(n, role=cfg.payload_cache_role) if n.endpoint == "waf.payloads" else n for n in NAV)
    return create_panel_app(replace(SPEC, nav=nav), cfg)
