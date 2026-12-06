"""Sign-in: password + TOTP, enrolment, replay protection, rate limiting, sessions and password changes."""
import time

import pyotp
import pytest

from app.extensions import db
from app.models import AuditEvent, User
from tests.conftest import PASSWORD, Session, csrf_token, login, make_user, totp_now


def _password_step(client, email, password=PASSWORD):
    return client.post("/login", data={"email": email, "password": password, "csrf_token": csrf_token(client)})


def test_password_alone_does_not_sign_in(app):
    make_user(app, "a@example.com")
    client = app.test_client()
    assert _password_step(client, "a@example.com").headers["Location"].endswith("/login/mfa")
    assert client.get("/").status_code == 302
    assert client.get("/api/v1/me").status_code == 401


def test_wrong_password_and_unknown_user_are_rejected_and_audited(app):
    make_user(app, "a@example.com")
    client = app.test_client()
    assert _password_step(client, "a@example.com", "wrong password!").status_code == 401
    assert _password_step(client, "nobody@example.com").status_code == 401
    with app.app_context():
        events = db.session.scalars(db.select(AuditEvent).where(AuditEvent.action == "auth.login_failed")).all()
        assert len(events) == 2
        assert all("password" not in str(e.details).lower() or e.details == {"stage": "password"} for e in events)


def test_full_login_with_existing_authenticator(app):
    _, secret = make_user(app, "a@example.com")
    client = login(app, "a@example.com", secret)
    assert client.get("/").status_code == 200
    me = client.get("/api/v1/me").get_json()
    assert me["email"] == "a@example.com" and "users.manage" in me["permissions"]
    assert "mfa_secret" not in str(me) and "password" not in str(me).replace("must_change_password", "")


def test_enrolment_shows_qr_and_saves_secret_only_after_valid_code(app):
    make_user(app, "new@example.com", mfa=False)
    client = app.test_client()
    _password_step(client, "new@example.com")
    page = client.get("/login/mfa").get_data(as_text=True)
    assert "<svg" in page
    with client.session_transaction() as sess:
        assert "pending_mfa" in sess
    manual = page.split('id="manual-key">')[1].split("<")[0].replace(" ", "")
    with app.app_context():
        assert db.session.scalar(db.select(User).where(User.email == "new@example.com")).mfa_secret_enc is None
    token = csrf_token(client, "/login/mfa")
    assert client.post("/login/mfa", data={"code": "000000", "csrf_token": token}).status_code == 401
    resp = client.post("/login/mfa", data={"code": pyotp.TOTP(manual).now(), "csrf_token": token})
    assert resp.status_code == 302
    with app.app_context():
        user = db.session.scalar(db.select(User).where(User.email == "new@example.com"))
        assert user.mfa_secret_enc and manual not in user.mfa_secret_enc


def test_code_cannot_be_replayed(app):
    _, secret = make_user(app, "a@example.com")
    login(app, "a@example.com", secret)
    client = app.test_client()
    _password_step(client, "a@example.com")
    resp = client.post("/login/mfa", data={"code": totp_now(secret), "csrf_token": csrf_token(client, "/login/mfa")})
    assert resp.status_code == 401


def test_mfa_stage_expires(app):
    _, secret = make_user(app, "a@example.com")
    client = app.test_client()
    _password_step(client, "a@example.com")
    with client.session_transaction() as sess:
        sess["pre_at"] = time.time() - 3600
    assert client.get("/login/mfa").headers["Location"].endswith("/login")


def test_rate_limit_locks_after_five_attempts(app):
    make_user(app, "a@example.com")
    client = app.test_client()
    codes = [_password_step(client, "a@example.com", "bad password 123").status_code for _ in range(6)]
    assert codes[:5] == [401] * 5 and codes[5] == 429
    assert _password_step(client, "a@example.com").status_code == 429  # even the right password


def test_rate_limiter_outage_fails_closed(app):
    make_user(app, "a@example.com")

    class Broken:
        def pipeline(self):
            raise ConnectionError("redis down")

    client = app.test_client()
    token = csrf_token(client)
    app.extensions["hub_redis"] = Broken()
    resp = client.post("/login", data={"email": "a@example.com", "password": PASSWORD, "csrf_token": token})
    assert resp.status_code == 503


def test_logout_requires_post(app):
    _, secret = make_user(app, "a@example.com")
    session = Session(login(app, "a@example.com", secret))
    assert session.get("/logout").status_code == 405
    assert session.post("/logout").status_code == 302
    assert session.get("/").status_code == 302


def test_sign_out_everywhere_revokes_other_sessions(app):
    _, secret = make_user(app, "a@example.com")
    first = Session(login(app, "a@example.com", secret))
    second = Session(login(app, "a@example.com", secret, step_offset=1))
    assert first.post("/account/sign-out-all").status_code == 302
    assert first.get("/").status_code == 200  # the current session stays signed in
    assert second.get("/").status_code == 302


def test_must_change_password_blocks_everything_else(app):
    _, secret = make_user(app, "a@example.com", must_change=True)
    session = Session.__new__(Session)
    session.client = login(app, "a@example.com", secret)
    assert session.client.get("/").headers["Location"].endswith("/account/password")
    assert session.client.get("/api/v1/integrations").status_code == 403
    session.token = csrf_token(session.client, "/account/password")
    weak = session.post("/account/password", data={"current_password": PASSWORD, "new_password": "short",
                                                   "confirm_password": "short"})
    assert weak.status_code == 422
    ok = session.post("/account/password", data={"current_password": PASSWORD, "new_password": "a much better passphrase",
                                                 "confirm_password": "a much better passphrase"})
    assert ok.status_code == 302
    assert session.client.get("/").status_code == 200


@pytest.mark.parametrize("path", ["/", "/integrations/", "/admin/users/", "/settings/", "/account"])
def test_pages_redirect_anonymous_users(app, path):
    resp = app.test_client().get(path)
    assert resp.status_code == 302 and "/login" in resp.headers["Location"]


def test_inactive_user_cannot_sign_in(app):
    uid, secret = make_user(app, "a@example.com")
    with app.app_context():
        db.session.get(User, uid).is_active_flag = False
        db.session.commit()
    assert _password_step(app.test_client(), "a@example.com").status_code == 401
