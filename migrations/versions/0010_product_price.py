"""Price a product in USD (objective 6).

Additive and safe on a live database: one nullable column with no default, so no table rewrite and
no backfill. NULL means the product is not priced in the panel; the XMR equivalent is computed from
the rate the `price.refresh` job stores in `app_settings['price.xmr_usd']`.

Downgrade drops the column (and with it the prices entered after the upgrade).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-07 10:00:00.000000

"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '0010'
down_revision = '0009'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('products', sa.Column('price_usd', sa.Numeric(precision=12, scale=2), nullable=True))


def downgrade():
    op.drop_column('products', 'price_usd')
