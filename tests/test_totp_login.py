import re
import time

import pyotp
import pytest

import app as app_module
from config import PANEL_PASSWORD


class FakeStore:
    def __init__(self):
        self.secret = None
        self.last_step = None

    def load(self):
        return self.secret

    def save(self, secret, step):
        if self.secret is not None:
            return False
        self.secret, self.last_step = secret, step
        return True

    def mark(self, step):
        if self.last_step is not None and self.last_step >= step:
            return False
        self.last_step = step
        return True


class FakeRedis:
    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def delete(self, key):
        self.data.pop(key, None)

    def pipeline(self):
        outer = self

        class Pipe:
            def __init__(self):
                self.results = []

            def incr(self, key):
                outer.data[key] = int(outer.data.get(key, 0)) + 1
                self.results.append(outer.data[key])

            def expire(self, key, ttl):
                self.results.append(True)

            def execute(self):
                return self.results

        return Pipe()


class DownRedis:
    def get(self, key):
        raise ConnectionError("redis down")

    def delete(self, key):
        raise ConnectionError("redis down")

    def pipeline(self):
        raise ConnectionError("redis down")


@pytest.fixture
def store(monkeypatch):
    s = FakeStore()
    monkeypatch.setattr(app_module, "_totp_load_secret", s.load)
    monkeypatch.setattr(app_module, "_totp_save_secret", s.save)
    monkeypatch.setattr(app_module, "_totp_mark_step", s.mark)
    monkeypatch.setattr(app_module, "redis_client", FakeRedis())
    return s


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


def _password(client):
    return client.post("/login", data={"password": PANEL_PASSWORD})


def _pending_secret(client):
    with client.session_transaction() as sess:
        return app_module._totp_fernet.decrypt(sess["totp_pending"].encode()).decode()


def test_password_alone_does_not_log_in(client, store):
    resp = _password(client)
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/login/2fa")
    assert client.get("/dashboard").status_code == 302
    assert client.get("/api/balance").status_code == 401


def test_setup_saves_secret_only_after_valid_code(client, store):
    _password(client)
    page = client.get("/login/2fa")
    assert page.status_code == 200 and b"<svg" in page.data
    assert store.secret is None

    bad = client.post("/login/2fa", data={"code": "000000"})
    assert b"Nieprawid" in bad.data and store.secret is None

    secret = _pending_secret(client)
    ok = client.post("/login/2fa", data={"code": pyotp.TOTP(secret).now()})
    assert ok.status_code == 302 and ok.headers["Location"].endswith("/dashboard")
    assert store.secret == secret
    with client.session_transaction() as sess:
        assert sess["authenticated"] and sess["mfa"] and "totp_pending" not in sess


def test_configured_shows_code_form_without_qr(client, store):
    store.secret = pyotp.random_base32()
    _password(client)
    page = client.get("/login/2fa")
    assert b"<svg" not in page.data and b'name="code"' in page.data


def test_wrong_code_is_counted(client, store):
    store.secret = pyotp.random_base32()
    _password(client)
    client.post("/login/2fa", data={"code": "123456"})
    assert app_module.redis_client.get("login_fail:127.0.0.1") == 1


def test_code_cannot_be_reused(client, store):
    store.secret = pyotp.random_base32()
    code = pyotp.TOTP(store.secret).now()
    _password(client)
    assert client.post("/login/2fa", data={"code": code}).status_code == 302
    client.get("/logout")
    _password(client)
    again = client.post("/login/2fa", data={"code": code})
    assert again.status_code == 200 and b"Nieprawid" in again.data


def test_rate_limit_blocks_code_attempts(client, store):
    store.secret = pyotp.random_base32()
    _password(client)
    app_module.redis_client.data["login_fail:127.0.0.1"] = app_module._LOGIN_MAX_ATTEMPTS
    resp = client.post("/login/2fa", data={"code": pyotp.TOTP(store.secret).now()})
    assert resp.status_code == 429


def test_redis_down_refuses_codes(client, store, monkeypatch):
    store.secret = pyotp.random_base32()
    _password(client)
    monkeypatch.setattr(app_module, "redis_client", DownRedis())
    resp = client.post("/login/2fa", data={"code": pyotp.TOTP(store.secret).now()})
    assert resp.status_code == 503
    assert client.get("/dashboard").status_code == 302


def test_old_session_without_mfa_is_rejected(client, store):
    with client.session_transaction() as sess:
        sess["authenticated"] = True
    assert client.get("/dashboard").status_code == 302
    assert client.get("/api/accounts").status_code == 401


def test_expired_password_stage_returns_to_login(client, store):
    with client.session_transaction() as sess:
        sess["pw_ok_at"] = time.time() - app_module._PW_STAGE_MAX_AGE - 1
    resp = client.get("/login/2fa")
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/login")


def test_2fa_without_password_redirects(client, store):
    resp = client.get("/login/2fa")
    assert resp.status_code == 302 and re.search(r"/login$", resp.headers["Location"])
