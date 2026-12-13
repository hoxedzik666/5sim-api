"""Add PGP-encrypted file products and per-link ciphertext storage.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-13 12:00:00.000000

"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint("ck_products_kind", "products", type_="check")
    op.create_check_constraint(
        "ck_products_kind", "products",
        "kind IN ('secret_bundle', 'action_only', 'telegram_account', 'file')",
    )
    op.add_column("delivery_links", sa.Column("file_enc", sa.Text(), server_default="", nullable=False))


def downgrade():
    connection = op.get_bind()
    if connection.execute(sa.text("SELECT EXISTS (SELECT 1 FROM products WHERE kind = 'file')")).scalar_one():
        raise RuntimeError("Cannot downgrade while file products exist; export or remove them first")
    op.drop_column("delivery_links", "file_enc")
    op.drop_constraint("ck_products_kind", "products", type_="check")
    op.create_check_constraint(
        "ck_products_kind", "products", "kind IN ('secret_bundle', 'action_only', 'telegram_account')",
    )
