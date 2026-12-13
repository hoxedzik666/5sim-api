"""Fixed-window semantics of `app.common.ratelimit.hit`.

The window starts with the first hit and is never extended by later hits: a client that stays under
the limit for every window must never be locked out, however long it keeps calling.
"""
from __future__ import annotations

import pytest

from app.common import ratelimit


def _redis(app):
    return app.extensions["hub_redis"]


def test_later_hits_do_not_extend_the_window(app):
    with app.app_context():
        assert ratelimit.hit("t:steady", limit=5, window=60)
        # Simulate the window being almost over, then hit again: the TTL must not be reset to 60.
        _redis(app).expire("rl:t:steady", 5)
        assert ratelimit.hit("t:steady", limit=5, window=60)
        assert 0 < _redis(app).ttl("rl:t:steady") <= 5


def test_first_hit_sets_the_window(app):
    with app.app_context():
        assert ratelimit.hit("t:new", limit=5, window=60)
        assert 55 <= _redis(app).ttl("rl:t:new") <= 60


def test_counter_without_ttl_gets_one(app):
    """A key left without a TTL (e.g. an INCR that raced an expiry) must not block forever."""
    with app.app_context():
        _redis(app).set("rl:t:orphan", 3)
        assert ratelimit.hit("t:orphan", limit=5, window=60)
        assert 0 < _redis(app).ttl("rl:t:orphan") <= 60


def test_limit_still_enforced_inside_one_window(app):
    with app.app_context():
        results = [ratelimit.hit("t:burst", limit=3, window=60) for _ in range(5)]
        assert results == [True, True, True, False, False]


def test_fails_closed_when_redis_is_down(app, monkeypatch):
    class Broken:
        def pipeline(self, *a, **kw):
            raise ConnectionError("down")

    with app.app_context():
        monkeypatch.setattr(ratelimit, "get_redis", lambda: Broken())
        with pytest.raises(ratelimit.LimiterUnavailable):
            ratelimit.hit("t:down", limit=3, window=60)
