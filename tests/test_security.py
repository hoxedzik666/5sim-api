"""CSRF, same-origin, headers, RBAC, removed legacy routes, health endpoints."""
import pytest

from tests.conftest import csrf_token, make_user

INTEGRATION = {"name": "X", "provider": "generic_rest", "base_url": "https://x.example"}


def test_csrf_token_required_for_forms_and_api(app, admin):
    assert admin.client.post("/integrations/new", data=INTEGRATION).status_code == 400
    resp = admin.client.post("/api/v1/integrations", json=INTEGRATION)
    assert resp.status_code == 400 and resp.get_json()["error"]["code"] == "csrf_failed"
    assert admin.post("/api/v1/integrations", json=INTEGRATION).status_code == 201


def test_cross_origin_post_is_rejected(app, admin):
    resp = admin.post("/api/v1/integrations", json=INTEGRATION, headers={"Origin": "https://evil.example"})
    assert resp.status_code == 403
    # Its own code, distinct from RBAC's "forbidden" (test_rbac_viewer_is_read_only): this is
    # a missing/mismatched Origin/Referer, not a permission problem.
    assert resp.get_json()["error"]["code"] == "origin_required"
    login_client = app.test_client()
    token = csrf_token(login_client)
    resp = login_client.post("/login", data={"email": "a@b.c", "password": "x", "csrf_token": token},
                             headers={"Referer": "https://evil.example/form"})
    assert resp.status_code == 403


def test_security_headers(app):
    make_user(app, "a@example.com")  # with no users /login redirects to /setup/ and sets no cookie
    resp = app.test_client().get("/login")
    h = resp.headers
    assert "script-src 'self'" in h["Content-Security-Policy"] and "unsafe-inline" not in h["Content-Security-Policy"]
    assert h["X-Frame-Options"] == "DENY" and h["X-Content-Type-Options"] == "nosniff"
    assert h["Cache-Control"] == "no-store"
    assert "Server" not in h
    cookie = resp.headers.get("Set-Cookie", "")
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie


def test_no_inline_scripts_or_styles_in_templates():
    import pathlib

    for path in pathlib.Path("app/templates").rglob("*.html"):
        html = path.read_text()
        assert "<script>" not in html and " style=" not in html and "onclick=" not in html, path


@pytest.mark.parametrize("path,method", [
    ("/api/run", "post"), ("/sell", "get"), ("/sell/abc", "get"), ("/api/sell/abc/code", "post"),
    ("/api/accounts", "get"), ("/api/accounts/manual-login", "post"), ("/api/accounts/1/session", "get"),
    ("/api/import", "post"), ("/dashboard", "get"), ("/api/jobs/1/stream", "get"), ("/api/balance", "get"),
])
def test_legacy_generator_routes_are_gone(app, admin, path, method):
    resp = admin._send(method, path) if method != "get" else admin.get(path)
    assert resp.status_code in (404, 405), path


def test_rbac_viewer_is_read_only(app, viewer):
    assert viewer.get("/integrations/").status_code == 200
    assert viewer.get("/integrations/new").status_code == 403
    resp = viewer.post("/api/v1/integrations", json=INTEGRATION)
    assert resp.status_code == 403 and resp.get_json()["error"]["code"] == "forbidden"
    assert viewer.get("/admin/users/").status_code == 403
    assert viewer.get("/settings/").status_code == 403
    assert viewer.post("/jobs/run", data={"type": "integration.test", "target_id": "1"}).status_code == 403
    assert "/integrations/new" not in viewer.get("/integrations/").get_data(as_text=True)


def test_rbac_operator_cannot_manage_users_or_settings(app, operator):
    assert operator.post("/api/v1/integrations", json=INTEGRATION).status_code == 201
    assert operator.get("/admin/users/").status_code == 403
    assert operator.post("/api/v1/users", json={"email": "z@example.com", "role": "admin"}).status_code == 403
    assert operator.get("/settings/").status_code == 403
    assert "/admin/users/" not in operator.get("/").get_data(as_text=True)


def test_api_requires_login(app):
    resp = app.test_client().get("/api/v1/integrations")
    assert resp.status_code == 401 and resp.get_json()["error"]["code"] == "unauthorized"


def test_health_endpoints(app):
    client = app.test_client()
    assert client.get("/healthz").get_json() == {"status": "ok"}
    ready = client.get("/readyz")
    assert ready.status_code == 200 and ready.get_json()["checks"] == {"database": "ok", "redis": "ok"}


def test_last_admin_cannot_be_demoted_or_disable_self(app, admin):
    resp = admin.patch("/api/v1/users/1", json={"role": "viewer"})
    assert resp.status_code == 409 and resp.get_json()["error"]["code"] == "last_admin"
    make_user(app, "second@example.com", "admin")
    resp = admin.patch("/api/v1/users/1", json={"is_active": False})
    assert resp.status_code == 409 and resp.get_json()["error"]["code"] == "self_deactivation"


def test_admin_creates_user_with_one_time_password(app, admin):
    resp = admin.post("/api/v1/users", json={"email": "New@Example.com", "role": "viewer"})
    assert resp.status_code == 201
    body = resp.get_json()
    assert body["email"] == "new@example.com" and body["must_change_password"] and len(body["temporary_password"]) >= 16
    listing = admin.get("/api/v1/users").get_json()
    assert body["temporary_password"] not in str(listing)
    assert admin.post("/api/v1/users", json={"email": "new@example.com", "role": "viewer"}).status_code == 422
