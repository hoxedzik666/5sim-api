"""Tables of schema `infra`: the shared auth tables plus onboarding requests.

An onboarding request (INFRA_V2 2.2 "each new app adds ...", D1) records what the owner wants to add
to the stack. The panel only stores it and renders a reviewed bundle (Compose override, apps.json
entry, upstream block, checklist); it never creates a container itself (no Docker create rights).

Status flow (compare-and-set updates in `onboarding.transition`):

    draft --approve (owner + step-up)--> approved --mark applied (owner)--> applied
    draft | approved --cancel (owner)--> cancelled

The bundle is rendered and frozen (`bundle`, `bundle_sha256`) at approval, so what is downloaded is
exactly what was reviewed, whatever later code changes do to the generator.
"""

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.orm import Mapped, mapped_column

from panels.common.extensions import db
from panels.common.models import make_auth_models

AUTH = make_auth_models("infra")
User = AUTH.User
AuditEvent = AUTH.AuditEvent

S = "infra"
STATUSES = ("draft", "approved", "applied", "cancelled")


class OnboardingRequest(db.Model):  # type: ignore[name-defined,misc]
    __tablename__ = "onboarding_requests"
    __table_args__ = (
        sa.CheckConstraint("status IN ('draft','approved','applied','cancelled')", name="onboarding_status_check"),
        sa.CheckConstraint("port BETWEEN 1024 AND 65535", name="onboarding_port_check"),
        sa.CheckConstraint("cpu_milli BETWEEN 100 AND 4000", name="onboarding_cpu_check"),
        sa.CheckConstraint("memory_mb BETWEEN 64 AND 4096", name="onboarding_memory_check"),
        sa.CheckConstraint("pids BETWEEN 32 AND 1024", name="onboarding_pids_check"),
        sa.CheckConstraint("subnet_slot BETWEEN 1 AND 59", name="onboarding_slot_check"),
        sa.Index("ux_infra_onboarding_app_live", "app_id", unique=True,
                 postgresql_where=sa.text("status <> 'cancelled'")),
        sa.Index("ux_infra_onboarding_slot_live", "subnet_slot", unique=True,
                 postgresql_where=sa.text("status <> 'cancelled'")),
        {"schema": S},
    )

    id: Mapped[int] = mapped_column(sa.Integer, sa.Identity(), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())
    created_by_id: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    created_by_label: Mapped[str] = mapped_column(sa.String(254), nullable=False)
    app_id: Mapped[str] = mapped_column(sa.String(8), nullable=False)
    image: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    port: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    health_path: Mapped[str] = mapped_column(sa.String(128), nullable=False)
    hosts: Mapped[list[str]] = mapped_column(pg.JSONB, nullable=False)
    public_paths: Mapped[list[str]] = mapped_column(pg.JSONB, nullable=False)
    needs_egress: Mapped[bool] = mapped_column(sa.Boolean, nullable=False)
    needs_database: Mapped[bool] = mapped_column(sa.Boolean, nullable=False)
    cpu_milli: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    memory_mb: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    pids: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    subnet_slot: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    status: Mapped[str] = mapped_column(sa.String(16), nullable=False, server_default="draft")
    approved_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    approved_by_label: Mapped[str | None] = mapped_column(sa.String(254), nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    applied_by_label: Mapped[str | None] = mapped_column(sa.String(254), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    cancelled_by_label: Mapped[str | None] = mapped_column(sa.String(254), nullable=True)
    bundle: Mapped[dict[str, str] | None] = mapped_column(pg.JSONB, nullable=True)
    bundle_sha256: Mapped[str | None] = mapped_column(sa.String(64), nullable=True)
