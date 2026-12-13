from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from flask_login import UserMixin
from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    false,
    func,
    text,
    true,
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
        CheckConstraint("kind IN ('secret_bundle', 'action_only', 'telegram_account', 'file')", name="ck_products_kind"),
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
    #: What the buyer pays, in USD. NULL means "not priced here"; the panel converts to XMR with
    #: the rate stored by the `price.refresh` job (migration 0010).
    price_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    #: Client Hub (stage 7, migration 0011): listed in the shop only when true (and active).
    shop_visible: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    #: The product's offer page on XMRBazaar (https only). Empty: the shop shows "ask about availability".
    offer_url: Mapped[str] = mapped_column(String(500), default="", server_default="")
    #: What the shop card says about the product; separate from the post-purchase buyer instructions.
    shop_description: Mapped[str] = mapped_column(Text, default="", server_default="")
    #: Merchant bot (XMR payments, migration 0014): listed in the bot catalogue only when true (and active,
    #: priced and of a kind the bot can sell).
    bot_visible: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class StockItem(TimestampMixin, Model):
    __tablename__ = "stock_items"
    __table_args__ = (
        Index("ix_stock_product_status", "product_id", "status"),
        CheckConstraint("status IN ('available', 'reserved', 'delivered', 'disabled', 'failed')",
                        name="ck_stock_status"),
        # Migration 0014 (added NOT VALID, then VALIDATE): an item is reserved for a link or an order, not both.
        CheckConstraint("NOT (reserved_link_id IS NOT NULL AND reserved_order_id IS NOT NULL)",
                        name="ck_stock_single_reservation"),
        CheckConstraint("reserved_order_id IS NULL OR status = 'reserved'", name="ck_stock_order_reserved_status"),
        # quantity = 1, so one order reserves at most one item.
        Index("uq_stock_items_reserved_order", "reserved_order_id", unique=True,
              postgresql_where=text("reserved_order_id IS NOT NULL")),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="RESTRICT"))
    label: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(15), default="available")
    payload_enc: Mapped[str] = mapped_column(Text, default="")  # Fernet(JSON); empty once purged
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    reserved_link_id: Mapped[int | None] = mapped_column(BigInteger)
    #: The only record of an order's reservation. `use_alter` breaks the cycle
    #: orders -> delivery_links -> stock_items -> orders for `db.metadata.sorted_tables` (tests/conftest.py).
    reserved_order_id: Mapped[int | None] = mapped_column(
        ForeignKey("orders.id", ondelete="RESTRICT", use_alter=True, name="fk_stock_items_reserved_order_id"))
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
    file_enc: Mapped[str] = mapped_column(Text, default="", server_default="")  # Fernet(JSON PGP file ciphertext)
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


class SitePage(TimestampMixin, Model):
    """A page of the public site built from typed blocks (ADR-019, migration 0012).

    The panel edits `draft_blocks`; publishing copies them to `published_blocks`, which is the only
    version the shop process (HUB_ROLE=shop) renders. Both lists are normalised by
    `app.services.site.validate_blocks` before they are stored.
    """
    __tablename__ = "site_pages"
    __table_args__ = (
        # At most one home page (partial unique index).
        Index("uq_site_pages_home", "is_home", unique=True, postgresql_where=text("is_home")),
        CheckConstraint("kind IN ('landing', 'shop', 'custom')", name="ck_site_pages_kind"),
        CheckConstraint("slug ~ '^[a-z0-9](?:[a-z0-9-]{0,58}[a-z0-9])?$'", name="ck_site_pages_slug"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    slug: Mapped[str] = mapped_column(String(60), unique=True)
    title: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(20), default="custom", server_default="custom")
    is_home: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    show_in_nav: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    nav_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    seo_title: Mapped[str] = mapped_column(String(70), default="", server_default="")
    seo_description: Mapped[str] = mapped_column(String(160), default="", server_default="")
    draft_blocks: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list,
                                                                server_default=text("'[]'::jsonb"))
    published_blocks: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    @property
    def is_published(self) -> bool:
        return self.published_blocks is not None and self.published_at is not None


class ApiToken(TimestampMixin, Model):
    """Machine credential for `POST /api/v1/external/links` (stage F). Only the SHA-256 of the raw
    token is stored; the raw value is shown once, on the page that created it."""
    __tablename__ = "api_tokens"
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    integration_id: Mapped[int | None] = mapped_column(ForeignKey("integrations.id", ondelete="SET NULL"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    hint: Mapped[str] = mapped_column(String(40), default="", server_default="")
    scopes: Mapped[list[str]] = mapped_column(JSONB, default=lambda: ["links.create"],
                                              server_default=text("""'["links.create"]'::jsonb"""))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    integration: Mapped[Integration | None] = relationship()


# ── XMR payments and merchant bot (migration 0014) ──────────────────────────
# Spec: docs/superpowers/specs/xmr/01-backend-data-model-and-services.md §1 (bot tables: 02-merchant-bot.md
# §3.2 and §6.3; node witness: 03-monero-node-access.md §4.10 and §5.1). XMR amounts are BigInteger piconero,
# never Numeric or float. The CHECK constraints repeat these tuples literally, because migrations do not
# import app.models. Every FK from an append-only table is RESTRICT, so the append-only triggers need no
# SET NULL exception (unlike audit_events).
ORDER_STATUSES = ("awaiting_payment", "paid", "fulfilled", "cancelled", "manual_review")
ORDER_CHANNELS = ("telegram", "web", "api", "xmrbazaar")
ORDER_FLAGS = ("delivery_expired", "delivery_revoked")
INVOICE_STATUSES = ("created", "pending", "detected", "partially_paid", "underpaid", "confirming",
                    "confirmed", "expired", "cancelled", "failed", "manual_review")
#: Open invoices (counted against the limits).
INVOICE_OPEN = ("created", "pending", "detected", "partially_paid", "confirming")
INVOICE_FLAGS = ("overpaid", "late", "witness_pending", "witness_conflict", "node_degraded")
LEDGER_ACCOUNTS = ("customer_receipts", "suspense", "revenue", "refund_liability", "write_off")
LEDGER_KINDS = ("receipt", "settle", "overpay", "extra", "refund_due", "refund_sent", "manual_settlement", "reject")
REFUND_STATUSES = ("requested", "approved", "rejected", "sent", "cancelled")
REFUND_SOURCES = ("customer_bot", "customer_web", "operator")
WITNESS_VERDICTS = ("agree", "inconclusive", "conflict")
#: block_inclusion / get_transactions: a daemon witness ("block + txid exist"); wallet_transfer / tx_proof also
#: prove the amount (V-1 spike, 2026-12-13: needed before mainnet).
WITNESS_METHODS = ("block_inclusion", "get_transactions", "wallet_transfer", "tx_proof")
#: What a witness check proves: `inclusion` (block and txid only) or `amount` (also the received amount).
WITNESS_ASSURANCES = ("inclusion", "amount")


class BotCustomer(TimestampMixin, Model):
    """A merchant-bot customer: the Telegram user id and the language only (no username, name or phone)."""
    __tablename__ = "bot_customers"
    __table_args__ = (CheckConstraint("language IN ('pl', 'en')", name="ck_bot_customers_language"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    language: Mapped[str] = mapped_column(String(2), default="en", server_default="en")
    blocked: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BotUpdate(Model):
    """Telegram update de-duplication: INSERT ... ON CONFLICT DO NOTHING before handling. Kept 7 days."""
    __tablename__ = "bot_updates"
    __table_args__ = (Index("ix_bot_updates_received", "received_at"),)
    update_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    received_at: Mapped[datetime] = _now_col()


class BotRunnerState(Model):
    """Singleton row (id = 1, inserted by the migration): the getUpdates offset and the fencing token."""
    __tablename__ = "bot_runner_state"
    __table_args__ = (CheckConstraint("id = 1", name="ck_bot_runner_state_singleton"),)
    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    fence: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    update_offset: Mapped[int | None] = mapped_column(BigInteger)
    #: hostname:pid:uuid4[:8], nothing sensitive.
    holder: Mapped[str | None] = mapped_column(String(64))
    acquired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: An error code (network, conflict, unauthorized, ...), never a message.
    last_error: Mapped[str] = mapped_column(String(40), default="", server_default="")


class Order(TimestampMixin, Model):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint("channel IN ('telegram', 'web', 'api', 'xmrbazaar')", name="ck_orders_channel"),
        CheckConstraint("status IN ('awaiting_payment', 'paid', 'fulfilled', 'cancelled', 'manual_review')",
                        name="ck_orders_status"),
        CheckConstraint("quantity = 1", name="ck_orders_quantity"),
        CheckConstraint("price_usd > 0", name="ck_orders_price"),
        CheckConstraint("public_ref ~ '^HB-[0-9A-HJKMNP-TV-Z]{8}$'", name="ck_orders_public_ref"),
        CheckConstraint("status <> 'fulfilled' OR delivery_link_id IS NOT NULL", name="ck_orders_fulfilled_link"),
        CheckConstraint("channel <> 'telegram' OR bot_customer_id IS NOT NULL", name="ck_orders_telegram_customer"),
        CheckConstraint("fulfill_attempts >= 0", name="ck_orders_fulfill_attempts"),
        CheckConstraint("flags <@ ARRAY['delivery_expired', 'delivery_revoked']::varchar[]", name="ck_orders_flags"),
        CheckConstraint("refund_address_source IS NULL OR refund_address_source IN ('customer_bot', 'customer_web')",
                        name="ck_orders_refund_address_source"),
        UniqueConstraint("channel", "external_ref", name="uq_orders_channel_external_ref"),
        Index("ix_orders_status_updated", "status", "updated_at"),
        Index("ix_orders_customer_created", "bot_customer_id", "created_at"),
        Index("ix_orders_product", "product_id"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    #: Shown to the customer (e.g. HB-7KQ2M9AB); grants access to nothing.
    public_ref: Mapped[str] = mapped_column(String(16), unique=True)
    #: SHA-256 of the `/o/<token>` token (web channel). The raw token only in the response that created it.
    access_token_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    channel: Mapped[str] = mapped_column(String(12))
    bot_customer_id: Mapped[int | None] = mapped_column(ForeignKey("bot_customers.id", ondelete="RESTRICT"))
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="RESTRICT"))
    quantity: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    #: Snapshot of the product price when the order was placed.
    price_usd: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    status: Mapped[str] = mapped_column(String(20), default="awaiting_payment")
    flags: Mapped[list[str]] = mapped_column(ARRAY(String(30)), default=list, server_default=text("'{}'"))
    delivery_link_id: Mapped[int | None] = mapped_column(
        ForeignKey("delivery_links.id", ondelete="RESTRICT"), unique=True)
    #: SET NULL because `maintenance.prune` deletes old jobs; orders is not append-only.
    fulfill_job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    fulfill_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    external_ref: Mapped[str | None] = mapped_column(String(100))
    #: Refund address given by the CUSTOMER (Fernet), waiting for an operator's refund request.
    refund_address_enc: Mapped[str] = mapped_column(Text, default="", server_default="")
    refund_address_source: Mapped[str | None] = mapped_column(String(15))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fulfilled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Bumped by every status compare-and-set (the bot edits its message only when the version changed).
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    product: Mapped[Product] = relationship()
    bot_customer: Mapped[BotCustomer | None] = relationship()


class BotOrderMessage(Model):
    """The bot's message thread for one order (ids of the messages it edits). Kept apart from `orders`,
    which stays channel-independent."""
    __tablename__ = "bot_order_messages"
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="RESTRICT"), primary_key=True,
                                          autoincrement=False)
    #: = telegram_user_id (private chat), explicit for readability.
    chat_id: Mapped[int] = mapped_column(BigInteger)
    invoice_message_id: Mapped[int | None] = mapped_column(BigInteger)
    qr_message_id: Mapped[int | None] = mapped_column(BigInteger)
    last_render_sha: Mapped[str | None] = mapped_column(CHAR(64))
    link_sends: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class PaymentInvoice(TimestampMixin, Model):
    __tablename__ = "payment_invoices"
    __table_args__ = (
        CheckConstraint("status IN ('created', 'pending', 'detected', 'partially_paid', 'underpaid', 'confirming', "
                        "'confirmed', 'expired', 'cancelled', 'failed', 'manual_review')",
                        name="ck_payment_invoices_status"),
        CheckConstraint("amount_expected_atomic > 0", name="ck_payment_invoices_expected"),
        CheckConstraint("amount_received_atomic >= 0 AND amount_confirmed_atomic >= 0 "
                        "AND amount_confirmed_atomic <= amount_received_atomic", name="ck_payment_invoices_amounts"),
        CheckConstraint("price_usd > 0 AND rate_usd > 0", name="ck_payment_invoices_price_rate"),
        CheckConstraint("confirmations_required >= 1", name="ck_payment_invoices_confirmations"),
        CheckConstraint("watch_until >= expires_at", name="ck_payment_invoices_watch"),
        CheckConstraint("status IN ('created', 'failed') OR (address IS NOT NULL AND external_id IS NOT NULL)",
                        name="ck_payment_invoices_address_set"),
        CheckConstraint("address IS NULL OR address ~ '^[1-9A-HJ-NP-Za-km-z]{95,106}$'",
                        name="ck_payment_invoices_address_format"),
        CheckConstraint("flags <@ ARRAY['overpaid', 'late', 'witness_pending', 'witness_conflict', "
                        "'node_degraded']::varchar[]", name="ck_payment_invoices_flags"),
        UniqueConstraint("provider", "external_id", name="uq_payment_invoices_provider_external"),
        # One order = one live invoice.
        Index("uq_payment_invoices_order_live", "order_id", unique=True, postgresql_where=text("status <> 'failed'")),
        Index("ix_payment_invoices_status_checked", "status", "last_checked_at"),
        Index("ix_payment_invoices_status_expires", "status", "expires_at"),
        Index("ix_payment_invoices_status_watch", "status", "watch_until"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    #: order_id, provider, integration_id, the amount, price, rate and confirmations are frozen by the
    #: trigger payment_invoices_immutable; address and external_id once set.
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="RESTRICT"))
    provider: Mapped[str] = mapped_column(String(30))
    integration_id: Mapped[int] = mapped_column(ForeignKey("integrations.id", ondelete="RESTRICT"))
    #: At MoneroPay: the subaddress.
    external_id: Mapped[str | None] = mapped_column(String(120))
    address: Mapped[str | None] = mapped_column(String(106))
    amount_expected_atomic: Mapped[int] = mapped_column(BigInteger)
    amount_received_atomic: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    amount_confirmed_atomic: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    price_usd: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    rate_usd: Mapped[Decimal] = mapped_column(Numeric(18, 8))
    rate_fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    confirmations_required: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at_height: Mapped[int | None] = mapped_column(BigInteger)
    watch_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), default="created")
    flags: Mapped[list[str]] = mapped_column(ARRAY(String(20)), default=list, server_default=text("'{}'"))
    #: Reason code for the manual review queue (mismatch, regression, double_spend, unlock_time, contract,
    #: late, underpaid, witness_conflict).
    review_reason: Mapped[str | None] = mapped_column(String(30))
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: An error code only, never the provider's message.
    last_provider_error: Mapped[str] = mapped_column(String(60), default="", server_default="")
    order: Mapped[Order] = relationship()


#: Optional per-tx fields of payment_witness_checks.txs: integers >= 0 when present (jsonb_path_exists is
#: IMMUTABLE, so it can be used in a CHECK; a missing key matches nothing in lax mode).
TXS_FIELDS_CHECK = (
    "NOT jsonb_path_exists(txs, '$[*] ? ("
    "@.witness_amount_atomic.type() != \"number\" || @.witness_amount_atomic < 0 "
    "|| @.witness_amount_atomic.floor() != @.witness_amount_atomic "
    "|| @.subaddr_index.type() != \"number\" || @.subaddr_index < 0 "
    "|| @.subaddr_index.floor() != @.subaddr_index)')"
)


class PaymentWitnessCheck(Model):
    """One check by a witness node of another operator. Append-only (settlement evidence, no retention).
    `txs` is an allow-list built in code: [{tx_hash, primary_height, witness_height, witness_confirmations,
    block_hash, verdict, reason, witness_amount_atomic?, subaddr_index?}], never a raw node response. The two
    optional fields, when present, must be integers >= 0 (ck_payment_witness_checks_txs_fields)."""
    __tablename__ = "payment_witness_checks"
    __table_args__ = (
        Index("ix_payment_witness_checks_invoice_created", "invoice_id", "created_at"),
        CheckConstraint("transport IN ('tor', 'tls', 'docker')", name="ck_payment_witness_checks_transport"),
        CheckConstraint("method IN ('block_inclusion', 'get_transactions', 'wallet_transfer', 'tx_proof')",
                        name="ck_payment_witness_checks_method"),
        CheckConstraint("assurance IN ('inclusion', 'amount')", name="ck_payment_witness_checks_assurance"),
        CheckConstraint("verdict IN ('agree', 'inconclusive', 'conflict')", name="ck_payment_witness_checks_verdict"),
        CheckConstraint("reason ~ '^[a-z_]{1,32}$'", name="ck_payment_witness_checks_reason"),
        CheckConstraint("witness_top_hash IS NULL OR witness_top_hash ~ '^[0-9a-f]{64}$'",
                        name="ck_payment_witness_checks_top_hash"),
        CheckConstraint("jsonb_typeof(txs) = 'array'", name="ck_payment_witness_checks_txs"),
        CheckConstraint(TXS_FIELDS_CHECK, name="ck_payment_witness_checks_txs_fields"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("payment_invoices.id", ondelete="RESTRICT"))
    node_id: Mapped[str] = mapped_column(String(40))
    operator: Mapped[str] = mapped_column(String(80))
    transport: Mapped[str] = mapped_column(String(10))
    method: Mapped[str] = mapped_column(String(20))
    assurance: Mapped[str] = mapped_column(Text, default="inclusion", server_default="inclusion")
    verdict: Mapped[str] = mapped_column(String(12))
    reason: Mapped[str] = mapped_column(String(32), default="", server_default="")
    witness_height: Mapped[int | None] = mapped_column(BigInteger)
    witness_top_hash: Mapped[str | None] = mapped_column(String(64))
    txs: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = _now_col()


class PaymentTransaction(Model):
    """The last ACCEPTED state of a transaction. A regression (fewer confirmations, disappearance) does not
    overwrite the row. Identity and amount are immutable; the witness columns are set once (trigger)."""
    __tablename__ = "payment_transactions"
    __table_args__ = (
        UniqueConstraint("provider", "tx_hash", "address", name="uq_payment_tx_provider_hash_address"),
        Index("ix_payment_tx_invoice", "invoice_id"),
        CheckConstraint("tx_hash ~ '^[0-9a-f]{64}$'", name="ck_payment_tx_hash"),
        CheckConstraint("amount_atomic > 0", name="ck_payment_tx_amount"),
        CheckConstraint("confirmations >= 0 AND unlock_time >= 0 AND (height IS NULL OR height >= 0)",
                        name="ck_payment_tx_counters"),
        CheckConstraint("witness_assurance IS NULL OR witness_assurance IN ('inclusion', 'amount')",
                        name="ck_payment_tx_witness_assurance"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("payment_invoices.id", ondelete="RESTRICT"))
    provider: Mapped[str] = mapped_column(String(30))
    tx_hash: Mapped[str] = mapped_column(String(64))
    address: Mapped[str] = mapped_column(String(106))
    amount_atomic: Mapped[int] = mapped_column(BigInteger)
    confirmations: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int | None] = mapped_column(BigInteger)
    block_timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unlock_time: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    locked: Mapped[bool] = mapped_column(Boolean, default=True)
    double_spend_seen: Mapped[bool] = mapped_column(Boolean, default=False)
    first_seen_at: Mapped[datetime] = _now_col()
    last_seen_at: Mapped[datetime] = _now_col()
    #: Informational for the panel, set once on an `agree` verdict; settlement reads payment_witness_checks.
    witness_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    witness_check_id: Mapped[int | None] = mapped_column(
        ForeignKey("payment_witness_checks.id", ondelete="RESTRICT"))
    witness_block_hash: Mapped[str | None] = mapped_column(String(64))
    #: Assurance of the witness check that verified this tx (set once, like the other witness columns).
    witness_assurance: Mapped[str | None] = mapped_column(Text)


class MoneroNodeObservation(Model):
    """Result of the `payments.node_probe` job. Operational data: NOT append-only, pruned after 14 days."""
    __tablename__ = "monero_node_observations"
    __table_args__ = (
        Index("ix_monero_node_observations_node_time", "node_id", "observed_at"),
        CheckConstraint("top_block_hash IS NULL OR top_block_hash ~ '^[0-9a-f]{64}$'",
                        name="ck_monero_node_observations_hash"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    node_id: Mapped[str] = mapped_column(String(40))
    observed_at: Mapped[datetime] = _now_col()
    ok: Mapped[bool] = mapped_column(Boolean)
    reason: Mapped[str] = mapped_column(String(32), default="", server_default="")
    height: Mapped[int | None] = mapped_column(BigInteger)
    top_block_hash: Mapped[str | None] = mapped_column(String(64))
    synchronized: Mapped[bool | None] = mapped_column(Boolean)
    untrusted: Mapped[bool | None] = mapped_column(Boolean)
    restricted: Mapped[bool | None] = mapped_column(Boolean)
    latency_ms: Mapped[int | None] = mapped_column(Integer)


class PaymentEvent(Model):
    """Append-only (trigger). `data` is an allow-list of fields built in code, never a raw response."""
    __tablename__ = "payment_events"
    __table_args__ = (
        Index("ix_payment_events_invoice_created", "invoice_id", "created_at"),
        Index("ix_payment_events_order_created", "order_id", "created_at"),
        CheckConstraint("kind ~ '^[a-z][a-z_.]{2,39}$'", name="ck_payment_events_kind"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("payment_invoices.id", ondelete="RESTRICT"))
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="RESTRICT"))
    kind: Mapped[str] = mapped_column(String(40))
    from_status: Mapped[str | None] = mapped_column(String(20))
    to_status: Mapped[str | None] = mapped_column(String(20))
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    actor_label: Mapped[str] = mapped_column(String(254), default="system", server_default="system")
    created_at: Mapped[datetime] = _now_col()


class LedgerJournal(Model):
    """Journal header. Append-only; `txid` is stamped by a trigger (the ORM never writes it)."""
    __tablename__ = "ledger_journals"
    __table_args__ = (
        CheckConstraint("kind IN ('receipt', 'settle', 'overpay', 'extra', 'refund_due', 'refund_sent', "
                        "'manual_settlement', 'reject')", name="ck_ledger_journals_kind"),
        CheckConstraint("tx_hash IS NULL OR tx_hash ~ '^[0-9a-f]{64}$'", name="ck_ledger_journals_tx_hash"),
        Index("ix_ledger_journals_invoice", "invoice_id"),
        Index("ix_ledger_journals_order", "order_id"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, server_default=text("gen_random_uuid()"))
    kind: Mapped[str] = mapped_column(String(20))
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("payment_invoices.id", ondelete="RESTRICT"))
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="RESTRICT"))
    tx_hash: Mapped[str | None] = mapped_column(String(64))
    idem_key: Mapped[str] = mapped_column(String(160), unique=True)
    #: Top-level transaction id (pg_current_xact_id), overwritten by the ledger_journals_stamp trigger.
    txid: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    memo: Mapped[str] = mapped_column(String(300), default="", server_default="")
    created_at: Mapped[datetime] = _now_col()


class LedgerEntry(Model):
    """Signed: + debit, - credit. Append-only; a deferred trigger checks the journal balance at COMMIT."""
    __tablename__ = "ledger_entries"
    __table_args__ = (
        CheckConstraint("account IN ('customer_receipts', 'suspense', 'revenue', 'refund_liability', 'write_off')",
                        name="ck_ledger_entries_account"),
        CheckConstraint("amount_atomic <> 0", name="ck_ledger_entries_amount"),
        Index("ix_ledger_entries_journal", "journal_id"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    journal_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ledger_journals.id", ondelete="RESTRICT"))
    account: Mapped[str] = mapped_column(String(20))
    amount_atomic: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = _now_col()


class PaymentRefund(TimestampMixin, Model):
    """A refund request (two people: requested_by and approved_by differ). The address is Fernet-encrypted."""
    __tablename__ = "payment_refunds"
    __table_args__ = (
        CheckConstraint("amount_atomic > 0", name="ck_payment_refunds_amount"),
        CheckConstraint("destination_source IN ('customer_bot', 'customer_web', 'operator')",
                        name="ck_payment_refunds_source"),
        CheckConstraint("status IN ('requested', 'approved', 'rejected', 'sent', 'cancelled')",
                        name="ck_payment_refunds_status"),
        CheckConstraint("approved_by IS NULL OR approved_by <> requested_by", name="ck_payment_refunds_two_people"),
        CheckConstraint("status NOT IN ('approved', 'sent') OR approved_by IS NOT NULL",
                        name="ck_payment_refunds_approved_by"),
        CheckConstraint("status <> 'sent' OR (tx_hash IS NOT NULL AND sent_at IS NOT NULL)",
                        name="ck_payment_refunds_sent"),
        CheckConstraint("tx_hash IS NULL OR tx_hash ~ '^[0-9a-f]{64}$'", name="ck_payment_refunds_tx_hash"),
        CheckConstraint("destination_source <> 'operator' OR length(operator_note) >= 10",
                        name="ck_payment_refunds_operator_note"),
        Index("ix_payment_refunds_status_created", "status", "created_at"),
        Index("ix_payment_refunds_order", "order_id"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="RESTRICT"))
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("payment_invoices.id", ondelete="RESTRICT"))
    amount_atomic: Mapped[int] = mapped_column(BigInteger)
    #: Fernet (app.common.crypto.encrypt); never logged, returned or audited in clear.
    destination_address_enc: Mapped[str] = mapped_column(Text)
    destination_source: Mapped[str] = mapped_column(String(15))
    operator_note: Mapped[str] = mapped_column(String(300), default="", server_default="")
    reason: Mapped[str] = mapped_column(String(300), default="", server_default="")
    status: Mapped[str] = mapped_column(String(12), default="requested")
    requested_by: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    tx_hash: Mapped[str | None] = mapped_column(String(64))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


__all__ = [
    "INVOICE_FLAGS", "INVOICE_OPEN", "INVOICE_STATUSES", "LEDGER_ACCOUNTS", "LEDGER_KINDS", "ORDER_CHANNELS",
    "ORDER_FLAGS", "ORDER_STATUSES", "REFUND_SOURCES", "REFUND_STATUSES", "TXS_FIELDS_CHECK", "WITNESS_ASSURANCES",
    "WITNESS_METHODS", "WITNESS_VERDICTS",
    "Alert", "ApiToken", "AppSetting", "AuditEvent", "BotCustomer", "BotOrderMessage", "BotRunnerState", "BotUpdate",
    "DeliveryLink", "Integration", "Job", "LedgerEntry", "LedgerJournal", "MoneroNodeObservation",
    "NotificationChannel", "Order", "PaymentEvent", "PaymentInvoice", "PaymentRefund", "PaymentTransaction",
    "PaymentWitnessCheck", "Product", "ProductAction", "Project", "Role", "Schedule", "SecretRef", "SitePage",
    "StockItem", "User", "user_roles",
]
