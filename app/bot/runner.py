"""Telegram long polling with a Redis lease and fenced PostgreSQL progress."""
from __future__ import annotations

import logging
import os
import random
import signal
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from importlib import import_module
from typing import Any
from uuid import uuid4

from flask import Flask
from redis.exceptions import RedisError
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from app.bot.telegram import ALLOWED_UPDATES, BotApi, BotConfigurationError, TgResult
from app.common.ratelimit import LimiterUnavailable
from app.extensions import db, get_redis
from app.models import AppSetting, BotRunnerState, BotUpdate
from app.services import notify

POLL_TIMEOUT_S = 25
LOCK_TTL_MS = 60_000
LOCK_RENEW_EVERY_S = 10
BACKOFF_MAX_S = 60
_MAX_UPDATE_ID = 2**63 - 2
log = logging.getLogger(__name__)
_jitter = random.SystemRandom()
Dispatch = Callable[[dict[str, Any], BotApi], None]


class LostFence(RuntimeError):
    """Progress belongs to a different poller."""


class _InterruptPoll(Exception):
    """Stop a blocking poll without interrupting an update dispatch."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _valid_updates(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return sorted(
        (item for item in value if isinstance(item, dict) and type(item.get("update_id")) is int
         and 0 <= item["update_id"] <= _MAX_UPDATE_ID),
        key=lambda item: item["update_id"],
    )


class Runner:
    def __init__(self, app: Flask, *, dispatch: Dispatch | None = None) -> None:
        self.app = app
        self.dispatch = dispatch
        self.stop = threading.Event()
        self.holder = f"{os.getpid()}:{uuid4().hex}"
        self.lock_key = f"bot:{app.config['RQ_QUEUE']}:lock"
        self.fence: int | None = None
        self.offset: int | None = None
        self.in_poll = False
        self._leased = False
        self._failures = 0
        self._conflicts = 0

    def _acquire(self) -> bool:
        if not get_redis().set(self.lock_key, self.holder, nx=True, px=LOCK_TTL_MS):
            return False
        self._leased = True
        try:
            now = _now()
            row = db.session.execute(
                update(BotRunnerState).where(BotRunnerState.id == 1)
                .values(fence=BotRunnerState.fence + 1, holder=self.holder, acquired_at=now, heartbeat_at=now)
                .returning(BotRunnerState.fence, BotRunnerState.update_offset)
            ).one_or_none()
            if row is None:
                raise LostFence("bot_state_missing")
            db.session.commit()
        except Exception:
            db.session.rollback()
            self._release()
            raise
        self.fence, self.offset = row
        self._renew()
        return True

    def _change_lease(self, *, release: bool) -> bool:
        try:
            with get_redis().pipeline() as pipe:
                pipe.watch(self.lock_key)
                if pipe.get(self.lock_key) not in (self.holder, self.holder.encode()):
                    return False
                pipe.multi()
                if release:
                    pipe.delete(self.lock_key)
                else:
                    pipe.pexpire(self.lock_key, LOCK_TTL_MS)
                return bool(pipe.execute()[0])
        except RedisError:
            return False

    def _renew(self) -> None:
        if self.fence is None or not self._change_lease(release=False):
            raise LostFence("bot_lease_lost")

    def _release(self) -> None:
        self.fence = None
        if self._leased:
            self._leased = False
            self._change_lease(release=True)

    def _fenced_write(self, **values: Any) -> None:
        if self.fence is None or db.session.scalar(
            update(BotRunnerState).where(BotRunnerState.id == 1, BotRunnerState.fence == self.fence)
            .values(**values).returning(BotRunnerState.id)
        ) is None:
            raise LostFence("bot_fence_lost")

    def _process(self, update_data: dict[str, Any], api: BotApi, dispatch: Dispatch) -> None:
        update_id = update_data["update_id"]
        if self.offset is not None and update_id < self.offset:
            return
        self._renew()
        stored_fence = db.session.scalar(db.select(BotRunnerState.fence).where(BotRunnerState.id == 1))
        if stored_fence != self.fence:
            raise LostFence("bot_fence_lost")
        seen = db.session.get(BotUpdate, update_id) is not None
        db.session.remove()
        # Identity and private-chat policy belong to router.dispatch. Old Telegram queue
        # entries can have other update types even with an explicit allowed_updates list.
        if not seen and any(isinstance(update_data.get(kind), dict) for kind in ALLOWED_UPDATES):
            try:
                dispatch(update_data, api)
            except (OperationalError, LimiterUnavailable, RedisError):
                raise
            except Exception:
                # A malformed or unhandled update must not block all later buyers.
                db.session.rollback()
                log.warning("bot update failed", extra={"update_id": update_id})
        self._renew()
        next_offset = update_id + 1
        self._fenced_write(update_offset=next_offset, heartbeat_at=_now(), last_error="")
        db.session.execute(insert(BotUpdate).values(update_id=update_id).on_conflict_do_nothing())
        db.session.commit()
        self.offset = next_offset

    def _poll(self, api: BotApi, once: bool) -> TgResult:
        self.in_poll = True
        try:
            return api.get_updates(self.offset, 0 if once else POLL_TIMEOUT_S)
        finally:
            self.in_poll = False

    def _backoff(self) -> float:
        self._failures = min(self._failures + 1, 7)
        return min(BACKOFF_MAX_S, (2 ** (self._failures - 1)) * _jitter.uniform(0.8, 1.2))

    def _poll_error(self, result: TgResult) -> float:
        self._conflicts = self._conflicts + 1 if result.kind == "conflict" else 0
        self._fenced_write(last_error=result.kind)
        if result.kind in ("unauthorized", "webhook_active") or self._conflicts >= 3:
            notify.open_alert("bot_runtime", None, "Merchant bot cannot poll",
                              f"Telegram polling stopped: {result.kind}.", "critical")
        db.session.commit()
        if result.kind in ("unauthorized", "webhook_active"):
            return 300
        if result.kind == "conflict":
            return 10
        if result.kind == "retry_after":
            return result.retry_after or 5
        return self._backoff()

    def _cycle(self, once: bool) -> float:
        enabled = db.session.get(AppSetting, "bot.enabled")
        if enabled is None or enabled.value is not True:
            db.session.remove()
            self._release()
            return 30
        try:
            api = BotApi.from_config()
        except BotConfigurationError:
            db.session.remove()
            self._release()
            return 30
        db.session.remove()  # do not hold a database connection during a long poll
        if self.dispatch is None:
            self.dispatch = import_module("app.bot.router").dispatch
        if self.fence is None and not self._acquire():
            return _jitter.uniform(5, 10)
        self._renew()
        result = self._poll(api, once)
        self._renew()
        if result.kind != "ok":
            return self._poll_error(result)
        self._failures = self._conflicts = 0
        for update_data in _valid_updates(result.data):
            if self.stop.is_set():
                break
            self._process(update_data, api, self.dispatch)
        self._fenced_write(heartbeat_at=_now(), last_error="")
        db.session.commit()
        return 0

    def _wait(self, remaining: float) -> None:
        while remaining > 0 and not self.stop.is_set():
            step = min(remaining, LOCK_RENEW_EVERY_S) if self.fence is not None else remaining
            if self.stop.wait(step):
                return
            remaining -= step
            if self.fence is not None:
                self._renew()

    @contextmanager
    def _signals(self) -> Iterator[None]:
        if threading.current_thread() is not threading.main_thread():
            yield
            return

        def stop(_signum: int, _frame: Any) -> None:
            self.stop.set()
            if self.in_poll:
                raise _InterruptPoll

        previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)}
        try:
            yield
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)

    def run(self, once: bool = False) -> int:
        with self.app.app_context(), self._signals():
            try:
                while not self.stop.is_set():
                    try:
                        delay = self._cycle(once)
                        if once:
                            break
                        self._wait(delay)
                    except LostFence:
                        db.session.rollback()
                        self._release()
                        if once:
                            break
                        self.stop.wait(_jitter.uniform(5, 10))
                    except (SQLAlchemyError, RedisError, LimiterUnavailable):
                        db.session.rollback()
                        self._release()
                        log.warning("bot dependency unavailable")
                        if once:
                            return 1
                        self.stop.wait(self._backoff())
            except _InterruptPoll:
                pass
            finally:
                self._release()
        return 0
