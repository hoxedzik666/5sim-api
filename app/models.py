from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from flask_login import UserMixin
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Table,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import Base, db

if TYPE_CHECKING:  # Flask-SQLAlchemy builds db.Model at runtime; type-check against the declarative base
    Model = Base
else:
    Model = db.Model

PK = BigInteger()


def _now_col() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class TimestampMixin:
    created_at: Mapped[datetime] = _now_col()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


user_roles = Table(
    "user_roles",
    db.metadata,
    Column("user_id", BigInteger, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("role_id", BigInteger, ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True),
)


class Role(Model):
    __tablename__ = "roles"
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    name: Mapped[str] = mapped_column(String(32), unique=True)
    description: Mapped[str] = mapped_column(String(200), default="")


class User(UserMixin, TimestampMixin, Model):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    display_name: Mapped[str] = mapped_column(String(120), default="")
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active_flag: Mapped[bool] = mapped_column("is_active", Boolean, default=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    mfa_secret_enc: Mapped[str | None] = mapped_column(Text)
    mfa_last_step: Mapped[int | None] = mapped_column(BigInteger)
    session_version: Mapped[int] = mapped_column(Integer, default=1)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    roles: Mapped[list[Role]] = relationship(secondary=user_roles, lazy="selectin")

    @property
    def is_active(self) -> bool:  # used by Flask-Login
        return bool(self.is_active_flag)

    @property
    def role_names(self) -> set[str]:
        return {r.name for r in self.roles}

    @property
    def mfa_enabled(self) -> bool:
        return self.mfa_secret_enc is not None


class SecretRef(TimestampMixin, Model):
    __tablename__ = "secret_refs"
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    ciphertext: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=1)
    hint: Mapped[str] = mapped_column(String(16), default="••••")
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class Project(TimestampMixin, Model):
    __tablename__ = "projects"
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(80), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="active")
    tags: Mapped[list[str]] = mapped_column(ARRAY(String(40)), default=list)
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    owner: Mapped[User | None] = relationship(foreign_keys=[owner_id])


class Resource(TimestampMixin, Model):
    __tablename__ = "resources"
    __table_args__ = (Index("ix_resources_project_kind", "project_id", "kind"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(30))
    name: Mapped[str] = mapped_column(String(160))
    environment: Mapped[str] = mapped_column(String(20), default="production")
    status: Mapped[str] = mapped_column(String(20), default="active")
    url: Mapped[str] = mapped_column(String(500), default="")
    tags: Mapped[list[str]] = mapped_column(ARRAY(String(40)), default=list)
    notes: Mapped[str] = mapped_column(Text, default="")
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    project: Mapped[Project | None] = relationship()
    owner: Mapped[User | None] = relationship(foreign_keys=[owner_id])


class Integration(TimestampMixin, Model):
    __tablename__ = "integrations"
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    provider: Mapped[str] = mapped_column(String(30))
    base_url: Mapped[str] = mapped_column(String(500), default="")
    health_path: Mapped[str] = mapped_column(String(300), default="")
    auth_type: Mapped[str] = mapped_column(String(20), default="none")
    auth_header: Mapped[str] = mapped_column(String(80), default="")
    secret_ref_id: Mapped[int | None] = mapped_column(ForeignKey("secret_refs.id", ondelete="SET NULL"))
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(20), default="active")
    rate_limit_per_min: Mapped[int | None] = mapped_column(Integer)
    cost_per_call: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    notes: Mapped[str] = mapped_column(Text, default="")
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_test_ok: Mapped[bool | None] = mapped_column(Boolean)
    last_test_message: Mapped[str] = mapped_column(String(300), default="")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    secret: Mapped[SecretRef | None] = relationship()
    project: Mapped[Project | None] = relationship()


class Job(Model):
    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_status_queued", "status", "queued_at"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    type: Mapped[str] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(20), default="queued")
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[str] = mapped_column(String(500), default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    timeout_s: Mapped[int] = mapped_column(Integer, default=120)
    idempotency_key: Mapped[str | None] = mapped_column(String(160), unique=True)
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    schedule_id: Mapped[int | None] = mapped_column(ForeignKey("schedules.id", ondelete="SET NULL"))
    queued_at: Mapped[datetime] = _now_col()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    owner: Mapped[User | None] = relationship()


class Schedule(TimestampMixin, Model):
    __tablename__ = "schedules"
    __table_args__ = (
        CheckConstraint("interval_s IS NOT NULL OR run_at IS NOT NULL", name="ck_schedule_when"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    job_type: Mapped[str] = mapped_column(String(60))
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    interval_s: Mapped[int | None] = mapped_column(Integer)
    run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_job_id: Mapped[int | None] = mapped_column(BigInteger)
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    # Form helpers (the form edits minutes and one target id; storage keeps seconds and params).
    @property
    def interval_min(self) -> int | None:
        return self.interval_s // 60 if self.interval_s else None

    @property
    def target_id(self) -> int | None:
        return next(iter((self.params or {}).values()), None)


class Monitor(TimestampMixin, Model):
    __tablename__ = "monitors"
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(20))
    target: Mapped[str] = mapped_column(String(500), default="")
    integration_id: Mapped[int | None] = mapped_column(ForeignKey("integrations.id", ondelete="CASCADE"))
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"))
    interval_s: Mapped[int] = mapped_column(Integer, default=300)
    timeout_s: Mapped[int] = mapped_column(Integer, default=10)
    expected_status: Mapped[int] = mapped_column(Integer, default=200)
    failure_threshold: Mapped[int] = mapped_column(Integer, default=2)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_status: Mapped[str] = mapped_column(String(20), default="unknown")
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    integration: Mapped[Integration | None] = relationship()


class MonitorCheck(Model):
    __tablename__ = "monitor_checks"
    __table_args__ = (Index("ix_monitor_checks_monitor_time", "monitor_id", "checked_at"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    monitor_id: Mapped[int] = mapped_column(ForeignKey("monitors.id", ondelete="CASCADE"))
    ok: Mapped[bool] = mapped_column(Boolean)
    status_code: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    message: Mapped[str] = mapped_column(String(300), default="")
    checked_at: Mapped[datetime] = _now_col()


class Alert(Model):
    __tablename__ = "alerts"
    __table_args__ = (Index("ix_alerts_status", "status", "opened_at"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    source_type: Mapped[str] = mapped_column(String(30))
    source_id: Mapped[int | None] = mapped_column(BigInteger)
    severity: Mapped[str] = mapped_column(String(10), default="warning")
    title: Mapped[str] = mapped_column(String(200))
    message: Mapped[str] = mapped_column(String(1000), default="")
    status: Mapped[str] = mapped_column(String(15), default="open")
    opened_at: Mapped[datetime] = _now_col()
    acknowledged_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class NotificationChannel(TimestampMixin, Model):
    __tablename__ = "notification_channels"
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(20))
    target: Mapped[str] = mapped_column(String(254))
    integration_id: Mapped[int | None] = mapped_column(ForeignKey("integrations.id", ondelete="SET NULL"))
    min_severity: Mapped[str] = mapped_column(String(10), default="warning")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class UsageRecord(Model):
    __tablename__ = "usage_records"
    __table_args__ = (Index("ix_usage_time", "occurred_at"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    integration_id: Mapped[int | None] = mapped_column(ForeignKey("integrations.id", ondelete="SET NULL"))
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"))
    metric: Mapped[str] = mapped_column(String(60))
    quantity: Mapped[Decimal] = mapped_column(Numeric(16, 4), default=1)
    unit_cost: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=0)
    cost: Mapped[Decimal] = mapped_column(Numeric(14, 6), default=0)
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    source: Mapped[str] = mapped_column(String(20), default="manual")
    note: Mapped[str] = mapped_column(String(300), default="")
    occurred_at: Mapped[datetime] = _now_col()
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    integration: Mapped[Integration | None] = relationship()
    project: Mapped[Project | None] = relationship()


class Budget(TimestampMixin, Model):
    __tablename__ = "budgets"
    __table_args__ = (CheckConstraint("scope IN ('project','integration','global')", name="ck_budget_scope"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    scope: Mapped[str] = mapped_column(String(20))
    scope_id: Mapped[int | None] = mapped_column(BigInteger)
    limit_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    alert_threshold_pct: Mapped[int] = mapped_column(Integer, default=80)
    last_alerted_period: Mapped[str] = mapped_column(String(7), default="")


class Runbook(TimestampMixin, Model):
    __tablename__ = "runbooks"
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text, default="")
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"))
    resource_id: Mapped[int | None] = mapped_column(ForeignKey("resources.id", ondelete="SET NULL"))
    tags: Mapped[list[str]] = mapped_column(ARRAY(String(40)), default=list)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    project: Mapped[Project | None] = relationship()
    resource: Mapped[Resource | None] = relationship()


class AuditEvent(Model):
    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_created", "created_at"), Index("ix_audit_target", "target_type", "target_id"))
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    actor_label: Mapped[str] = mapped_column(String(254), default="system")
    action: Mapped[str] = mapped_column(String(60))
    target_type: Mapped[str] = mapped_column(String(40), default="")
    target_id: Mapped[str] = mapped_column(String(40), default="")
    ip: Mapped[str] = mapped_column(String(64), default="")
    request_id: Mapped[str] = mapped_column(String(40), default="")
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = _now_col()


class AppSetting(Model):
    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = _now_col()


# ── Delivery Hub (ADR-009) ───────────────────────────────────────────────────
class Product(TimestampMixin, Model):
    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("kind IN ('secret_bundle', 'action_only', 'telegram_account')", name="ck_products_kind"),
        CheckConstraint("bundle_mode IN ('pool', 'shared')", name="ck_products_bundle_mode"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(20), default="secret_bundle")
    bundle_mode: Mapped[str] = mapped_column(String(10), default="pool")
    buyer_title: Mapped[str] = mapped_column(String(200), default="")
    buyer_instructions: Mapped[str] = mapped_column(Text, default="")
    default_ttl_h: Mapped[int] = mapped_column(Integer, default=72)
    default_max_views: Mapped[int] = mapped_column(Integer, default=3)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class StockItem(TimestampMixin, Model):
    __tablename__ = "stock_items"
    __table_args__ = (
        Index("ix_stock_product_status", "product_id", "status"),
        CheckConstraint("status IN ('available', 'reserved', 'delivered', 'disabled', 'failed')",
                        name="ck_stock_status"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="RESTRICT"))
    label: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(15), default="available")
    payload_enc: Mapped[str] = mapped_column(Text, default="")  # Fernet(JSON); empty once purged
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    reserved_link_id: Mapped[int | None] = mapped_column(BigInteger)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    purge_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    product: Mapped[Product] = relationship()


class DeliveryLink(TimestampMixin, Model):
    __tablename__ = "delivery_links"
    __table_args__ = (
        Index("ix_links_status_expires", "status", "expires_at"),
        CheckConstraint("status IN ('active', 'claimed', 'delivered', 'failed', 'expired', 'revoked', 'handoff')",
                        name="ck_links_status"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="RESTRICT"))
    stock_item_id: Mapped[int | None] = mapped_column(ForeignKey("stock_items.id", ondelete="SET NULL"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    # Fernet(raw token), so an admin can re-display the buyer URL (audited). Empty for links
    # created before migration 0006 and cleared once the token is useless (revoked / expired / purged).
    token_enc: Mapped[str] = mapped_column(Text, default="", server_default="")
    claim_hash: Mapped[str] = mapped_column(String(64), default="")
    note: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(15), default="active")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    max_views: Mapped[int] = mapped_column(Integer, default=3)
    views: Mapped[int] = mapped_column(Integer, default=0)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result_enc: Mapped[str] = mapped_column(Text, default="")  # Fernet(JSON list of action messages)
    tg_job_id: Mapped[str | None] = mapped_column(String(36), default=None)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    product: Mapped[Product] = relationship()
    stock_item: Mapped[StockItem | None] = relationship()


class ProductAction(TimestampMixin, Model):
    __tablename__ = "product_actions"
    __table_args__ = (CheckConstraint("kind IN ('webhook', 'telegram_message')", name="ck_actions_kind"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(20))
    integration_id: Mapped[int] = mapped_column(ForeignKey("integrations.id", ondelete="RESTRICT"))
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    position: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    show_result: Mapped[bool] = mapped_column(Boolean, default=False)
    product: Mapped[Product] = relationship()
    integration: Mapped[Integration] = relationship()

    # Form fields stored inside `config` (read-only views for the generic edit form).
    @property
    def path(self) -> str:
        return str((self.config or {}).get("path", ""))

    @property
    def chat_id(self) -> str:
        return str((self.config or {}).get("chat_id", ""))

    @property
    def text(self) -> str:
        return str((self.config or {}).get("text", ""))


__all__ = [
    "Alert", "AppSetting", "AuditEvent", "Budget", "DeliveryLink", "Integration", "Job", "Monitor",
    "MonitorCheck", "NotificationChannel", "Product", "ProductAction", "Project", "Resource", "Role",
    "Runbook", "Schedule", "SecretRef", "StockItem", "UsageRecord", "User", "user_roles",
]
