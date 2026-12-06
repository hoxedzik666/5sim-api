"""Warehouse rebuild: re-showing a link, stock filtering and detail data, 403 copy, settings page.

Security invariants verified here:
- the raw link token is never in a list, an audit detail or a page unless the audited reveal ran;
- a stock detail page or API response carries at most the last 4 digits of a phone number, and
  never a session string, a 2FA password or PGP material;
- a role-denied action answers 403 (hiding the button is never the only control).
"""
from __future__ import annotations

import json

from app.extensions import db
from app.models import DeliveryLink, Product, StockItem
from tests.test_delivery import (
    KEY_MARKER,
    PASSWORD,
    add_stock,
    audit_actions,
    get_link,
    make_product,
    new_link,
)

FORBIDDEN_PL = ("Brak dostępu", "Twoja rola nie pozwala na tę akcję. Poproś administratora, jeśli jej potrzebujesz.")


def set_token_enc(app, link_id: int, value: str) -> None:
    with app.app_context():
        db.session.execute(db.update(DeliveryLink).where(DeliveryLink.id == link_id).values(token_enc=value))
        db.session.commit()


# ── 1. Re-showing a delivery link ────────────────────────────────────────────
def test_link_reveal_returns_the_same_url_and_is_audited(app, admin):
    product = make_product(app)
    add_stock(app, product)
    link_id, token = new_link(admin, product)

    resp = admin.post(f"/api/v1/links/{link_id}/reveal")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["url"].endswith(f"/d/{token}")        # the same token: nothing was rotated
    assert resp.headers["Cache-Control"] == "no-store"

    [event] = audit_actions(app, "link.revealed")
    assert event.target_type == "delivery_link" and event.target_id == str(link_id)
    assert event.actor_label == "admin@example.com"
    assert token not in json.dumps(event.details)

    # The token still never shows up anywhere else.
    for path in ("/links/", f"/links/{link_id}", "/api/v1/links", f"/api/v1/links/{link_id}", "/audit/"):
        assert token not in admin.get(path).get_data(as_text=True), path


def test_link_reveal_page_shows_the_url(app, admin, rendered):
    product = make_product(app)
    add_stock(app, product)
    link_id, token = new_link(admin, product)
    rendered.clear()

    resp = admin.post(f"/links/{link_id}/reveal")
    assert resp.status_code == 200
    assert rendered == ["delivery/link_detail.html"]
    assert token in resp.get_data(as_text=True)
    assert len(audit_actions(app, "link.revealed")) == 1


def test_link_reveal_is_denied_for_operator_and_viewer(app, admin, operator, viewer):
    product = make_product(app)
    add_stock(app, product)
    link_id, token = new_link(admin, product)

    for session in (operator, viewer):
        page = session.post(f"/links/{link_id}/reveal")
        assert page.status_code == 403
        assert token not in page.get_data(as_text=True)
        api = session.post(f"/api/v1/links/{link_id}/reveal")
        assert api.status_code == 403 and api.get_json()["error"]["code"] == "forbidden"
    assert audit_actions(app, "link.revealed") == []


def test_link_created_before_the_migration_cannot_be_reshown(app, admin):
    """A row with an empty `token_enc` (pre-0006 or already wiped) reports 410 instead of crashing."""
    product = make_product(app)
    add_stock(app, product)
    link_id, _ = new_link(admin, product)
    set_token_enc(app, link_id, "")

    api = admin.post(f"/api/v1/links/{link_id}/reveal")
    assert api.status_code == 410 and api.get_json()["error"]["code"] == "token_not_stored"
    page = admin.post(f"/links/{link_id}/reveal")
    assert page.status_code == 410
    assert audit_actions(app, "link.revealed") == []
    assert admin.get(f"/api/v1/links/{link_id}").get_json()["token_recoverable"] is False


def test_token_is_stored_encrypted_and_wiped_when_the_link_dies(app, admin):
    product = make_product(app)
    add_stock(app, product, 2)
    live_id, live_token = new_link(admin, product)
    dead_id, dead_token = new_link(admin, product)

    link = get_link(app, live_id)
    assert link.token_enc and live_token not in link.token_enc   # Fernet, not plaintext
    assert admin.get(f"/api/v1/links/{live_id}").get_json()["token_recoverable"] is True

    assert admin.post(f"/api/v1/links/{dead_id}/revoke").status_code == 200
    assert get_link(app, dead_id).token_enc == ""
    with app.app_context():
        dump = json.dumps([r[0] for r in db.session.execute(
            db.text("SELECT row_to_json(t)::text FROM delivery_links t"))])
    assert dead_token not in dump and live_token not in dump


# ── 3. Warehouse data ────────────────────────────────────────────────────────
def _statuses(app, product_id: int) -> dict[str, int]:
    from app.services import delivery

    with app.app_context():
        return delivery.stock_status_counts(product_id)


def test_stock_list_filters_by_status(app, admin):
    product = make_product(app)
    first, second, third = add_stock(app, product, 3)
    assert admin.post(f"/api/v1/stock/{third}/status", json={"status": "disabled"}).status_code == 200
    new_link(admin, product)   # reserves the oldest available item, i.e. `first`
    with app.app_context():
        assert db.session.get(StockItem, first).status == "reserved"
        assert db.session.get(StockItem, second).status == "available"

    def ids(status: str | None) -> set[int]:
        query = "" if status is None else f"?status={status}"
        resp = admin.get(f"/api/v1/stock{query}")
        assert resp.status_code == 200, status
        return {item["id"] for item in resp.get_json()["items"]}

    assert ids(None) == {first, second, third}
    assert ids("all") == {first, second, third}
    assert ids("reserved") == {first}
    assert ids("available") == {second}
    assert ids("disabled") == {third}
    assert ids("delivered") == set()
    assert ids("failed") == set()
    assert ids("not-a-status") == {first, second, third}   # unknown value = no filter

    counts = _statuses(app, product)
    assert counts == {"all": 3, "available": 1, "reserved": 1, "delivered": 0, "disabled": 1, "failed": 0}
    page = admin.get(f"/stock/?product_id={product}&status=reserved")
    assert page.status_code == 200


def test_stock_detail_carries_metadata_without_secrets(app, admin):
    from app.services import delivery

    product_id = make_product(app, kind="telegram_account", name="TG account")
    with app.test_request_context():
        product = db.session.get(Product, product_id)
        item = delivery.add_tg_stock(product, "tg-acc", "+486001112233", "1BQAN_SESSION_FOR_DETAIL",
                                     "2fa-secret", None)
        db.session.commit()
        item_id = item.id

    resp = admin.get(f"/api/v1/stock/{item_id}")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["id"] == item_id and body["status"] == "available"
    assert body["phone_masked"] == "••••2233"
    assert body["source"] == "telegram"
    assert body["secret_present"] is True
    assert body["has_session_file"] is False and body["session_file"] == ""
    assert body["available_for_link"] is True
    assert body["created_at"]

    text = json.dumps(body) + admin.get(f"/stock/{item_id}").get_data(as_text=True)
    for leaked in ("1BQAN_SESSION_FOR_DETAIL", "2fa-secret", "+486001112233", "600111", "6001112233"):
        assert leaked not in text, leaked


def test_stock_detail_never_shows_bundle_secrets(app, admin):
    product = make_product(app)
    [item_id] = add_stock(app, product)
    body = admin.get(f"/api/v1/stock/{item_id}").get_json()
    page = admin.get(f"/stock/{item_id}").get_data(as_text=True)
    assert body["secret_present"] is True and body["available_for_link"] is True
    for leaked in (PASSWORD, KEY_MARKER):
        assert leaked not in json.dumps(body) and leaked not in page


def test_stock_history_comes_from_the_audit_log(app, admin):
    product = make_product(app)
    [item_id] = add_stock(app, product)
    assert admin.post(f"/api/v1/stock/{item_id}/status", json={"status": "disabled"}).status_code == 200

    body = admin.get(f"/api/v1/stock/{item_id}").get_json()
    actions = [row["action"] for row in body["history"]]
    assert actions == ["stock.disabled", "stock.added"]          # newest first
    assert all(row["actor"] for row in body["history"])

    admin.post(f"/stock/{item_id}/reveal")
    actions = [row["action"] for row in admin.get(f"/api/v1/stock/{item_id}").get_json()["history"]]
    assert actions[0] == "stock.revealed"
    assert PASSWORD not in json.dumps(body["history"])


# ── 4. 403 for a role-denied action ──────────────────────────────────────────
def test_role_denied_page_answers_403_with_the_forbidden_copy(app, viewer):
    resp = viewer.get("/projects/new")
    assert resp.status_code == 403
    html = resp.get_data(as_text=True)
    for fragment in FORBIDDEN_PL:
        assert fragment in html, fragment

    viewer.client.set_cookie("lang", "en")
    html = viewer.get("/projects/new").get_data(as_text=True)
    assert "No access" in html and "Your role does not allow this action." in html


def test_role_denied_write_posts_answer_403_not_a_redirect(app, operator, viewer):
    product = make_product(app)
    add_stock(app, product)
    link_id, _ = new_link(operator, product)
    denied = [
        (viewer, "post", "/stock/new"),
        (viewer, "post", f"/links/{link_id}/revoke"),
        (viewer, "post", "/stock/1/reveal"),
        (operator, "post", f"/links/{link_id}/reveal"),
        (viewer, "get", "/settings/integrations"),
    ]
    for session, method, path in denied:
        resp = getattr(session, method)(path)
        assert resp.status_code == 403, (method, path, resp.status_code)
        assert "Location" not in resp.headers, (method, path)


# ── 5. One configuration surface ─────────────────────────────────────────────
def test_integration_settings_page_renders_for_a_permitted_role(app, admin, operator, viewer, rendered):
    from app.models import Integration

    with app.app_context():
        db.session.add(Integration(name="Shop hook", provider="generic_rest", base_url="https://example.com",
                                   auth_type="none"))
        db.session.add(Integration(name="Sales bot", provider="telegram_bot",
                                   base_url="https://api.telegram.org", auth_type="telegram_bot"))
        db.session.commit()

    for session in (admin, operator):
        rendered.clear()
        resp = session.get("/settings/integrations")
        assert resp.status_code == 200
        assert "integrations/settings.html" in rendered
        html = resp.get_data(as_text=True)
        assert "Shop hook" in html and "Sales bot" in html
        for leftover in ("entity.", "field.", "nav.", "action.", "status."):
            assert f">{leftover}" not in html, leftover

    assert viewer.get("/settings/integrations").status_code == 403


def test_integration_settings_page_never_prints_credential_values(app, admin):
    app.config["FIVESIM_API_KEY"] = "fivesim-key-should-not-render"
    app.config["TELEGRAM_API_HASH"] = "telegram-hash-should-not-render"
    try:
        html = admin.get("/settings/integrations").get_data(as_text=True)
    finally:
        app.config["FIVESIM_API_KEY"] = ""
        app.config["TELEGRAM_API_HASH"] = ""
    assert "fivesim-key-should-not-render" not in html
    assert "telegram-hash-should-not-render" not in html
    assert app.config["SESSIONS_DIR"] not in html          # no server paths in the browser
    assert "FIVESIM_API_KEY" in html                       # the key name itself is fine


def test_old_integration_and_action_routes_still_work(app, admin):
    for path in ("/integrations/", "/bots/", "/actions/", "/settings/"):
        assert admin.get(path).status_code == 200, path
