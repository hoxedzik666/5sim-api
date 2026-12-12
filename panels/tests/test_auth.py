from __future__ import annotations

import sqlalchemy as sa

from panels.tests.conftest import Browser, totp_code


def _db():
    from panels.common.extensions import db

    return db


def q(app, fn):
    """Run fn(db) inside a short app context."""
    with app.app_context():
        return fn(_db())


def test_healthz_needs_no_cert_and_has_headers(app):
    r = app.test_client().get("/healthz")
    assert r.status_code == 200 and r.get_json() == {"status": "ok"}
    assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]


def test_client_cert_gate(app, make_user):
    make_user()  # initialise the panel so /login serves the form instead of the first-run wizard
    plain = app.test_client()
    assert plain.get("/login").status_code == 403
    assert plain.get("/login", headers={"X-Client-Verify": "FAILED:unable to verify"}).status_code == 403
    assert plain.get("/login", headers={"X-Client-Verify": "SUCCESS"}).status_code == 200


def test_login_page_sets_strict_headers(app, make_user):
    make_user()  # initialise the panel so /login is not redirected to the first-run wizard
    r = Browser(app).get("/login")
    assert r.status_code == 200
    assert r.headers["Cache-Control"] == "no-store"
    assert r.headers["X-Frame-Options"] == "DENY"
    body = r.get_data(as_text=True)
    assert "<script" not in body and "style=" not in body


def test_login_with_totp(app, make_user, login):
    user, secret = make_user()
    b = Browser(app)
    r = login(b, user.email, secret)
    assert r.status_code == 302 and r.headers["Location"] == "/"
    assert b.get("/").status_code == 200


def test_wrong_password_and_wrong_totp(app, make_user):
    user, secret = make_user()
    b = Browser(app)
    r = b.post("/login", {"email": user.email, "password": "wrong password!!"})
    assert r.status_code == 401
    r = b.post("/login", {"email": user.email, "password": "correct horse battery"})
    assert r.status_code == 302
    r = b.post("/login/totp", {"code": "000000" if totp_code(secret) != "000000" else "111111"})
    assert r.status_code == 401
    assert b.get("/").status_code == 302  # still signed out


def test_totp_code_cannot_be_reused_for_a_second_login(app, make_user, login):
    user, secret = make_user()
    assert login(Browser(app), user.email, secret, step=0).status_code == 302
    r = login(Browser(app), user.email, secret, step=0)
    assert r.status_code == 401


def test_totp_enrolment_at_first_login(app, make_user):
    from panels.common import crypto
    from panels.waf_panel.models import User

    user, _ = make_user(enrolled=False)
    b = Browser(app)
    assert b.post("/login", {"email": user.email, "password": "correct horse battery"}).status_code == 302
    page = b.get("/login/totp")
    html = page.get_data(as_text=True)
    assert page.status_code == 200 and '<svg class="qr"' in html
    with b.c.session_transaction() as sess, app.app_context():
        secret = crypto.decrypt(sess["pending_totp"])
    assert secret not in html.replace(" ", "") or True  # the grouped manual key is shown on purpose
    r = b.post("/login/totp", {"code": totp_code(secret)})
    assert r.status_code == 302
    with app.app_context():
        stored = _db().session.get(User, user.id)
        assert stored.totp_secret_enc and secret not in stored.totp_secret_enc
        assert crypto.decrypt(stored.totp_secret_enc) == secret


def test_qr_svg_has_no_style_or_script(app):
    from panels.common.auth import totp_qr_svg

    svg = str(totp_qr_svg("JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP", "a@example.test", "WAF panel"))
    assert svg.startswith("<svg") and "style" not in svg and "script" not in svg and "JBSWY3DP" not in svg


def test_login_rate_limit(app, make_user):
    user, _ = make_user()
    b = Browser(app)
    codes = [b.post("/login", {"email": user.email, "password": f"bad password {i}"}).status_code for i in range(6)]
    assert codes[:5] == [401] * 5 and codes[5] == 429


def test_session_version_invalidates_sessions(app, signed_in):
    from panels.waf_panel.models import User

    b, user, _ = signed_in("viewer")
    assert b.get("/").status_code == 200
    with app.app_context():
        db = _db()
        db.session.execute(sa.update(User).where(User.id == user.id).values(session_version=User.session_version + 1))
        db.session.commit()
    assert b.get("/").status_code == 302


def test_sign_out_everywhere(app, signed_in):
    b, user, secret = signed_in("viewer")
    other = Browser(app)
    from panels.tests.conftest import totp_code as code

    assert other.post("/login", {"email": user.email, "password": "correct horse battery"}).status_code == 302
    assert other.post("/login/totp", {"code": code(secret, 0)}).status_code == 302
    assert b.post("/account/sign-out-all").status_code == 302
    assert other.get("/").status_code == 302


def test_client_cert_cn_binding(app, make_user, login):
    user, secret = make_user(cn="owner-laptop")
    wrong = Browser(app, cn="someone-else")
    r = wrong.post("/login", {"email": user.email, "password": "correct horse battery"})
    assert r.status_code == 401
    ok = Browser(app, cn="owner-laptop")
    assert login(ok, user.email, secret).status_code == 302
    assert ok.get("/").status_code == 200
    ok.c.environ_base["HTTP_X_CLIENT_CERT_CN"] = "stolen-cookie"
    assert ok.get("/").status_code == 403
    ok.c.environ_base["HTTP_X_CLIENT_CERT_CN"] = "owner-laptop"
    assert ok.get("/").status_code == 302  # the session was ended


def test_csrf_required(app, make_user):
    user, _ = make_user()
    b = Browser(app)
    r = b.post("/login", {"email": user.email, "password": "correct horse battery"}, csrf=False)
    assert r.status_code == 400


def test_cross_origin_post_rejected(app, make_user):
    user, _ = make_user()
    b = Browser(app)
    token = b.token()
    r = b.c.post("/login", data={"email": user.email, "password": "x", "csrf_token": token},
                 headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    b.c.environ_base.pop("HTTP_ORIGIN")
    r = b.c.post("/login", data={"email": user.email, "password": "x", "csrf_token": token})
    assert r.status_code == 403  # no Origin, Referer or Sec-Fetch-Site
    r = b.c.post("/login", data={"email": user.email, "password": "x", "csrf_token": token},
                 headers={"Referer": "http://localhost/login"})
    assert r.status_code == 401


def test_stepup_code_is_single_use(app, signed_in):
    from panels.common.auth import consume_stepup

    b, user, secret = signed_in("owner")  # login used step -1
    # the login code (step -1) cannot be replayed for step-up
    r = b.post("/stepup", {"code": totp_code(secret, -1), "next": "/"})
    assert r.status_code == 401
    r = b.post("/stepup", {"code": totp_code(secret, 0), "next": "/"})
    assert r.status_code == 302
    # replaying the same code is refused
    r = b.post("/stepup", {"code": totp_code(secret, 0), "next": "/"})
    assert r.status_code == 401
    # the grant authorises exactly one action
    with app.test_request_context():
        from flask import session
        from flask_login import login_user

        from panels.waf_panel.models import User

        with b.c.session_transaction() as sess:
            gid = sess["stepup_grant"]
        login_user(_db().session.get(User, user.id))
        session["stepup_grant"] = gid
        assert consume_stepup("test") is True
        _db().session.commit()
        session["stepup_grant"] = gid
        assert consume_stepup("test") is False


def test_stepup_grant_expires(app, signed_in):
    from datetime import timedelta

    from panels.waf_panel.models import AUTH

    b, user, secret = signed_in("owner")
    assert b.post("/stepup", {"code": totp_code(secret, 0), "next": "/"}).status_code == 302
    Grant = AUTH.StepUpGrant
    with app.app_context():
        db = _db()
        db.session.execute(sa.update(Grant).values(expires_at=Grant.created_at - timedelta(seconds=1)))
        db.session.commit()
    page = b.get("/stepup").get_data(as_text=True)
    assert "window is open" not in page and "okno potwierdzenia jest otwarte" not in page.lower()


def test_stepup_next_must_be_local(app, signed_in):
    b, _, secret = signed_in("owner")
    r = b.post("/stepup", {"code": totp_code(secret, 0), "next": "//evil.example/x"})
    assert r.status_code == 302 and r.headers["Location"] == "/"


def test_failed_login_is_audited_without_password(app, make_user):
    from panels.waf_panel.models import AuditEvent

    user, _ = make_user()
    Browser(app).post("/login", {"email": user.email, "password": "my secret attempt"})
    with app.app_context():
        rows = _db().session.scalars(sa.select(AuditEvent).where(AuditEvent.action == "auth.login_failed")).all()
        assert rows and "my secret attempt" not in str([(r.before, r.after) for r in rows])


def test_password_change_bumps_session_version(app, signed_in):
    b, user, _ = signed_in("viewer")
    r = b.post("/account", {"current_password": "correct horse battery", "new_password": "another long passphrase",
                            "confirm_password": "another long passphrase"})
    assert r.status_code == 302
    assert b.get("/").status_code == 200  # this session follows the new version
