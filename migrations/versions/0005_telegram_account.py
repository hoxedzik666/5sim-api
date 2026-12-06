"""Telegram account product type (ADR-011): extend constraints and add tg_job_id.

Additive: drops and re-creates two CHECK constraints to include new values, and adds
one nullable column. Safe on a live database (no row rewrites). Downgrade removes the
column and narrows the constraints back.

Revision ID: 0005
Revises: 0003
Create Date: 2026-12-06

"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = '0005'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade():
    # Drop and recreate ck_products_kind to include telegram_account
    op.drop_constraint('ck_products_kind', 'products', type_='check')
    op.create_check_constraint(
        'ck_products_kind', 'products',
        "kind IN ('secret_bundle', 'action_only', 'telegram_account')"
    )

    # Drop and recreate ck_links_status to include handoff
    op.drop_constraint('ck_links_status', 'delivery_links', type_='check')
    op.create_check_constraint(
        'ck_links_status', 'delivery_links',
        "status IN ('active', 'claimed', 'delivered', 'failed', 'expired', 'revoked', 'handoff')"
    )

    # Add tg_job_id column (nullable, no default needed)
    op.add_column('delivery_links', sa.Column('tg_job_id', sa.String(36), nullable=True))


def downgrade():
    op.drop_column('delivery_links', 'tg_job_id')

    op.drop_constraint('ck_links_status', 'delivery_links', type_='check')
    op.create_check_constraint(
        'ck_links_status', 'delivery_links',
        "status IN ('active', 'claimed', 'delivered', 'failed', 'expired', 'revoked')"
    )

    op.drop_constraint('ck_products_kind', 'products', type_='check')
    op.create_check_constraint(
        'ck_products_kind', 'products',
        "kind IN ('secret_bundle', 'action_only')"
    )
