"""Gunicorn entry point: ``panels.infra_status.wsgi:app``.

Refuses to start (raises ConfigError) when INFRA_STATUS_TOKEN_FILE is missing or invalid.
"""

from __future__ import annotations

import logging
import sys

from .app import create_app


def _configure_logging() -> None:
    logger = logging.getLogger("panels.infra_status")
    if logger.handlers:
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s infra_status %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


_configure_logging()
app = create_app()
