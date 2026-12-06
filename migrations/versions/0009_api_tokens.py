"""API tokens for the machine link endpoint (stage F).

Additive and safe on a live database: one new, empty table. A shop or bot presents
`Authorization: Bearer dhk_...` to `POST /api/v1/external/links`; only the SHA-256 of that token
is stored (`token_hash`), plus a short masked `hint` for the panel list.

Downgrade drops the table (and with it every issued token: shops using them get 401 until new
tokens are created after the next upgrade).

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-06 23:30:00.000000

"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'api_tokens',
        sa.Column('id', sa.BigInteger(), nullable=False),
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('integration_id', sa.BigInteger(), nullable=True),
        sa.Column('token_hash', sa.String(length=64), nullable=False),
        sa.Column('hint', sa.String(length=40), nullable=False, server_default=''),
        sa.Column('scopes', postgresql.JSONB(astext_type=sa.Text()), nullable=False,
                  server_default=sa.text("""'["links.create"]'::jsonb""")),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('last_used_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_by', sa.BigInteger(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['integration_id'], ['integrations.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('token_hash'),
    )


def downgrade():
    op.drop_table('api_tokens')
