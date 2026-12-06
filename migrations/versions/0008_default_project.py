"""Seed the default integration project and bind existing integrations to it.

Integrations are scoped to a project (stage 2). A fresh install and every existing install get one
project, `5sim-api`; more can be added from Settings -> Projects later. Nothing is deleted: only
integrations with no project at all are bound.

Both steps are idempotent, so re-running the migration on a database that already has the row is a
no-op rather than a duplicate-key error.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-06 22:10:00.000000

"""
from alembic import op

# revision identifiers, used by Alembic.
revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None

DEFAULT_SLUG = '5sim-api'
DEFAULT_NAME = '5sim-api'


def upgrade():
    op.execute(
        f"""
        INSERT INTO projects (name, slug, description, status, tags, created_at, updated_at)
        VALUES ('{DEFAULT_NAME}', '{DEFAULT_SLUG}',
                'Default project for the Delivery Hub integrations.', 'active', ARRAY[]::varchar[],
                now(), now())
        ON CONFLICT (slug) DO NOTHING
        """
    )
    op.execute(
        f"""
        UPDATE integrations
           SET project_id = (SELECT id FROM projects WHERE slug = '{DEFAULT_SLUG}')
         WHERE project_id IS NULL
        """
    )


def downgrade():
    # The project row stays: integrations point at it, and dropping it would silently unbind them.
    pass
