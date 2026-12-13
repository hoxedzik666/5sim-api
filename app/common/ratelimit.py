import logging

from flask import current_app

from app.extensions import get_redis

log = logging.getLogger(__name__)


class LimiterUnavailable(Exception):
    pass


def hit(key: str, limit: int | None = None, window: int | None = None) -> bool:
    """Count an attempt before acting on it. True = allowed. Fails closed (raises).

    Fixed window: the first hit starts it and later hits never extend it (`EXPIRE … NX`, Redis 7+).
    Refreshing the TTL on every hit would keep the counter alive for as long as a client keeps
    calling, so a steady client under the limit would end up locked out for good.
    `NX` also gives a TTL to a counter that somehow has none, so no key can block forever.
    """
    limit = limit or current_app.config["LOGIN_MAX_ATTEMPTS"]
    window = window or current_app.config["LOGIN_WINDOW_SEC"]
    try:
        pipe = get_redis().pipeline()
        pipe.incr(f"rl:{key}")
        pipe.expire(f"rl:{key}", window, nx=True)
        count = pipe.execute()[0]
    except Exception as exc:
        log.error("rate limiter unavailable: %s", type(exc).__name__)
        raise LimiterUnavailable from exc
    return int(count) <= limit


def is_blocked(key: str, limit: int | None = None) -> bool:
    limit = limit or current_app.config["LOGIN_MAX_ATTEMPTS"]
    try:
        value = get_redis().get(f"rl:{key}")
    except Exception as exc:
        raise LimiterUnavailable from exc
    return int(value or 0) >= limit


def clear(*keys: str) -> None:
    try:
        get_redis().delete(*[f"rl:{k}" for k in keys])
    except Exception:
        log.warning("rate limiter clear failed")
