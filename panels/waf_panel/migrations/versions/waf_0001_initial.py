"""waf schema: auth tables, config versions, publish requests, snapshots, events, payloads, ip reputation

Revision ID: waf_0001
Revises:
Create Date: 2026-12-07
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

from panels.common import migration_ops as mo

revision = "waf_0001"
down_revision = None
branch_labels = None
depends_on = None

S = "waf"


def upgrade() -> None:
    mo.create_auth_tables(op, S)

    op.create_table(
        "config_versions",
        sa.Column("id", sa.Integer, sa.Identity(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by_id", sa.Integer, nullable=True),
        sa.Column("created_by_label", sa.String(254), nullable=False),
        sa.Column("parent_id", sa.Integer, sa.ForeignKey(f"{S}.config_versions.id"), nullable=True),
        sa.Column("comment", sa.String(200), nullable=False, server_default=""),
        sa.Column("apps", pg.JSONB, nullable=False),
        sa.Column("rules", pg.JSONB, nullable=True),
        sa.Column("settings", pg.JSONB, nullable=False),
        sa.Column("weakening", sa.Boolean, nullable=False),
        sa.Column("changes", pg.JSONB, nullable=False),
        schema=S,
    )
    mo.append_only(op, S, "config_versions")

    op.create_table(
        "publish_requests",
        sa.Column("id", sa.Integer, sa.Identity(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("requested_by_id", sa.Integer, nullable=True),
        sa.Column("requested_by_label", sa.String(254), nullable=False),
        sa.Column("config_version_id", sa.Integer, sa.ForeignKey(f"{S}.config_versions.id"), nullable=False),
        sa.Column("base_version_id", sa.Integer, nullable=True),
        sa.Column("weakening", sa.Boolean, nullable=False),
        sa.Column("stepup", sa.Boolean, nullable=False),
        sa.Column("changes", pg.JSONB, nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("serial", sa.BigInteger, nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.CheckConstraint("status IN ('pending','published','failed','superseded')", name="publish_status_check"),
        schema=S,
    )
    op.create_index("ix_waf_publish_pending", "publish_requests", ["status", "id"], schema=S)

    op.create_table(
        "published_snapshots",
        sa.Column("serial", sa.BigInteger, primary_key=True, autoincrement=False),
        sa.Column("config_version_id", sa.Integer, sa.ForeignKey(f"{S}.config_versions.id"), nullable=False),
        sa.Column("publish_request_id", sa.Integer, nullable=True),
        sa.Column("reason", sa.String(16), nullable=False),
        sa.Column("key_id", sa.String(32), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        schema=S,
    )
    mo.append_only(op, S, "published_snapshots")

    op.create_table(
        "events",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("stream_id", sa.String(32), nullable=False, unique=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("schema", sa.SmallInteger, nullable=False),
        sa.Column("request_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("client_ip", pg.INET, nullable=True),
        sa.Column("app", sa.String(32), nullable=True),
        sa.Column("host", sa.String(253), nullable=False, server_default=""),
        sa.Column("method", sa.String(16), nullable=False, server_default=""),
        sa.Column("path", sa.String(600), nullable=False, server_default=""),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("recommended", sa.String(16), nullable=False, server_default=""),
        sa.Column("would", sa.String(16), nullable=True),
        sa.Column("score", sa.Float, nullable=False, server_default="0"),
        sa.Column("score_total", sa.Float, nullable=False, server_default="0"),
        sa.Column("ruleset_version", sa.String(64), nullable=False, server_default=""),
        sa.Column("ratelimited", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("status", sa.SmallInteger, nullable=True),
        sa.Column("rule_ids", pg.ARRAY(sa.String(16)), nullable=False, server_default="{}"),
        sa.Column("matches", pg.JSONB, nullable=False, server_default="[]"),
        sa.Column("skipped", pg.JSONB, nullable=False, server_default="[]"),
        sa.Column("deception_profile", sa.String(32), nullable=True),
        sa.Column("rep_score", sa.Float, nullable=True),
        sa.Column("rep_state", sa.String(16), nullable=True),
        sa.Column("payload_ids", pg.ARRAY(sa.String(16)), nullable=False, server_default="{}"),
        sa.Column("country", sa.String(2), nullable=True),
        sa.Column("cf_ray", sa.String(64), nullable=True),
        sa.Column("signals", pg.ARRAY(sa.String(32)), nullable=False, server_default="{}"),
        schema=S,
    )
    op.create_index("ix_waf_events_ts", "events", ["ts"], schema=S)
    op.create_index("ix_waf_events_app_ts", "events", ["app", "ts"], schema=S)
    op.create_index("ix_waf_events_client_ip", "events", ["client_ip"], schema=S)
    op.create_index("ix_waf_events_rule_ids", "events", ["rule_ids"], schema=S, postgresql_using="gin")

    op.create_table(
        "payloads",
        sa.Column("id", sa.String(16), primary_key=True),
        sa.Column("rule", sa.String(16), nullable=False),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("target", sa.String(128), nullable=False),
        sa.Column("app", sa.String(32), nullable=True),
        sa.Column("stage", sa.String(16), nullable=False),
        sa.Column("first_seen", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen", sa.DateTime(timezone=True), nullable=False),
        sa.Column("count", sa.BigInteger, nullable=False),
        sa.Column("excerpt_b64", sa.Text, nullable=True),
        sa.Column("display", sa.Text, nullable=True),
        sa.Column("ips", pg.ARRAY(pg.INET), nullable=False, server_default="{}"),
        sa.Column("minimized", sa.Boolean, nullable=False, server_default=sa.false()),
        schema=S,
    )
    op.create_index("ix_waf_payloads_last_seen", "payloads", ["last_seen"], schema=S)

    op.create_table(
        "ip_reputation",
        sa.Column("ip", pg.INET, primary_key=True),
        sa.Column("first_seen", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen", sa.DateTime(timezone=True), nullable=False),
        sa.Column("score", sa.Float, nullable=False, server_default="0"),
        sa.Column("state", sa.String(16), nullable=False, server_default="clean"),
        sa.Column("signals", pg.ARRAY(sa.String(32)), nullable=False, server_default="{}"),
        sa.Column("country", sa.String(2), nullable=True),
        sa.Column("app_last", sa.String(32), nullable=True),
        sa.Column("decoys_served", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("events", sa.BigInteger, nullable=False, server_default="0"),
        schema=S,
    )
    op.create_index("ix_waf_iprep_last_seen", "ip_reputation", ["last_seen"], schema=S)
    op.create_index("ix_waf_iprep_score", "ip_reputation", ["score"], schema=S)


def downgrade() -> None:
    for table in ("ip_reputation", "payloads", "events", "published_snapshots", "publish_requests", "config_versions"):
        op.drop_table(table, schema=S)
    mo.drop_auth_tables(op, S)
