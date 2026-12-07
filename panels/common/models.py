"""Auth, audit, step-up and throttle tables, created once per panel schema.

Each panel owns its schema (`waf`, `infra`) and gets its own copy of these four tables:

    from panels.common.models import make_auth_models
    AUTH = make_auth_models("infra")      # AUTH.User, AUTH.AuditEvent, AUTH.StepUpGrant, AUTH.Throttle

The matching DDL for the panel's first Alembic revision is
`panels.common.migration_ops.create_auth_tables(op, "<schema>")`; keep both in step (a test compares
them for the `waf` schema).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import sqlalchemy as sa
from flask_login import UserMixin
from sqlalchemy.dialects import postgresql as pg

from panels.common.extensions import db

ROLES = ("owner", "operator", "viewer")
ROLE_RANK = {"viewer": 1, "operator": 2, "owner": 3}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class PanelUserBase(UserMixin):
    """Behaviour shared by every panel's user class (columns come from make_auth_models)."""

    id: Any
    role: Any
    is_enabled: Any
    totp_secret_enc: Any
    session_version: Any

    @property
    def is_active(self) -> bool:  # Flask-Login
        return bool(self.is_enabled)

    @property
    def mfa_enrolled(self) -> bool:
        return bool(self.totp_secret_enc)

    def has_role(self, minimum: str) -> bool:
        return ROLE_RANK.get(str(self.role), 0) >= ROLE_RANK[minimum]


@dataclass(frozen=True)
class AuthModels:
    schema: str
    User: Any
    AuditEvent: Any
    StepUpGrant: Any
    Throttle: Any


_REGISTRY: dict[str, AuthModels] = {}


def make_auth_models(schema: str) -> AuthModels:
    """Declare (once per process) the auth tables of `schema` on the shared metadata."""
    if schema in _REGISTRY:
        return _REGISTRY[schema]
    prefix = "".join(part.capitalize() for part in schema.split("_"))
    targs = {"schema": schema}

    user = type(
        f"{prefix}User",
        (PanelUserBase, db.Model),
        {
            "__tablename__": "users",
            "__table_args__": (
                sa.CheckConstraint("role IN ('owner','operator','viewer')", name="users_role_check"),
                targs,
            ),
            "id": sa.Column(sa.Integer, sa.Identity(), primary_key=True),
            "email": sa.Column(sa.String(254), nullable=False, unique=True),
            "password_hash": sa.Column(sa.String(255), nullable=False),
            "role": sa.Column(sa.String(16), nullable=False, server_default="viewer"),
            "is_enabled": sa.Column(sa.Boolean, nullable=False, server_default=sa.true()),
            "totp_secret_enc": sa.Column(sa.Text, nullable=True),
            "totp_last_step": sa.Column(sa.BigInteger, nullable=True),
            "session_version": sa.Column(sa.Integer, nullable=False, server_default="1"),
            "client_cert_cn": sa.Column(sa.String(128), nullable=True),
            "must_change_password": sa.Column(sa.Boolean, nullable=False, server_default=sa.false()),
            "created_at": sa.Column(sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            "last_login_at": sa.Column(sa.DateTime(timezone=True), nullable=True),
        },
    )

    audit = type(
        f"{prefix}AuditEvent",
        (db.Model,),
        {
            "__tablename__": "audit_events",
            "__table_args__": (sa.Index(f"ix_{schema}_audit_at", "at"), targs),
            "id": sa.Column(sa.BigInteger, sa.Identity(), primary_key=True),
            "at": sa.Column(sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            "actor_id": sa.Column(sa.Integer, nullable=True),
            "actor_label": sa.Column(sa.String(254), nullable=False),
            "action": sa.Column(sa.String(64), nullable=False),
            "target": sa.Column(sa.String(200), nullable=False, server_default=""),
            "before": sa.Column(pg.JSONB, nullable=True),
            "after": sa.Column(pg.JSONB, nullable=True),
            "client_cert_cn": sa.Column(sa.String(128), nullable=True),
            "request_id": sa.Column(sa.String(64), nullable=False, server_default=""),
            "ip": sa.Column(sa.String(64), nullable=False, server_default=""),
        },
    )

    stepup = type(
        f"{prefix}StepUpGrant",
        (db.Model,),
        {
            "__tablename__": "stepup_grants",
            "__table_args__": (targs,),
            "id": sa.Column(sa.BigInteger, sa.Identity(), primary_key=True),
            "user_id": sa.Column(sa.Integer, sa.ForeignKey(f"{schema}.users.id", ondelete="CASCADE"), nullable=False),
            "totp_step": sa.Column(sa.BigInteger, nullable=False),
            "created_at": sa.Column(sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            "expires_at": sa.Column(sa.DateTime(timezone=True), nullable=False),
            "consumed_at": sa.Column(sa.DateTime(timezone=True), nullable=True),
            "consumed_for": sa.Column(sa.String(64), nullable=True),
        },
    )

    throttle = type(
        f"{prefix}Throttle",
        (db.Model,),
        {
            "__tablename__": "auth_throttle",
            "__table_args__": (targs,),
            "key": sa.Column(sa.String(80), primary_key=True),
            "count": sa.Column(sa.Integer, nullable=False),
            "reset_at": sa.Column(sa.DateTime(timezone=True), nullable=False),
        },
    )

    models = AuthModels(schema=schema, User=user, AuditEvent=audit, StepUpGrant=stepup, Throttle=throttle)
    _REGISTRY[schema] = models
    return models
