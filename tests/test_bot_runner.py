from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.bot import runner
from app.bot.telegram import BotApi, TgResult
from app.extensions import db, get_redis
from app.models import AppSetting, BotRunnerState, BotUpdate


def _update(id_):
    return {"update_id": id_, "message": {"chat": {"type": "private", "id": 123}, "from": {"id": 123}}}


class FakeTelegram:
    def __init__(self, result):
        self.result = result
        self.polls = []

    def get_updates(self, offset, timeout):
        self.polls.append((offset, timeout))
        return self.result


def _enabled(app, monkeypatch, result):
    with app.app_context():
        db.session.add(AppSetting(key="bot.enabled", value=True))
        db.session.commit()
    api = FakeTelegram(result)
    monkeypatch.setattr(BotApi, "from_config", lambda: api)
    return api


def test_runner_orders_updates_deduplicates_and_resumes_after_restart(app, monkeypatch):
    seen = []
    api = _enabled(app, monkeypatch, TgResult("ok", [_update(3), _update(1), _update(1), {"update_id": True}]))
    first = runner.Runner(app, dispatch=lambda upd, api: seen.append(upd["update_id"]))
    assert first.run(once=True) == 0
    second = runner.Runner(app, dispatch=lambda upd, api: seen.append(upd["update_id"]))
    assert second.run(once=True) == 0
    assert seen == [1, 3] and api.polls == [(None, 0), (4, 0)]
    with app.app_context():
        state = db.session.get(BotRunnerState, 1)
        assert state.fence == 2 and state.update_offset == 4 and state.heartbeat_at is not None
        assert db.session.get(BotUpdate, 1) is not None
        assert get_redis().get(first.lock_key) is None


def test_runner_fences_stale_writes_and_never_releases_other_owners_lease(app):
    first, second = runner.Runner(app), runner.Runner(app)
    with app.app_context():
        assert first._acquire()
        assert not second._acquire()
        get_redis().delete(first.lock_key)  # simulate lease expiry
        assert second._acquire()
        with pytest.raises(runner.LostFence):
            first._fenced_write(update_offset=99)
        db.session.rollback()
        first._release()
        assert get_redis().get(second.lock_key) == second.holder.encode()
        assert db.session.get(BotRunnerState, 1).update_offset is None
        second._release()


def test_runner_skips_poison_and_preserves_a_retryable_update(app, monkeypatch):
    seen = []
    _enabled(app, monkeypatch, TgResult("ok", [_update(1), _update(2), _update(3)]))

    def dispatch(upd, api):
        seen.append(upd["update_id"])
        if upd["update_id"] == 1:
            raise ValueError("untrusted private message")
        raise runner.LimiterUnavailable()

    assert runner.Runner(app, dispatch=dispatch).run(once=True) == 1
    assert seen == [1, 2]
    with app.app_context():
        assert db.session.get(BotRunnerState, 1).update_offset == 2
        assert db.session.get(BotUpdate, 1) is not None
        assert db.session.get(BotUpdate, 2) is None


def test_runner_replays_after_failure_between_dispatch_and_finalization(app, monkeypatch):
    api = _enabled(app, monkeypatch, TgResult("ok", [_update(42)]))
    dispatched = []

    def dispatch(upd, api):
        dispatched.append(upd["update_id"])

    first = runner.Runner(app, dispatch=dispatch)

    def fail_finalize(**values):
        raise runner.OperationalError("update state", {}, OSError())

    monkeypatch.setattr(first, "_fenced_write", fail_finalize)
    assert first.run(once=True) == 1
    with app.app_context():
        assert db.session.get(BotRunnerState, 1).update_offset is None
        assert db.session.get(BotUpdate, 42) is None
    assert runner.Runner(app, dispatch=dispatch).run(once=True) == 0
    assert dispatched == [42, 42] and api.polls == [(None, 0), (None, 0)]


def test_runner_renewal_refuses_a_replaced_lease(app):
    first = runner.Runner(app)
    with app.app_context():
        assert first._acquire()
        get_redis().pexpire(first.lock_key, 1000)
        first._renew()
        assert get_redis().pttl(first.lock_key) > 50_000
        get_redis().set(first.lock_key, "other")
        with pytest.raises(runner.LostFence):
            first._renew()


def test_runner_disabled_never_polls(app, monkeypatch):
    monkeypatch.setattr(BotApi, "from_config", lambda: pytest.fail("disabled bot loaded a token"))
    assert runner.Runner(app).run(once=True) == 0


def test_runner_interrupted_poll_releases_lease_without_acknowledging(app, monkeypatch):
    _enabled(app, monkeypatch, TgResult("ok"))
    instance = runner.Runner(app, dispatch=lambda *_: pytest.fail("unexpected dispatch"))

    def interrupt(*args):
        raise runner._InterruptPoll

    monkeypatch.setattr(instance, "_poll", interrupt)
    assert instance.run(once=True) == 0
    with app.app_context():
        assert get_redis().get(instance.lock_key) is None
        assert db.session.get(BotRunnerState, 1).update_offset is None


def test_runner_records_error_and_honors_retry_delay(app, monkeypatch):
    _enabled(app, monkeypatch, TgResult("retry_after", retry_after=17))
    instance = runner.Runner(app, dispatch=lambda *_: pytest.fail("unexpected dispatch"))
    waits = []

    def wait(delay):
        waits.append(delay)
        instance.stop.set()

    monkeypatch.setattr(instance, "_wait", wait)
    assert instance.run() == 0
    assert waits == [17]
    with app.app_context():
        state = db.session.get(BotRunnerState, 1)
        assert state.last_error == "retry_after" and state.update_offset is None
        assert state.heartbeat_at <= datetime.now(timezone.utc)
