"""infra-status: the only client of socket-proxy (INFRA_V2_CONTRACTS section 6).

Standalone on purpose: Flask, the standard library and requests only (no panels.common).
"""

from .app import create_app

__all__ = ["create_app"]
