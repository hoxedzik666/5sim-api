"""Store the delivery link token encrypted so an admin can re-display the buyer URL.

Additive and safe on a live database: one new TEXT column with a server default of ''.
Existing rows keep '' — those links cannot be re-shown (the raw token was never stored),
which the panel reports instead of failing.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-06

"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('delivery_links',
                  sa.Column('token_enc', sa.Text(), nullable=False, server_default=''))


def downgrade():
    op.drop_column('delivery_links', 'token_enc')
