"""Template helpers: navigation, table cells, badges, dates and pagination links."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from flask import Flask, request, url_for
from flask_login import current_user
from markupsafe import Markup, escape

from app.common.i18n import t

# Delivery Hub navigation (ADR-009). The panel reads as a top bar of a few tabs, each grouping the
# routes a seller thinks of together; second-level items render as a sub-nav under the active tab.
# Operations Hub leftovers (projects, resources, runbooks, monitors, alerts, channels, usage, costs,
# budgets) and schedules are intentionally absent from the menu — their routes still exist.
# Each item is (endpoint, label-key, permission, prefixes) where `prefixes` are endpoint prefixes
# that also light up the tab (so a detail/new/edit route keeps its parent tab active).
NAV = [
    ("nav.group.sales", "bi-bag-check", [
        ("ui.links_list", "nav.links", "view", ("ui.links_", "ui.link_")),
        ("ui.products_list", "nav.products", "view", ("ui.products_", "ui.product_")),
    ]),
    ("nav.group.accounts", "bi-person-vcard", [
        ("ui.stock_list", "nav.stock", "view", ("ui.stock_",)),
        ("ui.telegram_hub", "nav.telegram", "stock.write", ("ui.telegram_",)),
    ]),
    ("nav.jobs", "bi-list-task", [
        ("ui.jobs_list", "nav.jobs", "view", ("ui.jobs_", "ui.job_")),
    ]),
    ("settings.integrations", "bi-plugin", [
        ("ui.integration_settings_page", "settings.integrations", "integrations.write",
         ("ui.integration", "ui.actions_", "ui.action_", "ui.bot", "ui.rotate")),
    ]),
    ("nav.group.settings", "bi-gear", [
        ("ui.settings_page", "nav.settings", "settings.manage", ("ui.settings_",)),
        ("ui.users_list", "nav.users", "users.manage", ("ui.users_", "ui.user_")),
        ("ui.audit_list", "nav.audit", "view", ("ui.audit_",)),
    ]),
]

# Bootstrap Icons (bi-*) per nav endpoint; endpoints without an entry get NAV_ICON_DEFAULT.
NAV_ICONS = {
    "ui.overview": "bi-speedometer2",
    "ui.links_list": "bi-link-45deg",
    "ui.products_list": "bi-box-seam",
    "ui.stock_list": "bi-archive",
    "ui.telegram_hub": "bi-telegram",
    "ui.jobs_list": "bi-list-task",
    "ui.integration_settings_page": "bi-plugin",
    "ui.audit_list": "bi-journal-text",
    "ui.users_list": "bi-people",
    "ui.settings_page": "bi-gear",
}
NAV_ICON_DEFAULT = "bi-dot"

_SUCCESS = {"active", "up", "succeeded", "ok", "resolved", "true", "available", "delivered"}
_WARNING = {"paused", "deprecated", "acknowledged", "warning", "expired", "revoked", "disabled"}
_DANGER = {"down", "failed", "critical", "open", "false"}
_INFO = {"running", "queued", "reserved", "claimed"}

DETAIL_ENDPOINTS = {"project": "ui.projects_detail", "integration": "ui.integrations_detail",
                    "resource": "ui.resources_detail", "monitor": "ui.monitors_detail", "product": "ui.products_detail"}


def badge_class(value: Any) -> str:
    key = str(value).lower()
    if key in _SUCCESS:
        return "badge-success"
    if key in _DANGER:
        return "badge-danger"
    if key in _WARNING:
        return "badge-warning"
    if key in _INFO:
        return "badge-info"
    return ""


def badge(value: Any, prefix: str = "status") -> Markup:
    if value is None or value == "":
        return Markup('<span class="subtle">—</span>')
    label = t(f"{prefix}.{value}")
    return Markup('<span class="badge {}">{}</span>').format(badge_class(value), label)


def fmt_dt(value: datetime | None, with_seconds: bool = False) -> Markup:
    if value is None:
        return Markup('<span class="subtle">—</span>')
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    value = value.astimezone(timezone.utc)
    text = value.strftime("%Y-%m-%d %H:%M:%S" if with_seconds else "%Y-%m-%d %H:%M")
    return Markup('<time datetime="{}" class="nowrap">{} UTC</time>').format(value.isoformat(), text)


def fmt_interval(seconds: int | None) -> str:
    if not seconds:
        return "—"
    if seconds % 86400 == 0:
        return f"{seconds // 86400} d"
    if seconds % 3600 == 0:
        return f"{seconds // 3600} h"
    if seconds % 60 == 0:
        return f"{seconds // 60} min"
    return f"{seconds} s"


def fmt_money(value: Any, currency: str = "") -> str:
    if value is None:
        return "—"
    try:
        number = Decimal(str(value))
    except (ArithmeticError, ValueError):
        return f"{value} {currency}".strip()
    if number != 0 and abs(number) < Decimal("0.01"):
        text = format(number.normalize(), "f")  # e.g. 0.002 — do not round sub-cent prices to 0.00
    else:
        text = f"{number:,.2f}".replace(",", " ")
    return f"{text} {currency}".strip()


def pct_bucket(pct: float | None) -> int:
    if pct is None:
        return 0
    return int(min(100, max(0, round(pct / 10) * 10)))


def cell(spec, obj, column) -> Markup:
    """Render one list-table cell according to Column.kind."""
    kind = column.kind
    value = column.getter(obj) if column.getter else getattr(obj, column.attr, None)
    if kind == "link":
        return Markup('<a href="{}">{}</a>').format(url_for(f"ui.{spec.name}_detail", obj_id=obj.id), value or "—")
    if kind == "status":
        return badge(value)
    if kind.startswith("enum:"):
        return escape(t(f"{kind[5:]}.{value}")) if value else Markup('<span class="subtle">—</span>')
    if kind == "tags":
        return Markup("").join(Markup('<span class="tag">{}</span>').format(tag) for tag in (value or []))
    if kind == "datetime":
        return fmt_dt(value)
    if kind == "bool":
        return badge("true" if value else "false", "bool")
    if kind == "ref":
        if value is None:
            return Markup('<span class="subtle">—</span>')
        endpoint = DETAIL_ENDPOINTS.get(column.attr)
        label = getattr(value, "name", str(value))
        return Markup('<a href="{}">{}</a>').format(url_for(endpoint, obj_id=value.id), label) if endpoint else escape(label)
    if kind == "money":
        return escape(fmt_money(value, getattr(obj, "currency", "")))
    if kind == "interval":
        return escape(fmt_interval(value))
    if kind == "test":
        if value is None:
            return badge("untested", "test")
        return badge("ok" if value else "failed", "test")
    if kind == "budget":
        from app.jobs.handlers import budget_spend

        spend = budget_spend(obj)
        pct = float(spend * 100 / obj.limit_amount) if obj.limit_amount else 0.0
        level = "is-danger" if pct >= 100 else ("is-warning" if pct >= obj.alert_threshold_pct else "")
        return Markup('<div class="bar {} bar-{}" role="img" aria-label="{}"><span></span></div>'
                      '<span class="subtle">{} · {}%</span>').format(
            level, pct_bucket(pct), f"{pct:.0f}%", fmt_money(spend, obj.currency), f"{pct:.0f}")
    if value is None or value == "":
        return Markup('<span class="subtle">—</span>')
    return escape(value)


def page_url(page: int) -> str:
    params: dict[str, Any] = {**(request.view_args or {}), **request.args.to_dict(), "page": str(page)}
    return url_for(request.endpoint or "ui.overview", **params)


def field_error(code: str | None) -> str:
    return t(f"error.{code}") if code else ""


def register(app: Flask) -> None:
    app.jinja_env.globals.update(NAV=NAV, NAV_ICONS=NAV_ICONS, NAV_ICON_DEFAULT=NAV_ICON_DEFAULT,
                                 badge=badge, fmt_dt=fmt_dt, fmt_interval=fmt_interval,
                                 fmt_money=fmt_money, cell=cell, page_url=page_url, field_error=field_error,
                                 pct_bucket=pct_bucket, badge_class=badge_class)
    app.jinja_env.filters["format_role"] = lambda name: t(f"role.{name}")
    app.jinja_env.filters["tuple_role"] = lambda name: (name, t(f"role.{name}"))

    @app.context_processor
    def _nav_counts():
        if not getattr(current_user, "is_authenticated", False) or request.path.startswith("/api/"):
            return {}

        def open_alerts() -> int:
            from app.extensions import db
            from app.models import Alert

            try:
                return int(db.session.scalar(db.select(db.func.count(Alert.id)).where(Alert.status == "open")) or 0)
            except Exception:  # the nav badge must never break a page (e.g. the error page during an outage)
                db.session.rollback()
                return 0

        return {"open_alerts": open_alerts}
