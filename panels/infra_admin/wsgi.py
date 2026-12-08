"""Gunicorn entry point: `panels.infra_admin.wsgi:app` (contract section 1)."""

from panels.infra_admin.app import create_app

app = create_app()
