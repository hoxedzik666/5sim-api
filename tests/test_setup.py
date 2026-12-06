"""First-run setup wizard (/setup), `flask setup code` and scripts/setup_env.py."""
from __future__ import annotations

import json
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from app.common import crypto
from app.extensions import db
from app.models import AuditEvent, User
from app.modules import setup as setup_mod
from tests.conftest import make_user

ROOT = Path(__file__).resolve().parent.parent
GOOD_PASSWORD = "a long enough setup passphrase"
REAL_PROBE = setup_mod._probe_redis_auth  # captured before conftest's autouse fixture stubs it


def _token(client, path: str = "/setup/") -> str:
    html = client.get(path).get_data(as_text=True)
    match = re.search(r'name="csrf-token" content="([^"]+)"', html) or re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match, f"no CSRF token on {path}"
    return match.group(1)


def _code(app) -> str:
    with app.app_context():
        return setup_mod.generate_code()


def _past_code(app):
    client = app.test_client()
    resp = client.post("/setup/", data={"code": _code(app), "csrf_token": _token(client)})
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/setup/admin"), resp.status_code
    return client


def _admin_form(client, **overrides):
    data = {"display_name": "Owner", "email": "Owner@Example.com", "password": GOOD_PASSWORD,
            "confirm_password": GOOD_PASSWORD, "csrf_token": _token(client, "/setup/admin")}
    data.update(overrides)
    return client.post("/setup/admin", data=data)


def _past_admin(app):
    client = _past_code(app)
    resp = _admin_form(client)
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/setup/security"), resp.status_code
    return client


def _session(client) -> dict:
    with client.session_transaction() as sess:
        return dict(sess)


# ── gate ────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("method,path", [("get", "/setup/"), ("post", "/setup/"), ("get", "/setup/admin"),
                                         ("post", "/setup/admin"), ("get", "/setup/security"), ("post", "/setup/finish")])
def test_every_setup_route_is_404_once_a_user_exists(app, method, path):
    make_user(app, "someone@example.com")
    client = app.test_client()
    token = _token(client, "/login")
    kwargs = {"data": {"csrf_token": token, "code": "X"}} if method == "post" else {}
    assert getattr(client, method)(path, **kwargs).status_code == 404


def test_login_redirects_to_setup_only_without_users(app):
    client = app.test_client()
    resp = client.get("/login")
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/setup/")
    make_user(app, "someone@example.com")
    assert client.get("/login").status_code == 200


def test_setup_pages_are_no_store(app):
    resp = app.test_client().get("/setup/")
    assert resp.status_code == 200
    assert resp.headers["Cache-Control"] == "no-store"


def test_later_steps_redirect_back_without_session_state(app):
    client = app.test_client()
    assert client.get("/setup/admin").headers["Location"].endswith("/setup/")
    assert client.get("/setup/security").headers["Location"].endswith("/setup/")
    client = _past_code(app)
    assert client.get("/setup/security").headers["Location"].endswith("/setup/admin")


def test_stage_expires_after_thirty_minutes(app):
    client = _past_code(app)
    with client.session_transaction() as sess:
        sess["setup_at"] = sess["setup_at"] - setup_mod.STAGE_MAX_AGE_SEC - 1
    assert client.get("/setup/admin").headers["Location"].endswith("/setup/")


# ── one-time code ───────────────────────────────────────────────────────────
def test_code_format_and_only_hash_is_stored(app):
    code = _code(app)
    assert re.fullmatch(r"[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}", code)
    redis = app.extensions["hub_redis"]
    with app.app_context():
        key = setup_mod.code_key()
    stored = redis.get(key).decode()
    assert code not in stored and code.replace("-", "") not in stored and len(stored) == 64
    assert 0 < redis.ttl(key) <= setup_mod.CODE_TTL_SEC


def test_wrong_code_is_rejected(app, rendered):
    _code(app)
    client = app.test_client()
    resp = client.post("/setup/", data={"code": "AAAA-BBBB-CCCC", "csrf_token": _token(client)})
    assert resp.status_code == 401 and "setup/welcome.html" in rendered
    assert "setup_at" not in _session(client)


def test_missing_code_gives_the_same_answer(app):
    client = app.test_client()
    resp = client.post("/setup/", data={"code": "AAAA-BBBB-CCCC", "csrf_token": _token(client)})
    assert resp.status_code == 401


def test_correct_code_is_single_use_and_normalised(app):
    code = _code(app)
    client = app.test_client()
    sloppy = code.lower().replace("-", " ")
    assert client.post("/setup/", data={"code": sloppy, "csrf_token": _token(client)}).status_code == 302
    assert isinstance(_session(client).get("setup_at"), float)
    again = app.test_client()
    assert again.post("/setup/", data={"code": code, "csrf_token": _token(again)}).status_code == 401


def test_new_code_replaces_the_old_one(app):
    first = _code(app)
    second = _code(app)
    client = app.test_client()
    assert client.post("/setup/", data={"code": first, "csrf_token": _token(client)}).status_code == 401
    assert client.post("/setup/", data={"code": second, "csrf_token": _token(client)}).status_code == 302


def test_code_attempts_are_rate_limited_per_ip(app):
    code = _code(app)
    client = app.test_client()
    token = _token(client)
    limit = app.config["LOGIN_MAX_ATTEMPTS"]
    for _ in range(limit):
        assert client.post("/setup/", data={"code": "AAAA-BBBB-CCCC", "csrf_token": token}).status_code == 401
    assert client.post("/setup/", data={"code": code, "csrf_token": token}).status_code == 429


def test_redis_outage_fails_closed(app):
    _code(app)
    client = app.test_client()
    token = _token(client)

    class Broken:
        def pipeline(self):
            raise ConnectionError("redis down")

        def ping(self):
            raise ConnectionError("redis down")

    app.extensions["hub_redis"] = Broken()
    assert client.post("/setup/", data={"code": "AAAA-BBBB-CCCC", "csrf_token": token}).status_code == 503


def test_csrf_is_enforced(app):
    _code(app)
    assert app.test_client().post("/setup/", data={"code": "AAAA-BBBB-CCCC"}).status_code == 400


# ── admin step ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize("overrides,field,code", [
    ({"password": "short", "confirm_password": "short"}, "password", "password_too_short"),
    ({"password": "aaaaaaaaaaaaaaa", "confirm_password": "aaaaaaaaaaaaaaa"}, "password", "password_too_simple"),
    ({"password": ""}, "password", "required"),
    ({"confirm_password": GOOD_PASSWORD + "x"}, "confirm_password", "passwords_differ"),
    ({"email": "not-an-email"}, "email", "invalid_email"),
    ({"email": ""}, "email", "required"),
    ({"display_name": ""}, "display_name", "required"),
    ({"display_name": "x" * 121}, "display_name", "too_long"),
])
def test_admin_validation_errors(app, overrides, field, code):
    from flask import template_rendered

    seen: list[dict] = []

    def record(sender, template, context, **extra):
        seen.append(context)

    client = _past_code(app)
    template_rendered.connect(record, app)
    try:
        resp = _admin_form(client, **overrides)
    finally:
        template_rendered.disconnect(record, app)
    assert resp.status_code == 422
    ctx = seen[-1]
    assert ctx["step"] == 2 and ctx["errors"][field] == code
    assert "setup_admin" not in _session(client)


def test_session_never_holds_the_password_in_clear(app):
    client = _past_admin(app)
    sess = _session(client)
    raw = json.dumps(sess)
    assert GOOD_PASSWORD not in raw and "pbkdf2" not in raw and "scrypt" not in raw
    assert "owner@example.com" not in raw  # the whole pending admin is encrypted
    with app.test_request_context():
        data = json.loads(crypto.decrypt(sess["setup_admin"]))
    assert set(data) == {"email", "display_name", "password_hash"}
    assert data["email"] == "owner@example.com" and data["password_hash"] != GOOD_PASSWORD


def test_going_back_prefills_values_but_not_the_password(app, rendered):
    client = _past_admin(app)
    html = client.get("/setup/admin").get_data(as_text=True)
    assert "owner@example.com" in html and "Owner" in html
    assert GOOD_PASSWORD not in html


# ── security step and finish ────────────────────────────────────────────────
def test_security_step_shows_checks_without_secret_values(app, monkeypatch):
    monkeypatch.setitem(app.config, "APP_ENCRYPTION_KEY", crypto.generate_key())
    monkeypatch.setitem(app.config, "REDIS_URL", "redis://:sup3r-redis-pass@redis:6379/0")
    client = _past_admin(app)
    resp = client.get("/setup/security")
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200
    for secret in (app.config["SECRET_KEY"], app.config["APP_ENCRYPTION_KEY"], "sup3r-redis-pass", GOOD_PASSWORD):
        assert secret not in html
    assert "owner@example.com" in html
    welcome = app.test_client().get("/setup/").get_data(as_text=True)
    assert "sup3r-redis-pass" not in welcome and app.config["SECRET_KEY"] not in welcome


def test_finish_creates_one_admin_and_hands_over_to_mfa(app):
    client = _past_admin(app)
    resp = client.post("/setup/finish", data={"csrf_token": _token(client, "/setup/security")})
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/login/mfa")
    with app.app_context():
        users = db.session.scalars(db.select(User)).all()
        assert len(users) == 1
        user = users[0]
        assert user.email == "owner@example.com" and user.display_name == "Owner"
        assert user.role_names == {"admin"} and not user.must_change_password and user.mfa_secret_enc is None
        actions = {e.action: e for e in db.session.scalars(db.select(AuditEvent))}
        assert actions["user.created"].details == {"role": "admin", "via": "setup_wizard"}
        assert actions["user.created"].actor_label == "setup" and "setup.completed" in actions
        uid = user.id
    sess = _session(client)
    assert sess["pre_uid"] == uid and "setup_admin" not in sess and "setup_at" not in sess
    # TOTP enrolment page is next, and the wizard is closed.
    assert client.get("/login/mfa").status_code == 200
    assert client.get("/setup/").status_code == 404


def test_finish_after_someone_else_finished_creates_nothing(app):
    first = _past_admin(app)
    second = _past_admin(app)
    token_first = _token(first, "/setup/security")
    token_second = _token(second, "/setup/security")
    assert first.post("/setup/finish", data={"csrf_token": token_first}).status_code == 302
    assert second.post("/setup/finish", data={"csrf_token": token_second}).status_code == 404
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count()).select_from(User)) == 1


def test_race_inside_the_lock_is_refused(app, monkeypatch):
    """A user created between the gate and the advisory lock is still seen by the re-check."""
    client = _past_admin(app)
    token = _token(client, "/setup/security")
    calls = {"n": 0}

    def flaky():  # the gate sees no users, the re-check under the lock sees one
        calls["n"] += 1
        return calls["n"] > 1

    monkeypatch.setattr(setup_mod, "users_exist", flaky)
    assert client.post("/setup/finish", data={"csrf_token": token}).status_code == 404
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count()).select_from(User)) == 0


def test_blocking_check_stops_finish(app, monkeypatch, rendered):
    client = _past_admin(app)
    token = _token(client, "/setup/security")
    # Redis demands a password (probe fixture says "required") but the app has none configured.
    monkeypatch.setitem(app.config, "REDIS_URL", "redis://redis:6379/0")
    resp = client.post("/setup/finish", data={"csrf_token": token})
    assert resp.status_code == 409 and "setup/security.html" in rendered
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count()).select_from(User)) == 0


# ── checks ──────────────────────────────────────────────────────────────────
def _checks(app) -> dict[str, dict]:
    with app.test_request_context():
        return {c["key"]: c for c in setup_mod.run_checks()}


def test_check_keys_and_shape(app):
    checks = _checks(app)
    assert list(checks) == ["database", "migrations", "redis", "redis_auth", "secret_key", "encryption_key",
                            "cookie_secure", "public_url", "bootstrap_password", "debug"]
    for c in checks.values():
        assert c["state"] in {"ok", "warning", "error", "info"}
        assert c["detail"].startswith(f"setup.check.{c['key']}.")
    assert checks["database"]["state"] == "ok" and checks["migrations"]["state"] == "ok"
    assert checks["redis"]["state"] == "ok" and checks["secret_key"]["state"] == "ok"


@pytest.mark.parametrize("probe,url,env,state,detail", [
    ("required", "redis://:pw@redis:6379/0", "production", "ok", "required"),
    ("required", "redis://redis:6379/0", "production", "error", "credentials_missing"),
    ("open", "redis://redis:6379/0", "development", "info", "open_dev"),
    ("open", "redis://redis:6379/0", "production", "warning", "open_production"),
    ("unreachable", "redis://redis:6379/0", "production", "warning", "unknown"),
])
def test_redis_auth_combines_probe_and_configured_credentials(app, monkeypatch, probe, url, env, state, detail):
    monkeypatch.setattr(setup_mod, "_probe_redis_auth", lambda u: probe)
    monkeypatch.setitem(app.config, "REDIS_URL", url)
    monkeypatch.setitem(app.config, "APP_ENV", env)
    check = _checks(app)["redis_auth"]
    assert check == {"key": "redis_auth", "state": state, "detail": f"setup.check.redis_auth.{detail}"}


def test_redis_probe_detects_noauth_and_strips_credentials(monkeypatch):
    import redis
    from redis.exceptions import AuthenticationError

    urls: list[str] = []

    def fake_client(behaviour):
        class Fake:
            def ping(self):
                if behaviour == "noauth":
                    raise AuthenticationError("NOAUTH Authentication required.")
                if behaviour == "down":
                    raise redis.exceptions.ConnectionError("refused")
                return True

            def close(self):
                pass

        def from_url(url, **kw):
            urls.append(url)
            assert kw["socket_timeout"] <= 2 and kw["socket_connect_timeout"] <= 2
            return Fake()

        return from_url

    monkeypatch.setattr(redis.Redis, "from_url", fake_client("noauth"))
    probe = REAL_PROBE
    assert probe("redis://user:hunter2-secret@redis:6380/2") == "required"
    assert urls[-1] == "redis://redis:6380/2" and "hunter2" not in urls[-1]
    monkeypatch.setattr(redis.Redis, "from_url", fake_client("open"))
    assert probe("redis://redis:6379/0") == "open"
    monkeypatch.setattr(redis.Redis, "from_url", fake_client("down"))
    assert probe("redis://redis:6379/0") == "unreachable"
    assert probe("unix:///tmp/redis.sock") == "unreachable"


@pytest.mark.parametrize("key,env,testing,state", [
    ("change-me", "production", False, "error"),
    ("x" * 40, "production", False, "error"),
    ("changeme-but-long-enough-0123456789abcdef", "development", False, "warning"),
    ("test-secret-key-0123456789abcdef0123456789", "production", False, "error"),
    ("test-secret-key-0123456789abcdef0123456789", "testing", True, "ok"),
    ("Zq8v3Lk1-pW9dXr2Tn6Ys0bH4mQe7GcJ_uAfV5oNi", "production", False, "ok"),
])
def test_secret_key_check(app, monkeypatch, key, env, testing, state):
    monkeypatch.setitem(app.config, "SECRET_KEY", key)
    monkeypatch.setitem(app.config, "APP_ENV", env)
    monkeypatch.setitem(app.config, "TESTING", testing)
    check = _checks(app)["secret_key"]
    assert check["state"] == state
    assert key not in json.dumps(check)


def test_config_checks(app, monkeypatch):
    monkeypatch.setitem(app.config, "APP_ENV", "production")
    monkeypatch.setitem(app.config, "APP_ENCRYPTION_KEY", "")
    monkeypatch.setitem(app.config, "SESSION_COOKIE_SECURE", False)
    monkeypatch.setitem(app.config, "PUBLIC_BASE_URL", "")
    monkeypatch.setitem(app.config, "BOOTSTRAP_PASSWORD", "panel-pass-123")
    monkeypatch.setitem(app.config, "DEBUG", True)
    checks = _checks(app)
    assert checks["encryption_key"]["detail"] == "setup.check.encryption_key.missing"
    assert checks["cookie_secure"] == {"key": "cookie_secure", "state": "warning",
                                       "detail": "setup.check.cookie_secure.insecure_production"}
    assert checks["public_url"]["state"] == "warning"
    assert checks["bootstrap_password"]["detail"] == "setup.check.bootstrap_password.set"
    assert checks["debug"]["detail"] == "setup.check.debug.enabled"
    assert "panel-pass-123" not in json.dumps(checks)


# ── CLI ─────────────────────────────────────────────────────────────────────
def test_cli_code_prints_a_code_and_refuses_once_a_user_exists(app):
    runner = app.test_cli_runner()
    result = runner.invoke(args=["setup", "code"])
    assert result.exit_code == 0, result.output
    code = re.search(r"Setup code: (\S+)", result.output).group(1)
    client = app.test_client()
    assert client.post("/setup/", data={"code": code, "csrf_token": _token(client)}).status_code == 302
    make_user(app, "someone@example.com")
    result = runner.invoke(args=["setup", "code"])
    assert result.exit_code != 0 and "already exists" in result.output


# ── scripts/setup_env.py ────────────────────────────────────────────────────
EXAMPLE = """# comment
FLASK_SECRET_KEY=
APP_ENCRYPTION_KEY=
FLASK_ENV=
FLASK_DEBUG=
PANEL_PASSWORD=
POSTGRES_PASSWORD=
REDIS_PASSWORD=
WEB_PORT=5000
"""


def _run_script(tmp_path: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 - fixed interpreter and script path
        [sys.executable, str(ROOT / "scripts" / "setup_env.py"), "--env-file", str(tmp_path / ".env"),
         "--example", str(tmp_path / ".env.example"), *args],
        capture_output=True, text=True, check=False, cwd=tmp_path)


def _parse(path: Path) -> dict[str, str]:
    out = {}
    for line in path.read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            out[key] = value
    return out


def test_setup_env_creates_production_env(tmp_path):
    from cryptography.fernet import Fernet

    (tmp_path / ".env.example").write_text(EXAMPLE)
    result = _run_script(tmp_path)
    assert result.returncode == 0, result.stderr
    env_path = tmp_path / ".env"
    assert stat.S_IMODE(env_path.stat().st_mode) == 0o600
    values = _parse(env_path)
    assert len(values["FLASK_SECRET_KEY"]) >= 48
    Fernet(values["APP_ENCRYPTION_KEY"].encode())  # valid Fernet key
    assert values["POSTGRES_PASSWORD"] and values["REDIS_PASSWORD"]
    assert values["FLASK_ENV"] == "production" and values["FLASK_DEBUG"] == "0"
    assert values["PANEL_PASSWORD"] == "" and values["WEB_PORT"] == "5000"
    for key in ("FLASK_SECRET_KEY", "APP_ENCRYPTION_KEY", "POSTGRES_PASSWORD", "REDIS_PASSWORD"):
        assert values[key] not in result.stdout + result.stderr
    assert "FLASK_SECRET_KEY" in result.stdout


def test_setup_env_keeps_existing_values_and_dev_leaves_redis_empty(tmp_path):
    (tmp_path / ".env.example").write_text(EXAMPLE)
    (tmp_path / ".env").write_text("FLASK_SECRET_KEY=keep-this-existing-key\nPOSTGRES_PASSWORD=\nCUSTOM=1\n")
    result = _run_script(tmp_path, "--profile", "dev")
    assert result.returncode == 0, result.stderr
    values = _parse(tmp_path / ".env")
    assert values["FLASK_SECRET_KEY"] == "keep-this-existing-key"
    assert values["POSTGRES_PASSWORD"] and values["APP_ENCRYPTION_KEY"]
    assert values["REDIS_PASSWORD"] == "" and values["CUSTOM"] == "1"
    assert "keep-this-existing-key" not in result.stdout
    assert stat.S_IMODE((tmp_path / ".env").stat().st_mode) == 0o600


def test_setup_env_dry_run_writes_nothing_and_force_key_rotates(tmp_path):
    (tmp_path / ".env.example").write_text(EXAMPLE)
    assert _run_script(tmp_path, "--dry-run").returncode == 0
    assert not (tmp_path / ".env").exists()
    (tmp_path / ".env").write_text("FLASK_SECRET_KEY=old-key-value\n")
    result = _run_script(tmp_path, "--force-key", "FLASK_SECRET_KEY")
    assert result.returncode == 0
    assert _parse(tmp_path / ".env")["FLASK_SECRET_KEY"] != "old-key-value"
    assert "signs everyone out" in result.stderr and "old-key-value" not in result.stdout + result.stderr


def test_setup_env_refuses_a_symlink(tmp_path):
    (tmp_path / ".env.example").write_text(EXAMPLE)
    target = tmp_path / "elsewhere"
    target.write_text("")
    (tmp_path / ".env").symlink_to(target)
    result = _run_script(tmp_path)
    assert result.returncode != 0 and "symlink" in result.stderr
    assert target.read_text() == ""
