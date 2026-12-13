"""Template helpers: navigation, table cells, badges, dates, prices and pagination links."""
from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from flask import Flask, g, request, url_for
from flask_login import current_user
from markupsafe import Markup, escape

from app.common.i18n import t

# Delivery Hub navigation (ADR-009). The panel reads as a top bar of a few tabs, each grouping the
# routes a seller thinks of together; second-level items render as a sub-nav under the active tab.
# The Operations Hub modules (resources, runbooks, monitors, usage, costs, budgets, bots) were
# removed by migration 0007. Projects survived as the scope an integration is bound to, so they sit
# in Settings beside the integrations they group (stage 2); alerts and notification channels keep
# their tables and helpers but have no screens yet. Schedules are intentionally absent from the
# menu — their routes still exist.
# Each item is (endpoint, label-key, permission, prefixes) where `prefixes` are endpoint prefixes
# that also light up the tab (so a detail/new/edit route keeps its parent tab active).
NAV = [
    ("nav.group.sales", "bi-bag-check", [
        ("ui.links_list", "nav.links", "view", ("ui.links_", "ui.link_")),
        ("ui.products_list", "nav.products", "view", ("ui.products_", "ui.product_")),
        ("payments.index", "payments.title", "payments.view", ("payments.",)),
    ]),
    ("nav.group.accounts", "bi-person-vcard", [
        ("ui.stock_list", "nav.stock", "view", ("ui.stock_",)),
        ("ui.telegram_hub", "nav.telegram", "stock.write", ("ui.telegram_",)),
    ]),
    ("nav.jobs", "bi-list-task", [
        ("ui.jobs_list", "nav.jobs", "view", ("ui.jobs_", "ui.job_")),
    ]),
    ("nav.group.settings", "bi-gear", [
        ("ui.settings_page", "nav.settings", "settings.manage", ("ui.settings_",)),
        ("ui.integration_settings_page", "settings.integrations", "integrations.write",
         ("ui.integration", "ui.actions_", "ui.action_", "ui.rotate")),
        ("ui.notification_settings_page", "settings.notifications", "channels.write",
         ("ui.notification", "ui.channels_", "ui.channel_")),
        ("ui.api_tokens_list", "nav.api_tokens", "api_tokens.manage", ("ui.api_token",)),
        ("ui.projects_list", "nav.projects", "projects.write", ("ui.projects_", "ui.project_")),
        ("ui.users_list", "nav.users", "users.manage", ("ui.users_", "ui.user_")),
        ("ui.audit_list", "nav.audit", "view", ("ui.audit_",)),
    ]),
]

# Bootstrap Icons (bi-*) per nav endpoint; endpoints without an entry get NAV_ICON_DEFAULT.
NAV_ICONS = {
    "ui.overview": "bi-speedometer2",
    "ui.links_list": "bi-link-45deg",
    "ui.products_list": "bi-box-seam",
    "payments.index": "bi-wallet2",
    "ui.stock_list": "bi-archive",
    "ui.telegram_hub": "bi-telegram",
    "ui.jobs_list": "bi-list-task",
    "ui.integration_settings_page": "bi-plugin",
    "ui.projects_list": "bi-folder",
    "ui.audit_list": "bi-journal-text",
    "ui.users_list": "bi-people",
    "ui.settings_page": "bi-gear",
    "ui.notification_settings_page": "bi-bell",
    "ui.api_tokens_list": "bi-key",
}
NAV_ICON_DEFAULT = "bi-dot"

_SUCCESS = {"active", "up", "succeeded", "ok", "resolved", "true", "available", "delivered"}
_WARNING = {"paused", "deprecated", "acknowledged", "warning", "expired", "revoked", "disabled"}
_DANGER = {"down", "failed", "critical", "open", "false"}
_INFO = {"running", "queued", "reserved", "claimed"}

#: `ref` columns link to the detail page of the referenced object; a kind without an entry renders
#: as plain text.
DETAIL_ENDPOINTS = {"integration": "ui.integrations_detail", "product": "ui.products_detail",
                    "project": "ui.projects_detail"}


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
    if kind == "price":  # a USD price plus its Monero equivalent, when a fresh rate is stored
        if value is None:
            return Markup('<span class="subtle">—</span>')
        usd = Markup('<span class="mono-num">{}</span>').format(fmt_money(value, "USD"))
        xmr = xmr_price(value)
        if xmr is None:
            return usd
        return usd + Markup('<div class="subtle mono-num">{}</div>').format(t("price.approx_xmr", amount=xmr["amount"]))
    if kind == "interval":
        return escape(fmt_interval(value))
    if kind == "test":
        if value is None:
            return badge("untested", "test")
        return badge("ok" if value else "failed", "test")
    if value is None or value == "":
        return Markup('<span class="subtle">—</span>')
    return escape(value)


def page_url(page: int) -> str:
    params: dict[str, Any] = {**(request.view_args or {}), **request.args.to_dict(), "page": str(page)}
    return url_for(request.endpoint or "ui.overview", **params)


def field_error(code: str | None) -> str:
    return t(f"error.{code}") if code else ""


#: A quote older than this is not shown: a day-old crypto rate is worse than no number at all.
XMR_RATE_MAX_AGE = timedelta(hours=24)
_MISSING = object()  # "not looked up yet", so a cached None still counts as an answer


def _xmr_rate() -> tuple[Decimal, datetime] | None:
    """The stored XMR/USD quote, or None when it is missing, unusable or stale.

    Looked up once per request (a product list asks for it on every row) and never allowed to
    raise: a missing rate hides the XMR line, it does not break the page.
    """
    try:
        cached = getattr(g, "_hub_xmr_rate", _MISSING)
    except RuntimeError:  # no application context
        cached = _MISSING
    if cached is not _MISSING:
        return cached  # type: ignore[return-value]
    rate: tuple[Decimal, datetime] | None = None
    try:
        from app.extensions import db
        from app.jobs.handlers import XMR_RATE_KEY
        from app.models import AppSetting

        row = db.session.get(AppSetting, XMR_RATE_KEY)
        value = row.value if row is not None else None
        if isinstance(value, dict):
            amount = Decimal(str(value.get("rate")))
            fetched_at = datetime.fromisoformat(str(value.get("fetched_at")))
            if fetched_at.tzinfo is None:
                fetched_at = fetched_at.replace(tzinfo=timezone.utc)
            fresh = datetime.now(timezone.utc) - fetched_at < XMR_RATE_MAX_AGE
            if amount.is_finite() and amount > 0 and fresh:
                rate = (amount, fetched_at)
    except (InvalidOperation, TypeError, ValueError):
        rate = None
    except Exception:  # a database hiccup must not take the page down (same rule as the nav badge)
        from app.extensions import db

        db.session.rollback()
        rate = None
    with contextlib.suppress(RuntimeError):  # no application context: nothing to cache on
        g._hub_xmr_rate = rate
    return rate


def xmr_price(price_usd: Decimal | None) -> dict[str, Any] | None:
    """The Monero equivalent of a USD price: {amount, rate, fetched_at}, or None when unknown."""
    if price_usd is None:
        return None
    try:
        usd = Decimal(str(price_usd))
    except (InvalidOperation, TypeError, ValueError):
        return None
    quote = _xmr_rate()
    if quote is None or not usd.is_finite():
        return None
    rate, fetched_at = quote
    amount = (usd / rate).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    return {"amount": format(amount, "f"), "rate": format(rate, "f"), "fetched_at": fetched_at}


def _provider_meta(provider_id: str | None):
    """Catalog entry for a provider, or None. Lets a form template show the right setup guide."""
    from app.services import providers

    return providers.get(provider_id)


def register(app: Flask) -> None:
    app.jinja_env.globals.update(NAV=NAV, NAV_ICONS=NAV_ICONS, NAV_ICON_DEFAULT=NAV_ICON_DEFAULT,
                                 badge=badge, fmt_dt=fmt_dt, fmt_interval=fmt_interval,
                                 fmt_money=fmt_money, cell=cell, page_url=page_url, field_error=field_error,
                                 badge_class=badge_class, provider_meta=_provider_meta, xmr_price=xmr_price)
    app.jinja_env.filters["format_role"] = lambda name: t(f"role.{name}")
    app.jinja_env.filters["tuple_role"] = lambda name: (name, t(f"role.{name}"))

    @app.context_processor
    def _nav_counts():
        if not getattr(current_user, "is_authenticated", False) or request.path.startswith("/api/"):
            return {}

        from app.extensions import db

        def open_alerts() -> int:
            from app.models import Alert

            try:
                return int(db.session.scalar(db.select(db.func.count(Alert.id)).where(Alert.status == "open")) or 0)
            except Exception:  # the nav badge must never break a page (e.g. the error page during an outage)
                db.session.rollback()
                return 0

        def recent_alerts() -> list:
            from app.modules.notifications import recent_alerts as fetch

            try:
                return fetch()
            except Exception:  # same rule as the count: the bell never breaks a page
                db.session.rollback()
                return []

        return {"open_alerts": open_alerts, "recent_alerts": recent_alerts}
