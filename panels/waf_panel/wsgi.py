"""Gunicorn entry point: `panels.waf_panel.wsgi:app` (contract section 1)."""

from panels.waf_panel.app import create_app

app = create_app()
