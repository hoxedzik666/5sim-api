"""Step-up MFA for payment admin actions (docs/superpowers/specs/xmr/01 §5): one fresh TOTP step per
action, shared replay protection with sign-in, rate limit that fails closed, audit without the code,
and the `user.created` chain from the audit log."""
from __future__ import annotations

import json
import logging
import time
from types import SimpleNamespace

import pyotp
import pytest
from flask_login import login_user

from app.common import audit, auth, ratelimit
from app.common.errors import ApiError
from app.extensions import db
from app.models import AuditEvent, User
from tests.conftest import login, make_user

ACTION = "payments.settle"


@pytest.fixture
def frozen(monkeypatch):
    """Pin the clock that `totp_match_step` reads, so a test never straddles a 30 s step boundary."""
    fixed = float(int(time.time()))
    monkeypatch.setattr(auth, "time", SimpleNamespace(time=lambda: fixed))
    return int(fixed) // auth.TOTP_STEP


def _code(secret: str, step: int) -> str:
    return pyotp.TOTP(secret, interval=auth.TOTP_STEP).at(step * auth.TOTP_STEP)


def _user(email: str) -> User:
    user = db.session.scalar(db.select(User).where(User.email == email))
    assert user is not None
    return user


def _last_step(user_id: int) -> int | None:
    db.session.expire_all()
    return db.session.scalar(db.select(User.mfa_last_step).where(User.id == user_id))


def _events(action: str) -> list[AuditEvent]:
    db.session.expire_all()
    return list(db.session.scalars(db.select(AuditEvent).where(AuditEvent.action == action)
                                   .order_by(AuditEvent.id)))


def _verify(user: User, code: str, **kw) -> None:
    auth.verify_step_up(user, code, action=kw.pop("action", ACTION), **kw)


def _raises(code: str, status: int, fn, *args, **kw) -> None:
    with pytest.raises(ApiError) as exc:
        fn(*args, **kw)
    assert (exc.value.code, exc.value.status) == (code, status)


def test_step_up_fresh_code_audited(app, frozen, caplog):
    uid, secret = make_user(app, "a@example.com")
    code = _code(secret, frozen)
    caplog.set_level(logging.DEBUG)
    with app.test_request_context():
        _verify(_user("a@example.com"), code, target="invoice:7")
        assert _last_step(uid) == frozen
        events = _events("auth.step_up")
        assert len(events) == 1
        event = events[0]
        assert event.details == {"action": ACTION, "target": "invoice:7"}
        assert (event.actor_id, event.target_type, event.target_id) == (uid, "user", str(uid))
        dump = json.dumps([[e.action, e.actor_label, e.target_id, e.details]
                           for e in db.session.scalars(db.select(AuditEvent))])
        assert code not in dump and secret not in dump
    assert code not in caplog.text and secret not in caplog.text


def test_step_up_rejects_login_code_replay(app):
    uid, secret = make_user(app, "a@example.com")
    login(app, "a@example.com", secret)  # consumes the current step
    with app.test_request_context():
        login_step = _last_step(uid)
        assert login_step is not None
        login_code = _code(secret, login_step)
        _raises("step_up_replayed", 403, _verify, _user("a@example.com"), login_code)
        assert _last_step(uid) == login_step
        assert [e.details for e in _events("auth.step_up_failed")] == [{"action": ACTION, "reason": "replayed"}]
        assert _events("auth.step_up") == []


def test_step_up_one_code_one_action(app, frozen):
    uid, secret = make_user(app, "a@example.com")
    with app.test_request_context():
        user = _user("a@example.com")
        _verify(user, _code(secret, frozen), action="payments.settle", target="1")
        # The same code for a second action, and an older step, are both refused.
        _raises("step_up_replayed", 403, _verify, user, _code(secret, frozen), action="refunds.approve", target="2")
        _raises("step_up_replayed", 403, _verify, user, _code(secret, frozen - 1), action="refunds.approve")
        assert _last_step(uid) == frozen
        # Only the next step (a new code) authorises the next action.
        _verify(user, _code(secret, frozen + 1), action="refunds.approve", target="2")
        assert _last_step(uid) == frozen + 1
        assert [e.details["action"] for e in _events("auth.step_up")] == ["payments.settle", "refunds.approve"]
        # Wrong-format and wrong codes are invalid, not replayed (fresh limiter window: 4 attempts used).
        ratelimit.clear(f"stepup:{uid}")
        _raises("step_up_invalid", 403, _verify, user, "12345")
        _raises("step_up_invalid", 403, _verify, user, "")
        assert [e.details["reason"] for e in _events("auth.step_up_failed")] == [
            "replayed", "replayed", "invalid", "invalid"]


def test_step_up_consumed_even_if_action_fails(app, frozen):
    uid, secret = make_user(app, "a@example.com")
    with app.test_request_context():
        user = _user("a@example.com")
        _verify(user, _code(secret, frozen), target="invoice:9")
        # The action that follows fails and its transaction is rolled back, as a view would do on 409.
        try:
            audit.record("payments.settled", "invoice", 9, actor=user)
            raise ApiError("conflict", "Invoice changed", 409)
        except ApiError:
            db.session.rollback()
        assert _last_step(uid) == frozen  # the step stays consumed
        assert len(_events("auth.step_up")) == 1
        assert _events("payments.settled") == []
        _raises("step_up_replayed", 403, _verify, user, _code(secret, frozen))


def test_step_up_rate_limit_and_fail_closed(app, frozen, monkeypatch):
    uid, secret = make_user(app, "a@example.com")
    make_user(app, "nomfa@example.com", mfa=False)
    with app.test_request_context():
        user = _user("a@example.com")
        wrong = "000000" if _code(secret, frozen) != "000000" else "111111"
        for _ in range(auth.STEP_UP_MAX_ATTEMPTS):
            _raises("step_up_invalid", 403, _verify, user, wrong)
        # The 6th attempt is refused before the code is looked at, so a right code is not consumed.
        _raises("step_up_locked", 429, _verify, user, _code(secret, frozen))
        assert _last_step(uid) is None
        assert _events("auth.step_up") == []

        # Limiter down: fail closed, nothing consumed.
        ratelimit.clear(f"stepup:{uid}")

        real_hit = ratelimit.hit

        def down(*args, **kwargs):
            raise ratelimit.LimiterUnavailable

        monkeypatch.setattr(ratelimit, "hit", down)
        _raises("step_up_unavailable", 503, _verify, user, _code(secret, frozen))
        assert _last_step(uid) is None
        monkeypatch.setattr(ratelimit, "hit", real_hit)

        # No authenticator on the account: refused, never "allowed because MFA is off".
        _raises("step_up_unavailable", 403, _verify, _user("nomfa@example.com"), "123456")

        # A secret this server cannot decrypt: refused with mfa_unreadable.
        db.session.execute(db.update(User).where(User.id == uid).values(mfa_secret_enc="not-a-fernet-token"))
        db.session.commit()
        _raises("mfa_unreadable", 500, _verify, _user("a@example.com"), _code(secret, frozen))
        assert _last_step(uid) is None
        assert [e.details["reason"] for e in _events("auth.step_up_failed")] == ["invalid"] * 5 + ["unreadable"]


def test_require_fresh_totp_reads_body_and_marks_view(app, frozen):
    uid, secret = make_user(app, "a@example.com")
    calls: list[int] = []

    @auth.require_fresh_totp("refunds.approve", target_arg="refund_id")
    def approve(refund_id: int):
        calls.append(refund_id)
        return "ok"

    assert approve.step_up_action == "refunds.approve"
    code = _code(secret, frozen)
    with app.test_request_context("/api/v1/refunds/5/approve", method="POST",
                                  json={auth.STEP_UP_FIELD: code}):
        login_user(_user("a@example.com"))
        assert approve(refund_id=5) == "ok"
        assert [e.details for e in _events("auth.step_up")] == [{"action": "refunds.approve", "target": "5"}]
    # The code in the query string is never read; the body is.
    with app.test_request_context(f"/api/v1/refunds/6/approve?{auth.STEP_UP_FIELD}={_code(secret, frozen + 1)}",
                                  method="POST", json={}):
        login_user(_user("a@example.com"))
        _raises("step_up_invalid", 403, approve, refund_id=6)
    assert calls == [5]


def test_created_by_chain_two_levels(app):
    a_id, _ = make_user(app, "a@example.com")
    b_id, _ = make_user(app, "b@example.com")
    c_id, _ = make_user(app, "c@example.com")
    d_id, _ = make_user(app, "d@example.com")
    with app.test_request_context():
        a, b, c = _user("a@example.com"), _user("b@example.com"), _user("c@example.com")
        audit.record("user.created", "user", a_id, {"via": "setup_wizard"}, actor_label="setup")
        audit.record("user.created", "user", b_id, actor=a)
        audit.record("user.created", "user", c_id, actor=b)
        audit.record("user.created", "user", d_id, actor=c)
        audit.record("user.updated", "user", c_id, actor=a)  # other actions do not count
        db.session.commit()
        assert auth.created_by_chain(a_id) == set()  # the wizard account has no creator
        assert auth.created_by_chain(b_id) == {a_id}
        assert auth.created_by_chain(c_id) == {a_id, b_id}
        assert auth.created_by_chain(d_id) == {a_id, b_id, c_id}
        assert auth.created_by_chain(d_id, depth=2) == {b_id, c_id}
        assert auth.created_by_chain(999) == set()


def test_require_sets_required_permission(app):
    @auth.require("payments.view")
    def page():
        return "ok"

    assert page.required_permission == "payments.view"
    assert page.__name__ == "page"
    assert app.view_functions["ui.platform_reset_page"].required_permission == "settings.manage"

    perms = auth.ROLE_PERMISSIONS
    assert frozenset({"payments.settle", "refunds.approve", "payments.configure"}) == auth.STEP_UP_PERMISSIONS
    assert {"view", "payments.view"} <= perms["viewer"]
    assert perms["viewer"] & {"payments.manage", "refunds.request", "bot.manage"} == set()
    assert {"payments.view", "payments.manage", "refunds.request", "bot.manage"} <= perms["operator"]
    assert perms["admin"] >= perms["operator"] | auth.STEP_UP_PERMISSIONS
    assert perms["operator"] & auth.STEP_UP_PERMISSIONS == set()
    assert perms["viewer"] & auth.STEP_UP_PERMISSIONS == set()


def test_step_up_refuses_pending_session_changes(app, admin):
    """A refused code commits its audit row; it must never commit a caller's half-done edits."""
    with app.test_request_context():
        user = db.session.scalar(db.select(User).order_by(User.id))
        assert user is not None
        before = user.display_name
        user.display_name = "changed before step-up"
        with pytest.raises(RuntimeError):
            _verify(user, "000000")
        db.session.rollback()
        db.session.expire_all()
        assert db.session.get(User, user.id).display_name == before


def _step_up_endpoints(app) -> dict[str, object]:
    return {endpoint: view for endpoint, view in app.view_functions.items()
            if getattr(view, "required_permission", None) in auth.STEP_UP_PERMISSIONS}


def test_step_up_routes_complete(app):
    """Every route behind a step-up permission spends a fresh TOTP step: an /api/v1 route through
    require_fresh_totp (`step_up_action`), a form page by calling verify_step_up itself and being
    listed in the module's STEP_UP_FORM_VIEWS. Such routes only accept POST."""
    import inspect

    from app.modules import payments

    guarded = _step_up_endpoints(app)
    assert guarded, "no step-up routes registered"
    for endpoint, view in guarded.items():
        rules = [rule for rule in app.url_map.iter_rules() if rule.endpoint == endpoint]
        assert rules and all(rule.methods <= {"POST", "OPTIONS"} for rule in rules), endpoint
        if getattr(view, "step_up_action", None):
            continue
        assert endpoint in payments.STEP_UP_FORM_VIEWS, f"{endpoint} has no step-up"
        source = inspect.getsource(inspect.unwrap(view))
        assert f'_step_up("{payments.STEP_UP_FORM_VIEWS[endpoint]}"' in source, endpoint
    # The list names only real step-up routes, so it cannot hide a renamed or downgraded view.
    assert set(payments.STEP_UP_FORM_VIEWS) <= set(guarded)
    assert "verify_step_up(" in inspect.getsource(payments._step_up)


def test_operator_cannot_change_policy_or_approve(app, operator):
    from flask import url_for

    with app.test_request_context():
        paths = []
        for endpoint in _step_up_endpoints(app):
            rule = next(rule for rule in app.url_map.iter_rules() if rule.endpoint == endpoint)
            paths.append(url_for(endpoint, **dict.fromkeys(rule.arguments, 1)))
    assert paths
    for path in paths:
        response = operator.post(path, data={auth.STEP_UP_FIELD: "123456", "comment": "x" * 20,
                                             "reason": "operator_review"})
        assert response.status_code == 403, path
    # Refused by permission before any code is looked at, and nothing was written.
    with app.app_context():
        from app.models import AppSetting

        assert _events("auth.step_up") == [] and _events("auth.step_up_failed") == []
        keys = set(db.session.scalars(db.select(AppSetting.key)))
    assert not {key for key in keys if key.startswith(("payments.", "bot."))}
