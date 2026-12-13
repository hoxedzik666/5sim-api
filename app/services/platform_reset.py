"""Platform reset (stage 8, decision R2, ADR-013): wipe the hub's data and keep one account.

What goes, in one transaction: product actions, delivery links, stock items (with their encrypted
secrets), products, jobs, schedules, notification channels, alerts, API tokens, integrations, stored
secrets (`secret_refs`), site builder pages (`site_pages`, ADR-019), extra projects, every owner
setting and every user except the one running the reset. That account keeps its password and its
authenticator (it has just proved both; dropping the authenticator would let anyone who knows the
password enrol their own first), must choose a new password, and every session of it ends
(`session_version + 1`).

What stays, on purpose:
* `audit_events` - append-only by a database trigger; the reset itself is recorded there. Deleted
  users' events keep their `actor_label` (the trigger allows only the FK's own SET NULL).
* `roles` - a dictionary, not data; the default project `5sim-api` (a fresh install has it too).
* Files: database backups in BACKUP_DIR and encrypted session files in SESSIONS_DIR (the screen says so).

The caller (`app/modules/admin.py`) checks password, TOTP, the typed phrase and the confirmation, and
takes a backup first. `reset_platform` then locks the tables and checks again that no work is in
flight and that nothing changed while the backup ran, so it never deletes rows the backup lacks.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import text

from app.extensions import db
from app.jobs.core import now
from app.models import (
    Alert,
    ApiToken,
    AppSetting,
    DeliveryLink,
    Integration,
    Job,
    NotificationChannel,
    Order,
    Product,
    ProductAction,
    Project,
    Schedule,
    SecretRef,
    SitePage,
    StockItem,
    User,
)
from app.services import delivery

#: `app_settings` key written after a reset ({"at": ISO time, "by": user id, "backup": file name}).
LAST_RESET_KEY = "platform.last_reset"
#: The project a fresh install gets from migration 0008; the reset keeps it.
DEFAULT_PROJECT_SLUG = "5sim-api"

#: Audit detail names for tables whose own name the audit scrubber drops as secret-looking
#: (`token`, `secret`), so the reset's record keeps a count for every table.
_AUDIT_NAMES = {"api_tokens": "api_access", "secret_refs": "stored_credentials"}
#: How long the reset waits for row locks held by other requests before giving up (busy, retry).
LOCK_TIMEOUT = "5s"

#: Deletion order respects the RESTRICT foreign keys (actions → integrations, links/stock → products).
_TABLES: tuple[tuple[str, Any], ...] = (
    ("product_actions", ProductAction),
    ("delivery_links", DeliveryLink),
    ("stock_items", StockItem),
    ("products", Product),
    ("jobs", Job),
    ("schedules", Schedule),
    ("notification_channels", NotificationChannel),
    ("alerts", Alert),
    ("api_tokens", ApiToken),
    ("integrations", Integration),
    ("secret_refs", SecretRef),
    ("site_pages", SitePage),
)


def installation_name() -> str:
    """The phrase the owner types to confirm: the database name (stable and specific to this install)."""
    return str(db.engine.url.database or "hub")


def preview(actor: User) -> dict[str, int]:
    """Row counts the reset would delete (for the confirmation screen)."""
    counts = {name: int(db.session.scalar(db.select(db.func.count()).select_from(model)) or 0)
              for name, model in _TABLES}
    counts["projects"] = int(db.session.scalar(db.select(db.func.count()).select_from(Project)
                                               .where(Project.slug != DEFAULT_PROJECT_SLUG)) or 0)
    counts["app_settings"] = int(db.session.scalar(db.select(db.func.count()).select_from(AppSetting)) or 0)
    counts["users"] = int(db.session.scalar(db.select(db.func.count()).select_from(User)
                                            .where(User.id != actor.id)) or 0)
    return counts


class ResetBusy(Exception):
    """The reset must not run now; `reason` is an i18n error code (`error.<reason>`)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def busy_reason() -> str | None:
    """Why a reset must wait or is forbidden for an installation with orders."""
    if db.session.scalar(db.select(db.exists().where(Order.id.is_not(None)))):
        return "reset_payments_present"
    if db.session.scalar(db.select(db.func.count()).select_from(Job).where(Job.status == "running")):
        return "reset_jobs_running"
    if db.session.scalar(db.select(db.func.count()).select_from(DeliveryLink)
                         .where(DeliveryLink.status.in_(delivery.HANDOFF_LINK_STATUSES))):
        return "reset_handoff_in_progress"
    return None


def comparable(counts: dict[str, int]) -> dict[str, int]:
    """Counts that must not change while the backup runs (jobs do: the backup itself is one)."""
    return {name: n for name, n in counts.items() if name != "jobs"}


def audit_details(backup_file: str, counts: dict[str, int]) -> dict[str, Any]:
    """Flat audit details (nested values would be stored as text): the backup and one count per table."""
    details: dict[str, Any] = {"backup": backup_file}
    details.update({f"deleted_{_AUDIT_NAMES.get(name, name)}": n for name, n in counts.items()})
    return details


def reset_platform(actor: User, backup_file: str, expected: dict[str, int] | None = None) -> dict[str, int]:
    """Delete everything listed in the module docstring; the caller records the audit event and commits.

    Runs inside the caller's transaction: if anything fails, the caller rolls back and nothing is gone.
    First it locks every affected table against writes (reads go on), then checks again for running
    jobs and handoffs, and, with `expected` (the `preview` taken before the backup), that no row was
    added or removed meanwhile. Raises ResetBusy otherwise, or when a lock is not granted in time.
    """
    db.session.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
    tables = [model.__tablename__ for _, model in _TABLES] + ["orders", "projects", "app_settings", "users"]
    try:
        db.session.execute(text(f"LOCK TABLE {', '.join(tables)} IN EXCLUSIVE MODE"))
    except Exception as exc:  # lock_timeout → OperationalError; the caller rolls back
        raise ResetBusy("reset_busy") from exc
    reason = busy_reason()
    if reason:
        raise ResetBusy(reason)
    if expected is not None and comparable(preview(actor)) != comparable(expected):
        raise ResetBusy("reset_data_changed")
    counts: dict[str, int] = {}
    for name, model in _TABLES:
        counts[name] = int(db.session.execute(db.delete(model)).rowcount or 0)  # type: ignore[attr-defined]
    counts["projects"] = int(db.session.execute(
        db.delete(Project).where(Project.slug != DEFAULT_PROJECT_SLUG)).rowcount or 0)  # type: ignore[attr-defined]
    counts["app_settings"] = int(db.session.execute(db.delete(AppSetting)).rowcount or 0)  # type: ignore[attr-defined]
    counts["users"] = int(db.session.execute(
        db.delete(User).where(User.id != actor.id)).rowcount or 0)  # type: ignore[attr-defined]
    db.session.execute(db.update(User).where(User.id == actor.id).values(
        must_change_password=True, session_version=User.session_version + 1))
    db.session.add(AppSetting(key=LAST_RESET_KEY, value={"at": now().isoformat(), "by": actor.id,
                                                         "backup": backup_file}))
    return counts
