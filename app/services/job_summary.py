"""Jobs in plain language (stage 5): one-line descriptions, result summaries and error advice.

Everything here reads `jobs.params` / `jobs.result` / `jobs.error`, which never hold secrets
(ADR-009: handlers return counts, ids and masked values only; `logs.redact` scrubs `error`). The
helpers still pass only the fields they name, so a new key added to a result does not surface by
accident in a sentence: the generic fallback shows scalar values only, under their key.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from app.extensions import db
from app.models import DeliveryLink, Integration, Job, NotificationChannel, Product

#: Housekeeping the scheduler runs on its own; hidden from the job list unless asked for.
SYSTEM_TYPES = frozenset({"maintenance.prune", "links.expire", "stock.purge", "price.refresh",
                          "payments.reconcile", "payments.node_probe"})

#: Filter groups for the job list, in display order. A type missing here lands in "system".
GROUPS: dict[str, tuple[str, ...]] = {
    "sales": ("delivery.action", "tg_handoff", "tg_cleanup"),
    "telegram": ("tg_generator", "tg_manual_login", "tg_import_session"),
    "payments": ("payments.open_invoice", "payments.check_invoice", "payments.cancel_invoice",
                 "payments.witness_check", "payments.settle_manually", "payments.provider_test", "order.fulfill",
                 "bot.notify", "payments.reconcile", "payments.node_probe"),
    "integrations": ("integration.test", "integration.send_test", "channel.test", "alert.notify"),
    "system": ("maintenance.prune", "links.expire", "stock.purge", "price.refresh", "backup.create"),
}

#: Error families with their own advice (i18n `joberr.<family>`), matched as substrings of `jobs.error`.
#: Order matters: the first match wins, so specific families come before generic ones.
ERROR_FAMILIES = (
    "missing_secret", "bot_token_missing", "blocked_destination", "unsupported_url", "chat_id_required",
    "integration_not_found", "channel_not_found", "invalid_integration", "not_found", "link_not_claimed",
    "queue_unavailable", "unknown_job_type", "coingecko_unreachable", "no_rate", "telegram_rejected",
    "Timeout", "timeout",
)


def group_of(job_type: str) -> str:
    for group, types in GROUPS.items():
        if job_type in types:
            return group
    return "system"


def types_in(group: str, known: Iterable[str]) -> list[str]:
    """Registered job types of one filter group (an unknown group gives none)."""
    known = set(known)
    if group == "system":
        listed = {t for types in GROUPS.values() for t in types}
        return sorted(t for t in known if t in GROUPS["system"] or t not in listed)
    return [t for t in GROUPS.get(group, ()) if t in known]


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _ref(value: Any) -> str:
    number = _int(value)
    return f"#{number}" if number is not None else "—"


def _tail(phone: Any) -> str:
    """Last four digits of a phone number, never more (job params keep the full number)."""
    digits = "".join(ch for ch in str(phone or "") if ch.isdigit())
    return digits[-4:]


# ── One-line description (job list) ─────────────────────────────────────────
@dataclass(frozen=True)
class Description:
    key: str  # i18n key under `jobdesc.`
    values: dict[str, Any]


def _lookups(jobs: Iterable[Job]) -> dict[str, dict[int, Any]]:
    """Names for every link, product, integration and channel the page mentions: four queries at most."""
    want: dict[str, set[int]] = {"link": set(), "product": set(), "integration": set(), "channel": set()}
    for job in jobs:
        params = job.params or {}
        for kind, key in (("link", "link_id"), ("product", "product_id"), ("integration", "integration_id"),
                          ("channel", "channel_id")):
            value = _int(params.get(key))
            if value is not None:
                want[kind].add(value)
    found: dict[str, dict[int, Any]] = {kind: {} for kind in want}
    if want["link"]:
        rows = db.session.execute(db.select(DeliveryLink.id, DeliveryLink.product_id)
                                  .where(DeliveryLink.id.in_(want["link"]))).all()
        found["link"] = {row.id: row.product_id for row in rows}
        want["product"].update(pid for pid in found["link"].values() if pid is not None)
    if want["product"]:
        rows = db.session.execute(db.select(Product.id, Product.name).where(Product.id.in_(want["product"]))).all()
        found["product"] = {row.id: row.name for row in rows}
    if want["integration"]:
        rows = db.session.execute(db.select(Integration.id, Integration.name)
                                  .where(Integration.id.in_(want["integration"]))).all()
        found["integration"] = {row.id: row.name for row in rows}
    if want["channel"]:
        rows = db.session.execute(db.select(NotificationChannel.id, NotificationChannel.name)
                                  .where(NotificationChannel.id.in_(want["channel"]))).all()
        found["channel"] = {row.id: row.name for row in rows}
    return found


def _describe(job: Job, names: dict[str, dict[int, Any]]) -> Description | None:
    params = job.params or {}
    link_id = _int(params.get("link_id"))
    product_id = _int(params.get("product_id"))
    if product_id is None and link_id is not None:
        product_id = names["link"].get(link_id)
    product = names["product"].get(product_id) if product_id is not None else None
    product = product or (f"#{product_id}" if product_id is not None else "—")
    link = f"#{link_id}" if link_id is not None else "—"
    integration_id = _int(params.get("integration_id"))
    integration = names["integration"].get(integration_id) if integration_id is not None else None
    integration = integration or (f"#{integration_id}" if integration_id is not None else "—")
    channel_id = _int(params.get("channel_id"))
    channel = names["channel"].get(channel_id) if channel_id is not None else None
    channel = channel or (f"#{channel_id}" if channel_id is not None else "—")

    match job.type:
        case "delivery.action":
            return Description("delivery_action", {"product": product, "link": link})
        case "tg_handoff":
            return Description("tg_handoff", {"product": product, "link": link})
        case "tg_cleanup":
            return Description("tg_cleanup", {"item": _ref(params.get("item_id"))})
        case "tg_generator":
            return Description("tg_generator", {"product": product, "tail": _tail(params.get("phone")) or "—"})
        case "tg_manual_login":
            return Description("tg_manual_login", {"product": product, "tail": _tail(params.get("phone")) or "—"})
        case "tg_import_session":
            return Description("tg_import_session", {"product": product})
        case "integration.test":
            return Description("integration_test", {"integration": integration})
        case "integration.send_test":
            return Description("integration_send_test", {"integration": integration})
        case "channel.test":
            return Description("channel_test", {"channel": channel})
        case "alert.notify":
            return Description("alert_notify", {"alert": _ref(params.get("alert_id"))})
        case "payments.open_invoice" | "order.fulfill" | "bot.notify":
            return Description(job.type.replace(".", "_"), {"order": _ref(params.get("order_id"))})
        case ("payments.check_invoice" | "payments.cancel_invoice" | "payments.witness_check"
              | "payments.settle_manually"):
            return Description(job.type.replace(".", "_"), {"invoice": _ref(params.get("invoice_id"))})
        case "payments.reconcile" | "payments.node_probe" | "payments.provider_test":
            return Description(job.type.replace(".", "_"), {})
        case "maintenance.prune" | "links.expire" | "stock.purge" | "price.refresh" | "backup.create":
            return Description(job.type.replace(".", "_"), {})
    return None


def describe_many(jobs: list[Job]) -> dict[int, Description | None]:
    """One description per job id, with every name the page needs loaded in bulk (no N+1)."""
    names = _lookups(jobs)
    return {job.id: _describe(job, names) for job in jobs}


# ── Result summary (job detail) ─────────────────────────────────────────────
#: (label key under `jobsum.`, display value). Values are plain scalars; the template formats them.
Summary = list[tuple[str, Any]]
_FORMATTERS: dict[str, Callable[[dict[str, Any]], Summary]] = {}


def formatter(*types: str):
    def deco(fn: Callable[[dict[str, Any]], Summary]):
        for job_type in types:
            _FORMATTERS[job_type] = fn
        return fn
    return deco


def _pick(result: dict[str, Any], *keys: str) -> Summary:
    return [(key, result[key]) for key in keys if key in result and _scalar(result[key])]


def _scalar(value: Any) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


@formatter("integration.test", "integration.send_test")
def _integration(result: dict[str, Any]) -> Summary:
    return _pick(result, "ok", "status_code", "latency_ms", "message")


@formatter("channel.test")
def _channel(result: dict[str, Any]) -> Summary:
    return _pick(result, "ok", "kind")


@formatter("alert.notify")
def _alert(result: dict[str, Any]) -> Summary:
    return _pick(result, "skipped") if result.get("skipped") else _pick(result, "sent", "failed")


@formatter("maintenance.prune")
def _prune(result: dict[str, Any]) -> Summary:
    return [("pruned_jobs", result.get("jobs", 0)), ("pruned_alerts", result.get("alerts", 0))]


@formatter("backup.create")
def _backup(result: dict[str, Any]) -> Summary:
    size = _int(result.get("size"))
    return [*_pick(result, "file"), *([("size", f"{size / 1_048_576:.1f} MB")] if size is not None else [])]


@formatter("delivery.action")
def _action(result: dict[str, Any]) -> Summary:
    return _pick(result, "status_code", "shown_to_buyer")


@formatter("links.expire")
def _expire(result: dict[str, Any]) -> Summary:
    return [("expired", result.get("expired", 0))]


@formatter("stock.purge")
def _purge(result: dict[str, Any]) -> Summary:
    return [("purged_items", result.get("stock_items", 0)), ("purged_links", result.get("links", 0))]


@formatter("price.refresh")
def _price(result: dict[str, Any]) -> Summary:
    return _pick(result, "rate", "fetched_at")


@formatter("tg_generator")
def _generator(result: dict[str, Any]) -> Summary:
    return _pick(result, "order_id")


@formatter("tg_manual_login", "tg_import_session")
def _login(result: dict[str, Any]) -> Summary:
    tail = _tail(result.get("phone"))
    return [("phone_tail", f"••{tail}")] if tail else []


@formatter("tg_handoff")
def _handoff(result: dict[str, Any]) -> Summary:
    return _pick(result, "delivered")


@formatter("tg_cleanup")
def _cleanup(result: dict[str, Any]) -> Summary:
    return _pick(result, "item_id")


def summarize(job: Job) -> Summary:
    """Readable lines for a job's result; an unknown type shows its scalar result keys as labels."""
    result = job.result if isinstance(job.result, dict) else {}
    if not result:
        return []
    fn = _FORMATTERS.get(job.type)
    if fn is not None:
        return fn(result)
    return [(key, value) for key, value in result.items() if _scalar(value)]


def error_family(error: str | None) -> str | None:
    """The advice family of a stored job error (`joberr.<family>`), or None for an unknown error."""
    if not error:
        return None
    for family in ERROR_FAMILIES:
        if family in error:
            return "timeout" if family == "Timeout" else family
    return None
