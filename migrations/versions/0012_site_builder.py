"""Site builder pages and first-run onboarding state (ADR-019 steps 2-4).

Schema: a new table `site_pages` (block-based pages of the public site). Purely additive: no
existing table or column changes, so the upgrade is safe on a live database.

Data: the setting `platform.onboarding` drives the panel's first-run checklist. A database that
already has users is an existing install: it is marked completed here, so no running panel is
suddenly redirected to the checklist. A database without users (a new install) gets no row, which
the panel reads as "onboarding pending". `ON CONFLICT DO NOTHING` keeps an existing state untouched.

Downgrade drops `site_pages` (and every page in it). The `platform.onboarding` and `site.*` settings
rows are left in `app_settings`: older code ignores them and a later upgrade keeps them.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-12 12:00:00.000000

"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = '0012'
down_revision = '0011'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'site_pages',
        sa.Column('id', sa.BigInteger(), nullable=False),
        sa.Column('slug', sa.String(length=60), nullable=False),
        sa.Column('title', sa.String(length=120), nullable=False),
        sa.Column('kind', sa.String(length=20), server_default='custom', nullable=False),
        sa.Column('is_home', sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column('show_in_nav', sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column('nav_order', sa.Integer(), server_default='0', nullable=False),
        sa.Column('seo_title', sa.String(length=70), server_default='', nullable=False),
        sa.Column('seo_description', sa.String(length=160), server_default='', nullable=False),
        sa.Column('draft_blocks', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"),
                  nullable=False),
        sa.Column('published_blocks', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_by', sa.BigInteger(), nullable=True),
        sa.Column('updated_by', sa.BigInteger(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("kind IN ('landing', 'shop', 'custom')", name='ck_site_pages_kind'),
        sa.CheckConstraint("slug ~ '^[a-z0-9](?:[a-z0-9-]{0,58}[a-z0-9])?$'", name='ck_site_pages_slug'),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['updated_by'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('slug'),
    )
    # At most one home page: a partial unique index over the rows with is_home = true.
    op.create_index('uq_site_pages_home', 'site_pages', ['is_home'], unique=True,
                    postgresql_where=sa.text('is_home'))

    # Existing installs (users present) skip the first-run checklist; new installs start pending.
    op.execute(
        """
        INSERT INTO app_settings (key, value, updated_at)
        SELECT 'platform.onboarding',
               jsonb_build_object('shop', NULL, 'site', NULL, 'infra', NULL,
                                  'completed_at', to_char(now() AT TIME ZONE 'UTC',
                                                          'YYYY-MM-DD"T"HH24:MI:SS"+00:00"')),
               now()
         WHERE EXISTS (SELECT 1 FROM users)
        ON CONFLICT (key) DO NOTHING
        """
    )


def downgrade():
    op.drop_index('uq_site_pages_home', table_name='site_pages', postgresql_where=sa.text('is_home'))
    op.drop_table('site_pages')
