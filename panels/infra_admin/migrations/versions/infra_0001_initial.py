"""infra schema: auth tables (users, audit_events, stepup_grants, auth_throttle) and onboarding requests

Revision ID: infra_0001
Revises:
Create Date: 2026-12-08
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

from panels.common import migration_ops as mo

revision = "infra_0001"
down_revision = None
branch_labels = None
depends_on = None

S = "infra"


def upgrade() -> None:
    mo.create_auth_tables(op, S)

    op.create_table(
        "onboarding_requests",
        sa.Column("id", sa.Integer, sa.Identity(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by_id", sa.Integer, nullable=True),
        sa.Column("created_by_label", sa.String(254), nullable=False),
        sa.Column("app_id", sa.String(8), nullable=False),
        sa.Column("image", sa.String(255), nullable=False),
        sa.Column("port", sa.Integer, nullable=False),
        sa.Column("health_path", sa.String(128), nullable=False),
        sa.Column("hosts", pg.JSONB, nullable=False),
        sa.Column("public_paths", pg.JSONB, nullable=False),
        sa.Column("needs_egress", sa.Boolean, nullable=False),
        sa.Column("needs_database", sa.Boolean, nullable=False),
        sa.Column("cpu_milli", sa.Integer, nullable=False),
        sa.Column("memory_mb", sa.Integer, nullable=False),
        sa.Column("pids", sa.Integer, nullable=False),
        sa.Column("subnet_slot", sa.Integer, nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_by_label", sa.String(254), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("applied_by_label", sa.String(254), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_by_label", sa.String(254), nullable=True),
        sa.Column("bundle", pg.JSONB, nullable=True),
        sa.Column("bundle_sha256", sa.String(64), nullable=True),
        sa.CheckConstraint("status IN ('draft','approved','applied','cancelled')", name="onboarding_status_check"),
        sa.CheckConstraint("port BETWEEN 1024 AND 65535", name="onboarding_port_check"),
        sa.CheckConstraint("cpu_milli BETWEEN 100 AND 4000", name="onboarding_cpu_check"),
        sa.CheckConstraint("memory_mb BETWEEN 64 AND 4096", name="onboarding_memory_check"),
        sa.CheckConstraint("pids BETWEEN 32 AND 1024", name="onboarding_pids_check"),
        sa.CheckConstraint("subnet_slot BETWEEN 1 AND 59", name="onboarding_slot_check"),
        schema=S,
    )
    # One live request per app id and per subnet block; a cancelled request frees both.
    op.create_index("ux_infra_onboarding_app_live", "onboarding_requests", ["app_id"], unique=True, schema=S,
                    postgresql_where=sa.text("status <> 'cancelled'"))
    op.create_index("ux_infra_onboarding_slot_live", "onboarding_requests", ["subnet_slot"], unique=True, schema=S,
                    postgresql_where=sa.text("status <> 'cancelled'"))


def downgrade() -> None:
    op.drop_table("onboarding_requests", schema=S)
    mo.drop_auth_tables(op, S)
