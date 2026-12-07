"""Schema `waf` (WAF panel, publisher, event-sink). DDL: migrations/versions/0001_initial.py."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from panels.common.extensions import db
from panels.common.models import make_auth_models

SCHEMA = "waf"
AUTH = make_auth_models(SCHEMA)
User = AUTH.User
AuditEvent = AUTH.AuditEvent
_T = {"schema": SCHEMA}


class ConfigVersion(db.Model):  # type: ignore[name-defined]
    """Immutable full config document; every edit inserts a new row (append-only trigger)."""

    __tablename__ = "config_versions"
    __table_args__ = (_T,)
    id = sa.Column(sa.Integer, sa.Identity(), primary_key=True)
    created_at = sa.Column(sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())
    created_by_id = sa.Column(sa.Integer, nullable=True)
    created_by_label = sa.Column(sa.String(254), nullable=False)
    parent_id = sa.Column(sa.Integer, sa.ForeignKey(f"{SCHEMA}.config_versions.id"), nullable=True)
    comment = sa.Column(sa.String(200), nullable=False, server_default="")
    apps = sa.Column(pg.JSONB, nullable=False)
    rules = sa.Column(pg.JSONB, nullable=True)
    settings = sa.Column(pg.JSONB, nullable=False)
    weakening = sa.Column(sa.Boolean, nullable=False)
    changes = sa.Column(pg.JSONB, nullable=False)

    def doc(self) -> dict:
        return {"apps": self.apps, "rules": self.rules, "settings": self.settings}


class PublishRequest(db.Model):  # type: ignore[name-defined]
    __tablename__ = "publish_requests"
    __table_args__ = (
        sa.CheckConstraint("status IN ('pending','published','failed','superseded')", name="publish_status_check"),
        _T,
    )
    id = sa.Column(sa.Integer, sa.Identity(), primary_key=True)
    created_at = sa.Column(sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())
    requested_by_id = sa.Column(sa.Integer, nullable=True)
    requested_by_label = sa.Column(sa.String(254), nullable=False)
    config_version_id = sa.Column(sa.Integer, sa.ForeignKey(f"{SCHEMA}.config_versions.id"), nullable=False)
    base_version_id = sa.Column(sa.Integer, nullable=True)
    weakening = sa.Column(sa.Boolean, nullable=False)
    stepup = sa.Column(sa.Boolean, nullable=False)
    changes = sa.Column(pg.JSONB, nullable=False)
    status = sa.Column(sa.String(16), nullable=False, server_default="pending")
    processed_at = sa.Column(sa.DateTime(timezone=True), nullable=True)
    serial = sa.Column(sa.BigInteger, nullable=True)
    error_code = sa.Column(sa.String(64), nullable=True)


class PublishedSnapshot(db.Model):  # type: ignore[name-defined]
    """One row per signed snapshot written to Redis (serial strictly increasing; append-only)."""

    __tablename__ = "published_snapshots"
    __table_args__ = (_T,)
    serial = sa.Column(sa.BigInteger, primary_key=True, autoincrement=False)
    config_version_id = sa.Column(sa.Integer, sa.ForeignKey(f"{SCHEMA}.config_versions.id"), nullable=False)
    publish_request_id = sa.Column(sa.Integer, nullable=True)
    reason = sa.Column(sa.String(16), nullable=False)
    key_id = sa.Column(sa.String(32), nullable=False)
    issued_at = sa.Column(sa.DateTime(timezone=True), nullable=False)
    expires_at = sa.Column(sa.DateTime(timezone=True), nullable=False)
    sha256 = sa.Column(sa.String(64), nullable=False)
    created_at = sa.Column(sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


class Event(db.Model):  # type: ignore[name-defined]
    __tablename__ = "events"
    __table_args__ = (
        sa.Index("ix_waf_events_ts", "ts"),
        sa.Index("ix_waf_events_app_ts", "app", "ts"),
        sa.Index("ix_waf_events_client_ip", "client_ip"),
        sa.Index("ix_waf_events_rule_ids", "rule_ids", postgresql_using="gin"),
        _T,
    )
    id = sa.Column(sa.BigInteger, sa.Identity(), primary_key=True)
    stream_id = sa.Column(sa.String(32), nullable=False, unique=True)
    ts = sa.Column(sa.DateTime(timezone=True), nullable=False)
    received_at = sa.Column(sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())
    schema = sa.Column(sa.SmallInteger, nullable=False)
    request_id = sa.Column(sa.String(64), nullable=False, server_default="")
    client_ip = sa.Column(pg.INET, nullable=True)
    app = sa.Column(sa.String(32), nullable=True)
    host = sa.Column(sa.String(253), nullable=False, server_default="")
    method = sa.Column(sa.String(16), nullable=False, server_default="")
    path = sa.Column(sa.String(600), nullable=False, server_default="")
    mode = sa.Column(sa.String(16), nullable=False)
    action = sa.Column(sa.String(16), nullable=False)
    recommended = sa.Column(sa.String(16), nullable=False, server_default="")
    would = sa.Column(sa.String(16), nullable=True)
    score = sa.Column(sa.Float, nullable=False, server_default="0")
    score_total = sa.Column(sa.Float, nullable=False, server_default="0")
    ruleset_version = sa.Column(sa.String(64), nullable=False, server_default="")
    ratelimited = sa.Column(sa.Boolean, nullable=False, server_default=sa.false())
    status = sa.Column(sa.SmallInteger, nullable=True)
    rule_ids: Any = sa.Column(pg.ARRAY(sa.String(16)), nullable=False, server_default="{}")
    matches = sa.Column(pg.JSONB, nullable=False, server_default="[]")
    skipped = sa.Column(pg.JSONB, nullable=False, server_default="[]")
    deception_profile = sa.Column(sa.String(32), nullable=True)
    rep_score = sa.Column(sa.Float, nullable=True)
    rep_state = sa.Column(sa.String(16), nullable=True)
    payload_ids: Any = sa.Column(pg.ARRAY(sa.String(16)), nullable=False, server_default="{}")
    country = sa.Column(sa.String(2), nullable=True)
    cf_ray = sa.Column(sa.String(64), nullable=True)
    signals: Any = sa.Column(pg.ARRAY(sa.String(32)), nullable=False, server_default="{}")


class Payload(db.Model):  # type: ignore[name-defined]
    __tablename__ = "payloads"
    __table_args__ = (sa.Index("ix_waf_payloads_last_seen", "last_seen"), _T)
    id = sa.Column(sa.String(16), primary_key=True)
    rule = sa.Column(sa.String(16), nullable=False)
    category = sa.Column(sa.String(32), nullable=False)
    target = sa.Column(sa.String(128), nullable=False)
    app = sa.Column(sa.String(32), nullable=True)
    stage = sa.Column(sa.String(16), nullable=False)
    first_seen = sa.Column(sa.DateTime(timezone=True), nullable=False)
    last_seen = sa.Column(sa.DateTime(timezone=True), nullable=False)
    count = sa.Column(sa.BigInteger, nullable=False)
    excerpt_b64 = sa.Column(sa.Text, nullable=True)
    display = sa.Column(sa.Text, nullable=True)
    ips: Any = sa.Column(pg.ARRAY(pg.INET), nullable=False, server_default="{}")
    minimized = sa.Column(sa.Boolean, nullable=False, server_default=sa.false())


class IpReputation(db.Model):  # type: ignore[name-defined]
    __tablename__ = "ip_reputation"
    __table_args__ = (sa.Index("ix_waf_iprep_last_seen", "last_seen"), sa.Index("ix_waf_iprep_score", "score"), _T)
    ip = sa.Column(pg.INET, primary_key=True)
    first_seen = sa.Column(sa.DateTime(timezone=True), nullable=False)
    last_seen = sa.Column(sa.DateTime(timezone=True), nullable=False)
    score = sa.Column(sa.Float, nullable=False, server_default="0")
    state = sa.Column(sa.String(16), nullable=False, server_default="clean")
    signals: Any = sa.Column(pg.ARRAY(sa.String(32)), nullable=False, server_default="{}")
    country = sa.Column(sa.String(2), nullable=True)
    app_last = sa.Column(sa.String(32), nullable=True)
    decoys_served = sa.Column(sa.BigInteger, nullable=False, server_default="0")
    events = sa.Column(sa.BigInteger, nullable=False, server_default="0")
