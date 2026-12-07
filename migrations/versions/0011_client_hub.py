"""Client Hub fields on products (stage 7): shop visibility, XMRBazaar offer link, shop description.

Additive and safe on a live database: three NOT NULL columns with constant server defaults, which
PostgreSQL 11+ adds without rewriting the table. Every existing product starts hidden from the shop
(`shop_visible = false`), with no offer link and no shop description; nothing changes for buyers
until the owner opts a product in.

Downgrade drops the three columns (and with them the shop settings entered after the upgrade).

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-07 12:00:00.000000

"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '0011'
down_revision = '0010'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('products', sa.Column('shop_visible', sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column('products', sa.Column('offer_url', sa.String(length=500), server_default='', nullable=False))
    op.add_column('products', sa.Column('shop_description', sa.Text(), server_default='', nullable=False))


def downgrade():
    op.drop_column('products', 'shop_description')
    op.drop_column('products', 'offer_url')
    op.drop_column('products', 'shop_visible')
