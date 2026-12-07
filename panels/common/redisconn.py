"""Redis client for the panel processes (ACL user + password from REDIS_PASSWORD_FILE)."""

from __future__ import annotations

import redis

from panels.config import PanelConfig


def make_redis(cfg: PanelConfig) -> redis.Redis | None:
    if not cfg.redis_host:
        return None
    return redis.Redis(
        host=cfg.redis_host,
        port=cfg.redis_port,
        username=cfg.redis_user,
        password=cfg.redis_password,
        socket_timeout=10,
        socket_connect_timeout=3,
        health_check_interval=30,
        decode_responses=False,
    )
