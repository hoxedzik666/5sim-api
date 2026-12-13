"""Stage F: API tokens and the machine link endpoint `POST /api/v1/external/links`.

Nothing external is called: links are created against local stock, Redis is fakeredis.
"""
from __future__ import annotations

import json
import logging
import re

import pytest
from sqlalchemy import text

from app.common import logs
from app.extensions import db
from app.models import ApiToken, AuditEvent, DeliveryLink, Product
from app.services import delivery, file_delivery
from tests.test_delivery import add_stock, make_product

ENDPOINT = "/api/v1/external/links"
EVIL = "https://evil.example"


# ── Helpers ──────────────────────────────────────────────────────────────────
def make_token(app, *, enabled: bool = True, scopes: list[str] | None = None, name: str = "shop") -> tuple[int, str]:
    """Create a token directly (bypassing the panel) and return (id, raw)."""
    from app.modules.api_tokens import new_raw_token
    from app.services import delivery

    raw = new_raw_token()
    with app.app_context():
        token = ApiToken(name=name, token_hash=delivery.hash_token(raw), hint="x", enabled=enabled,
                         scopes=["links.create"] if scopes is None else scopes)
        db.session.add(token)
        db.session.commit()
        return token.id, raw


def bearer(raw: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {raw}"}


def post_link(app, raw: str | None, body: dict | None = None, headers: dict | None = None):
    hdrs = dict(headers or {})
    if raw is not None:
        hdrs.update(bearer(raw))
    return app.test_client().post(ENDPOINT, json=body if body is not None else {"product_id": 1}, headers=hdrs)


def created_token(resp) -> str:
    match = re.search(r"dhk_[A-Za-z0-9_-]{20,}", resp.get_data(as_text=True))
    assert match, "the raw token is not on the created page"
    return match.group(0)


# ── Storage ──────────────────────────────────────────────────────────────────
def test_panel_create_shows_token_once_and_stores_only_the_hash(app, admin, rendered, caplog):
    caplog.set_level(logging.DEBUG)
    resp = admin.post("/settings/api-tokens/new", data={"name": "Shop A", "integration_id": "",
                                                        "csrf_token": admin.token})
    assert resp.status_code == 200
    assert "api_tokens/created.html" in rendered
    assert resp.headers["Cache-Control"] == "no-store"
    raw = created_token(resp)
    with app.app_context():
        row = db.session.scalar(db.select(ApiToken))
        assert row.name == "Shop A" and row.enabled and row.scopes == ["links.create"]
        from app.services import delivery
        assert row.token_hash == delivery.hash_token(raw)
        assert row.hint.endswith(raw[-4:]) and raw not in row.hint
        dump = json.dumps([list(r) for r in db.session.execute(text("SELECT * FROM api_tokens"))], default=str)
        assert raw not in dump
        events = db.session.scalars(db.select(AuditEvent).where(AuditEvent.action == "api_token.created")).all()
        assert len(events) == 1
        assert raw not in json.dumps(events[0].details) and row.token_hash not in json.dumps(events[0].details)
        assert events[0].details == {"name": "Shop A", "integration_id": None}
    assert raw not in caplog.text
    # Not shown again on the list page.
    listing = admin.get("/settings/api-tokens")
    assert listing.status_code == 200 and raw not in listing.get_data(as_text=True)
    assert listing.headers["Cache-Control"] == "no-store"


def test_panel_create_validates(app, admin, rendered):
    resp = admin.post("/settings/api-tokens/new", data={"name": "", "integration_id": "999",
                                                        "csrf_token": admin.token})
    assert resp.status_code == 422 and "api_tokens/form.html" in rendered
    resp = admin.post("/settings/api-tokens/new", data={"name": "x", "integration_id": "999",
                                                        "csrf_token": admin.token})
    assert resp.status_code == 422
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(ApiToken.id))) == 0


def test_panel_needs_api_tokens_manage(app, admin, operator):
    token_id, _ = make_token(app)
    assert operator.get("/settings/api-tokens").status_code == 403
    assert operator.get("/settings/api-tokens/new").status_code == 403
    assert operator.post(f"/settings/api-tokens/{token_id}/toggle").status_code == 403
    assert operator.post(f"/settings/api-tokens/{token_id}/delete").status_code == 403
    assert admin.get("/settings/api-tokens").status_code == 200
    assert admin.get("/settings/api-tokens/new").status_code == 200


def test_toggle_and_delete_are_audited(app, admin):
    token_id, raw = make_token(app)
    resp = admin.post(f"/settings/api-tokens/{token_id}/toggle")
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/settings/api-tokens")
    with app.app_context():
        assert db.session.get(ApiToken, token_id).enabled is False
    admin.post(f"/settings/api-tokens/{token_id}/toggle")
    with app.app_context():
        assert db.session.get(ApiToken, token_id).enabled is True
    assert admin.post(f"/settings/api-tokens/{token_id}/delete").status_code == 302
    assert admin.post("/settings/api-tokens/9999/toggle").status_code == 404
    with app.app_context():
        assert db.session.get(ApiToken, token_id) is None
        actions = list(db.session.scalars(db.select(AuditEvent.action).where(AuditEvent.target_type == "api_token")
                                          .order_by(AuditEvent.id)))
        assert actions == ["api_token.disabled", "api_token.enabled", "api_token.deleted"]
    assert post_link(app, raw).status_code == 401  # a deleted token no longer works


# ── Machine endpoint: authentication ─────────────────────────────────────────
def test_bad_tokens_get_the_same_401(app):
    _, disabled = make_token(app, enabled=False, name="off")
    bodies = []
    for headers in ({}, {"Authorization": "Basic Zm9vOmJhcg=="}, {"Authorization": "Bearer "},
                    bearer("not-a-hub-token"), bearer("dhk_" + "a" * 300), bearer("dhk_unknownunknownunknown"),
                    bearer(disabled)):
        resp = app.test_client().post(ENDPOINT, json={"product_id": 1}, headers=headers)
        assert resp.status_code == 401, headers
        assert resp.headers["WWW-Authenticate"] == "Bearer"
        bodies.append(resp.get_json())
    assert all(b == {"error": {"code": "invalid_token", "message": bodies[0]["error"]["message"]}} for b in bodies)


def test_token_without_scope_gets_403(app):
    product_id = make_product(app)
    add_stock(app, product_id)
    _, raw = make_token(app, scopes=[])
    resp = post_link(app, raw, {"product_id": product_id})
    assert resp.status_code == 403 and resp.get_json()["error"]["code"] == "insufficient_scope"
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(DeliveryLink.id))) == 0


# ── Machine endpoint: creating links ─────────────────────────────────────────
def test_valid_token_creates_a_link(app, caplog):
    caplog.set_level(logging.DEBUG)
    product_id = make_product(app)
    add_stock(app, product_id)
    token_id, raw = make_token(app)
    resp = post_link(app, raw, {"product_id": product_id, "note": "order 123", "max_views": 2})
    assert resp.status_code == 201, resp.get_json()
    body = resp.get_json()
    assert set(body) == {"id", "product_id", "status", "expires_at", "max_views", "url"}
    assert body["product_id"] == product_id and body["status"] == "active" and body["max_views"] == 2
    assert "/d/" in body["url"]
    assert raw not in caplog.text
    with app.app_context():
        link = db.session.get(DeliveryLink, body["id"])
        assert link is not None and link.note == "order 123" and link.created_by is None
        created = db.session.scalar(db.select(AuditEvent).where(AuditEvent.action == "link.created"))
        assert created.actor_label == f"api_token:{token_id}" and created.actor_id is None
        assert db.session.get(ApiToken, token_id).last_used_at is not None
        details = json.dumps([e.details for e in db.session.scalars(db.select(AuditEvent))])
        assert raw not in details


def test_session_cookie_is_ignored(app, admin):
    """A logged-in browser hitting the external endpoint is still judged by its bearer token only."""
    product_id = make_product(app)
    add_stock(app, product_id)
    resp = admin.client.post(ENDPOINT, json={"product_id": product_id})
    assert resp.status_code == 401
    token_id, raw = make_token(app)
    resp = admin.client.post(ENDPOINT, json={"product_id": product_id}, headers=bearer(raw))
    assert resp.status_code == 201
    with app.app_context():
        event = db.session.scalar(db.select(AuditEvent).where(AuditEvent.action == "link.created"))
        assert event.actor_id is None and event.actor_label == f"api_token:{token_id}"


def test_unknown_product_and_bad_body_are_422(app):
    _, raw = make_token(app)
    resp = post_link(app, raw, {"product_id": 999})
    assert resp.status_code == 422 and resp.get_json()["error"]["fields"] == {"product_id": "not_found"}
    resp = app.test_client().post(ENDPOINT, data="not json", headers={**bearer(raw), "Content-Type": "text/plain"})
    assert resp.status_code == 422


def test_exhausted_pool_is_409_without_a_link(app):
    product_id = make_product(app)
    _, raw = make_token(app)
    resp = post_link(app, raw, {"product_id": product_id})
    assert resp.status_code == 409 and resp.get_json()["error"]["code"] == "out_of_stock"
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(DeliveryLink.id))) == 0


def test_toggle_sets_the_requested_state(app, admin):
    token_id, _ = make_token(app)
    for _ in range(2):  # a double click on "Disable" leaves the token disabled
        assert admin.post(f"/settings/api-tokens/{token_id}/toggle?enabled=0").status_code == 302
    with app.app_context():
        assert db.session.get(ApiToken, token_id).enabled is False
        assert db.session.scalar(db.select(db.func.count(AuditEvent.id))
                                 .where(AuditEvent.action == "api_token.disabled")) == 1


def test_list_buttons_send_the_target_state(app, admin):
    make_token(app, name="on")
    make_token(app, enabled=False, name="off")
    html = admin.get("/settings/api-tokens").get_data(as_text=True)
    assert "toggle?enabled=0" in html and "toggle?enabled=1" in html


# ── Machine endpoint: idempotency ────────────────────────────────────────────
def test_idempotency_key_returns_the_same_link(app):
    product_id = make_product(app)
    add_stock(app, product_id)
    add_stock(app, product_id)
    _, raw = make_token(app)
    first = post_link(app, raw, {"product_id": product_id}, {"Idempotency-Key": "order-123"})
    again = post_link(app, raw, {"product_id": product_id}, {"Idempotency-Key": "order-123"})
    assert first.status_code == 201 and again.status_code == 200
    assert again.headers["Idempotent-Replayed"] == "true"
    assert again.get_json() == first.get_json()
    other = post_link(app, raw, {"product_id": product_id}, {"Idempotency-Key": "order-124"})
    assert other.status_code == 201 and other.get_json()["id"] != first.get_json()["id"]
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(DeliveryLink.id))) == 2  # one pool item left untouched


def test_file_idempotency_key_is_bound_to_recipient_key_digest(app, monkeypatch):
    product_id = make_product(app, kind="file", bundle_mode="shared")
    with app.test_request_context():
        product = db.session.get(Product, product_id)
        delivery.add_file_stock(product, "release", file_delivery.stock_payload(b"release", "release.bin"))
        db.session.commit()
    monkeypatch.setattr(file_delivery, "validate_recipient_public_key", lambda key: key)
    monkeypatch.setattr(file_delivery, "encrypt_for_recipient",
                        lambda data, key: (b"pgp:" + key.encode() + data, "test-passphrase"))
    _, raw = make_token(app)
    headers = {"Idempotency-Key": "paid-order-file-1"}
    first = post_link(app, raw, {"product_id": product_id, "recipient_public_key": "buyer-one"}, headers)
    replay = post_link(app, raw, {"product_id": product_id, "recipient_public_key": "buyer-one"}, headers)
    mismatch = post_link(app, raw, {"product_id": product_id, "recipient_public_key": "buyer-two"}, headers)
    assert first.status_code == 201 and replay.status_code == 200
    assert replay.headers["Idempotent-Replayed"] == "true"
    assert mismatch.status_code == 409 and mismatch.get_json()["error"]["code"] == "idempotency_conflict"
    assert replay.get_json() == first.get_json()
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(DeliveryLink.id))) == 1


def test_idempotency_key_is_per_token_and_released_on_failure(app):
    product_id = make_product(app)
    _, raw = make_token(app)
    _, other = make_token(app, name="other")
    assert post_link(app, raw, {"product_id": product_id}, {"Idempotency-Key": "k1"}).status_code == 409
    add_stock(app, product_id)  # the failed attempt did not keep the key: a retry now succeeds
    assert post_link(app, raw, {"product_id": product_id}, {"Idempotency-Key": "k1"}).status_code == 201
    add_stock(app, product_id)
    assert post_link(app, other, {"product_id": product_id}, {"Idempotency-Key": "k1"}).status_code == 201


def test_idempotency_key_in_progress_and_invalid(app):
    product_id = make_product(app, bundle_mode="shared")
    add_stock(app, product_id)
    token_id, raw = make_token(app)
    app.extensions["hub_redis"].set(f"apitok:idem:{token_id}:busy", "pending")
    resp = post_link(app, raw, {"product_id": product_id}, {"Idempotency-Key": "busy"})
    assert resp.status_code == 409 and resp.get_json()["error"]["code"] == "idempotency_in_progress"
    resp = post_link(app, raw, {"product_id": product_id}, {"Idempotency-Key": "bad key!"})
    assert resp.status_code == 400 and resp.get_json()["error"]["code"] == "invalid_idempotency_key"


# ── Machine endpoint: rate limits ────────────────────────────────────────────
def test_per_ip_limit_counts_failures_only(app, monkeypatch):
    product_id = make_product(app, bundle_mode="shared")
    add_stock(app, product_id)
    monkeypatch.setitem(app.config, "API_TOKEN_IP_MAX_FAILURES", 2)
    _, raw = make_token(app)
    for _ in range(3):  # valid calls from the same IP do not count towards the failure limit
        assert post_link(app, raw, {"product_id": product_id}).status_code == 201
    for _ in range(2):
        assert post_link(app, None).status_code == 401
    resp = post_link(app, None)
    assert resp.status_code == 429 and resp.get_json()["error"]["code"] == "rate_limited"
    # Garbage from a shared proxy address does not lock out the shop that holds a valid token.
    assert post_link(app, raw, {"product_id": product_id}).status_code == 201


def test_per_token_rate_limit(app, monkeypatch):
    product_id = make_product(app, bundle_mode="shared")
    add_stock(app, product_id)
    monkeypatch.setitem(app.config, "API_TOKEN_MAX_REQUESTS", 2)
    _, raw = make_token(app)
    _, other = make_token(app, name="other")
    for _ in range(2):
        assert post_link(app, raw, {"product_id": product_id}).status_code == 201
    assert post_link(app, raw, {"product_id": product_id}).status_code == 429
    assert post_link(app, other, {"product_id": product_id}).status_code == 201  # counted per token


class _BrokenRedis:
    def pipeline(self):
        raise ConnectionError("redis down")


def test_limiter_down_fails_closed(app):
    _, raw = make_token(app)
    app.extensions["hub_redis"] = _BrokenRedis()
    resp = post_link(app, raw)
    assert resp.status_code == 503 and resp.get_json()["error"]["code"] == "limiter_unavailable"


# ── Machine endpoint: CSRF and same-origin exemption ─────────────────────────
def test_external_endpoint_needs_no_csrf_and_no_origin(app, monkeypatch, admin):
    product_id = make_product(app, bundle_mode="shared")
    add_stock(app, product_id)
    _, raw = make_token(app)
    # Cross-origin is not rejected on the bearer endpoint (no CSRF token is sent either)...
    assert post_link(app, raw, {"product_id": product_id}, {"Origin": EVIL}).status_code == 201
    # ...while the cookie-authenticated session endpoint still rejects it.
    resp = admin.post("/api/v1/links", json={"product_id": product_id}, headers={"Origin": EVIL})
    assert resp.status_code == 403 and resp.get_json()["error"]["code"] == "origin_required"
    # Outside testing mode a missing Origin/Referer is rejected everywhere else, but not here.
    monkeypatch.setattr(app, "testing", False)
    assert post_link(app, raw, {"product_id": product_id}).status_code == 201
    resp = admin.post("/api/v1/links", json={"product_id": product_id})
    assert resp.status_code == 403 and resp.get_json()["error"]["code"] == "origin_required"


def test_csrf_still_applies_to_the_session_link_api(app, admin):
    product_id = make_product(app, bundle_mode="shared")
    add_stock(app, product_id)
    resp = admin.client.post("/api/v1/links", json={"product_id": product_id})  # no X-CSRFToken
    assert resp.status_code == 400 and resp.get_json()["error"]["code"] == "csrf_failed"


# ── Logs and migration ───────────────────────────────────────────────────────
def test_redact_masks_bearer_tokens():
    from app.modules.api_tokens import new_raw_token

    raw = new_raw_token()
    for line in (f"Authorization: Bearer {raw}", f"header Bearer {raw} sent", f'{{"authorization": "Bearer {raw}"}}'):
        assert raw not in logs.redact(line), line
        assert "<redacted>" in logs.redact(line)


def test_migration_0009_round_trip(app):
    from flask_migrate import downgrade, upgrade

    def migrate(run, **kwargs):
        db.session.remove()  # no open transaction may block the DDL of the migration
        run(**kwargs)

    def has_table() -> bool:
        return db.inspect(db.engine).has_table("api_tokens")

    with app.app_context():
        assert has_table()
        migrate(downgrade, revision="0008")
        assert not has_table()
        migrate(upgrade)
        assert has_table()
        db.session.execute(text("INSERT INTO api_tokens (name, token_hash) VALUES ('raw', :h)"), {"h": "0" * 64})
        row = db.session.execute(text("SELECT hint, scopes, enabled FROM api_tokens")).one()
        assert row.hint == "" and row.scopes == ["links.create"] and row.enabled is True
        db.session.rollback()


@pytest.mark.parametrize("perm_role,expected", [("admin", True), ("operator", False), ("viewer", False)])
def test_permission_is_admin_only(perm_role, expected):
    from app.common.auth import ROLE_PERMISSIONS

    assert ("api_tokens.manage" in ROLE_PERMISSIONS[perm_role]) is expected
