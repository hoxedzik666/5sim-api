"""Move legacy panel data into the hub and drop the legacy tables.

- tgacc -> resources: metadata only (masked phone, country, dates). Session strings, 2FA data,
  API credentials and session-file paths are NOT copied; the table is dropped.
- First admin: created from PANEL_PASSWORD / ADMIN_EMAIL when no user exists yet
  (must change the password at first sign-in).
- panel_auth: the enrolled TOTP secret moves to that admin (re-encrypted), so the existing
  Google Authenticator entry keeps working. The table is dropped.

Fresh installs (no legacy tables, no PANEL_PASSWORD) are unaffected; create the first admin with
`flask users create-admin --email ...`.

Revision ID: 0002
Revises: 0001
"""
import json

import sqlalchemy as sa
from alembic import op
from flask import current_app
from werkzeug.security import generate_password_hash

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def _has_table(bind, name: str) -> bool:
    return sa.inspect(bind).has_table(name)


def _migrate_accounts(bind) -> None:
    rows = bind.execute(sa.text("SELECT id, phone, country, status, created_at FROM tgacc")).mappings().all()
    for row in rows:
        phone = "".join(ch for ch in str(row["phone"] or "") if ch.isdigit())
        masked = f"••{phone[-4:]}" if len(phone) >= 4 else "••••"
        attributes = {"migrated_from": "tgacc", "legacy_status": row["status"] or "", "country": row["country"] or ""}
        bind.execute(
            sa.text(
                "INSERT INTO resources (kind, name, environment, status, url, tags, notes, attributes, created_at, updated_at) "
                "VALUES ('telegram_account', :name, 'production', 'archived', '', ARRAY['legacy']::varchar(40)[], "
                ":notes, CAST(:attributes AS jsonb), COALESCE(:created_at, now()), now())"
            ),
            {"name": f"Telegram account {masked}", "notes": "Imported from the legacy panel (metadata only).",
             "attributes": json.dumps(attributes), "created_at": row["created_at"]},
        )
    op.drop_table("tgacc")


def _bootstrap_admin(bind) -> int | None:
    if bind.execute(sa.text("SELECT count(*) FROM users")).scalar():
        return None
    password = current_app.config.get("BOOTSTRAP_PASSWORD", "")
    if not password:
        return None
    email = (current_app.config.get("BOOTSTRAP_EMAIL") or "admin@localhost").strip().lower()
    user_id = bind.execute(
        sa.text(
            "INSERT INTO users (email, display_name, password_hash, is_active, must_change_password, session_version, "
            "created_at, updated_at) VALUES (:email, 'Admin', :hash, true, true, 1, now(), now()) RETURNING id"
        ),
        {"email": email, "hash": generate_password_hash(password)},
    ).scalar()
    bind.execute(sa.text("INSERT INTO user_roles (user_id, role_id) SELECT :uid, id FROM roles WHERE name = 'admin'"),
                 {"uid": user_id})
    bind.execute(
        sa.text("INSERT INTO audit_events (actor_label, action, target_type, target_id, ip, request_id, details, created_at) "
                "VALUES ('migration', 'user.created', 'user', :uid, '', '', CAST(:details AS jsonb), now())"),
        {"uid": str(user_id), "details": json.dumps({"role": "admin", "via": "migration 0002"})},
    )
    return user_id


def _migrate_totp(bind, admin_id: int | None) -> None:
    from app.common import crypto

    row = bind.execute(sa.text("SELECT totp_secret_enc FROM panel_auth WHERE id = 1")).first()
    if row and admin_id is not None:
        try:
            secret = crypto.legacy_panel_fernet(current_app.config["SECRET_KEY"]).decrypt(row[0].encode()).decode()
        except crypto.InvalidToken:
            secret = None  # FLASK_SECRET_KEY changed; the admin enrols a new authenticator at first sign-in
        if secret:
            bind.execute(sa.text("UPDATE users SET mfa_secret_enc = :enc WHERE id = :uid"),
                         {"enc": crypto.encrypt(secret), "uid": admin_id})
    op.drop_table("panel_auth")


def upgrade():
    bind = op.get_bind()
    if _has_table(bind, "tgacc"):
        _migrate_accounts(bind)
    admin_id = _bootstrap_admin(bind)
    if _has_table(bind, "panel_auth"):
        _migrate_totp(bind, admin_id)


def downgrade():
    # Legacy tables held secrets that were intentionally not migrated; they cannot be restored.
    # Restore them from a pre-migration backup if ever needed.
    op.execute("DELETE FROM resources WHERE attributes->>'migrated_from' = 'tgacc'")
