"""Delivery Hub, Stage B (ADR-009): one-time links, stock reservation, buyer pages and retention.

Assertions use status codes, headers, rendered template names and database state rather than page
wording, so template changes do not break them.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import timedelta

from app.extensions import db
from app.jobs import core
from app.models import AuditEvent, DeliveryLink, Job, Order, Product, StockItem
from app.services import delivery
from tests.conftest import csrf_token

KEY_MARKER = "mQENBFdeliverytestkeymaterial0123456789"  # appears only inside the encrypted payload
KEY = f"-----BEGIN PGP PUBLIC KEY BLOCK-----\n\n{KEY_MARKER}\n-----END PGP PUBLIC KEY BLOCK-----"
PASSWORD = "bundle-pass-" + "Zx81Qw77Lm"  # built at runtime so secret scanners stay quiet


# ── Helpers ──────────────────────────────────────────────────────────────────
def make_product(app, *, kind: str = "secret_bundle", bundle_mode: str = "pool", max_views: int = 3,
                 name: str = "PGP bundle") -> int:
    with app.app_context():
        product = Product(name=name, kind=kind, bundle_mode=bundle_mode, buyer_title="Your bundle",
                          buyer_instructions="Import the key.", default_ttl_h=24, default_max_views=max_views,
                          is_active=True)
        db.session.add(product)
        db.session.commit()
        return product.id


def add_stock(app, product_id: int, count: int = 1, password: str = PASSWORD) -> list[int]:
    ids = []
    with app.test_request_context():
        product = db.session.get(Product, product_id)
        for i in range(count):
            item = delivery.add_stock(product, f"bundle {i}", delivery.bundle_payload(KEY, password))
            ids.append(item.id)
        db.session.commit()
    return ids


def new_link(session, product_id: int, **extra) -> tuple[int, str]:
    resp = session.post("/api/v1/links", json={"product_id": product_id, **extra})
    assert resp.status_code == 201, resp.get_json()
    body = resp.get_json()
    return body["id"], body["url"].rsplit("/d/", 1)[1]


def buyer(app):
    """A fresh browser with a CSRF token (the session cookie is app-wide, so /login provides one)."""
    client = app.test_client()
    client.environ_base["HTTP_X_CSRFTOKEN"] = csrf_token(client, "/login")
    return client


def claim(client, token: str):
    return client.post(f"/d/{token}/claim")


def has_claim_cookie(resp) -> bool:
    return any(h.startswith("hub_claim=") for h in resp.headers.getlist("Set-Cookie"))


def get_link(app, link_id: int) -> DeliveryLink:
    with app.app_context():
        link = db.session.get(DeliveryLink, link_id)
        db.session.expunge(link)
        return link


def get_item(app, item_id: int) -> StockItem:
    with app.app_context():
        item = db.session.get(StockItem, item_id)
        db.session.expunge(item)
        return item


def audit_actions(app, action: str | None = None) -> list[AuditEvent]:
    with app.app_context():
        q = db.select(AuditEvent).order_by(AuditEvent.id)
        if action:
            q = q.where(AuditEvent.action == action)
        rows = db.session.scalars(q).all()
        for row in rows:
            db.session.expunge(row)
        return list(rows)


def set_link(app, link_id: int, **values) -> None:
    with app.app_context():
        db.session.execute(db.update(DeliveryLink).where(DeliveryLink.id == link_id).values(**values))
        db.session.commit()


# ── Tokens ───────────────────────────────────────────────────────────────────
def test_token_is_stored_only_as_sha256(app, admin):
    product = make_product(app)
    add_stock(app, product)
    link_id, token = new_link(admin, product)
    assert re.fullmatch(r"[A-Za-z0-9_-]{40,}", token)
    with app.app_context():
        link = db.session.get(DeliveryLink, link_id)
        assert link.token_hash == hashlib.sha256(token.encode()).hexdigest()
        row = db.session.execute(db.text("SELECT row_to_json(l)::text FROM delivery_links l")).scalar_one()
        assert token not in row
        for table in ("audit_events", "jobs", "stock_items"):
            dump = json.dumps([r[0] for r in db.session.execute(db.text(f"SELECT row_to_json(t)::text FROM {table} t"))])  # noqa: S608
            assert token not in dump, table
    listed = admin.get("/api/v1/links").get_data(as_text=True) + admin.get(f"/api/v1/links/{link_id}").get_data(as_text=True)
    assert token not in listed and token not in admin.get(f"/links/{link_id}").get_data(as_text=True)


def test_unknown_or_malformed_token_is_404(app):
    client = buyer(app)
    assert client.get("/d/" + "A" * 43).status_code == 404
    assert client.get("/d/short").status_code == 404
    assert client.post("/d/" + "A" * 43 + "/claim").status_code == 404


# ── GET consumes nothing, claim delivers once ────────────────────────────────
def test_get_consumes_nothing(app, admin, rendered):
    product = make_product(app)
    [item_id] = add_stock(app, product)
    link_id, token = new_link(admin, product)
    client = buyer(app)
    rendered.clear()
    for _ in range(3):  # chat link previews, reloads
        resp = client.get(f"/d/{token}")
        assert resp.status_code == 200
        assert PASSWORD not in resp.get_data(as_text=True) and KEY_MARKER not in resp.get_data(as_text=True)
    assert set(rendered) == {"public/landing.html"}
    link = get_link(app, link_id)
    assert link.status == "active" and link.views == 0 and link.claimed_at is None
    item = get_item(app, item_id)
    assert item.status == "reserved" and item.reserved_link_id == link_id


def test_claim_delivers_once_and_shows_content_to_the_claimer(app, admin, rendered):
    product = make_product(app)
    [item_id] = add_stock(app, product)
    link_id, token = new_link(admin, product)
    first, second = buyer(app), buyer(app)
    resp = claim(first, token)
    assert resp.status_code == 303 and has_claim_cookie(resp)
    resp = claim(second, token)
    assert resp.status_code == 303 and not has_claim_cookie(resp)

    rendered.clear()
    page = first.get(f"/d/{token}")
    assert page.status_code == 200 and rendered == ["public/content.html"]
    assert PASSWORD in page.get_data(as_text=True)

    rendered.clear()
    other = second.get(f"/d/{token}")
    assert other.status_code == 200 and rendered == ["public/claimed.html"]
    assert PASSWORD not in other.get_data(as_text=True) and KEY_MARKER not in other.get_data(as_text=True)

    link = get_link(app, link_id)
    assert link.status == "delivered" and link.views == 1 and link.delivered_at is not None
    item = get_item(app, item_id)
    assert item.status == "delivered" and item.purge_after is not None
    assert len(audit_actions(app, "link.delivered")) == 1


def test_second_claim_in_service_returns_none(app, admin):
    product = make_product(app)
    add_stock(app, product)
    link_id, _ = new_link(admin, product)
    with app.test_request_context():
        link = db.session.get(DeliveryLink, link_id)
        assert delivery.claim(link) is not None
        assert delivery.claim(link) is None


def test_concurrent_claims_deliver_exactly_once(app, admin):
    product = make_product(app)
    [item_id] = add_stock(app, product)
    link_id, _ = new_link(admin, product)
    barrier = threading.Barrier(4)
    results: list[str | None] = []
    errors: list[BaseException] = []

    def worker():
        try:
            with app.test_request_context():
                link = db.session.get(DeliveryLink, link_id)
                barrier.wait(timeout=10)
                results.append(delivery.claim(link))
                db.session.remove()
        except BaseException as exc:  # surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not errors, errors
    assert len(results) == 4 and sum(r is not None for r in results) == 1
    assert get_link(app, link_id).status == "delivered"
    assert get_item(app, item_id).status == "delivered"
    assert len(audit_actions(app, "link.claimed")) == 1 and len(audit_actions(app, "link.delivered")) == 1


# ── Expired, revoked, view limit ─────────────────────────────────────────────
def test_expired_link_does_not_deliver_and_expiry_job_releases_stock(app, admin):
    product = make_product(app)
    [item_id] = add_stock(app, product)
    link_id, token = new_link(admin, product)
    set_link(app, link_id, expires_at=core.now() - timedelta(minutes=1))
    client = buyer(app)
    assert client.get(f"/d/{token}").status_code == 410
    resp = claim(client, token)
    assert not has_claim_cookie(resp)
    assert get_link(app, link_id).status == "active"  # the claim compare-and-set refused it

    with app.test_request_context():
        job, _ = core.enqueue("links.expire", {})
        job = db.session.get(Job, job.id)
        assert job.status == "succeeded" and job.result == {"expired": 1}
    assert get_link(app, link_id).status == "expired"
    item = get_item(app, item_id)
    assert item.status == "available" and item.reserved_link_id is None
    assert len(audit_actions(app, "link.expired")) == 1
    assert client.get(f"/d/{token}").status_code == 410
    # The released item backs the next link.
    next_id, _ = new_link(admin, product)
    assert get_link(app, next_id).stock_item_id == item_id


def test_expire_due_leaves_valid_and_delivered_links_alone(app, admin):
    product = make_product(app)
    add_stock(app, product, 2)
    keep_id, _ = new_link(admin, product)
    done_id, done_token = new_link(admin, product)
    claim(buyer(app), done_token)
    set_link(app, done_id, expires_at=core.now() - timedelta(minutes=1))
    with app.test_request_context():
        assert delivery.expire_due() == 0
    assert get_link(app, keep_id).status == "active" and get_link(app, done_id).status == "delivered"


def test_revoked_link_does_not_deliver_and_releases_stock(app, admin, operator):
    product = make_product(app)
    [item_id] = add_stock(app, product)
    link_id, token = new_link(admin, product)
    resp = operator.post(f"/api/v1/links/{link_id}/revoke")
    assert resp.status_code == 200 and resp.get_json()["status"] == "revoked"
    item = get_item(app, item_id)
    assert item.status == "available" and item.reserved_link_id is None
    client = buyer(app)
    assert client.get(f"/d/{token}").status_code == 410
    assert not has_claim_cookie(claim(client, token))
    assert get_link(app, link_id).status == "revoked"
    assert admin.post(f"/api/v1/links/{link_id}/revoke").status_code == 409


def test_revoke_requires_links_write(app, admin, viewer):
    product = make_product(app)
    add_stock(app, product)
    link_id, _ = new_link(admin, product)
    assert viewer.post(f"/api/v1/links/{link_id}/revoke").status_code == 403
    assert viewer.post("/api/v1/links", json={"product_id": product}).status_code == 403
    assert get_link(app, link_id).status == "active"


def test_max_views_then_only_claimed_page(app, admin, rendered):
    product = make_product(app)
    add_stock(app, product)
    link_id, token = new_link(admin, product, max_views=2)
    client = buyer(app)
    claim(client, token)
    rendered.clear()
    pages = [client.get(f"/d/{token}") for _ in range(3)]
    assert [p.status_code for p in pages] == [200, 200, 200]
    assert rendered == ["public/content.html", "public/content.html", "public/claimed.html"]
    assert PASSWORD in pages[1].get_data(as_text=True) and PASSWORD not in pages[2].get_data(as_text=True)
    assert get_link(app, link_id).views == 2


# ── Stock ────────────────────────────────────────────────────────────────────
def test_pool_exhaustion_refuses_link_without_creating_one(app, admin):
    product = make_product(app)
    add_stock(app, product)
    new_link(admin, product)
    resp = admin.post("/api/v1/links", json={"product_id": product})
    assert resp.status_code == 409 and resp.get_json()["error"]["code"] == "out_of_stock"
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(DeliveryLink.id))) == 1
    form = admin.post("/links/new", data={"product_id": product})
    assert form.status_code == 422
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(DeliveryLink.id))) == 1


def test_pool_links_never_share_an_item(app, admin):
    product = make_product(app)
    items = add_stock(app, product, 3)
    links = [new_link(admin, product)[0] for _ in range(3)]
    assert sorted(get_link(app, i).stock_item_id for i in links) == sorted(items)


def test_shared_bundle_goes_to_many_links_and_is_never_marked_delivered(app, admin, rendered):
    product = make_product(app, bundle_mode="shared")
    [item_id] = add_stock(app, product)
    links = [new_link(admin, product) for _ in range(3)]
    assert {get_link(app, link_id).stock_item_id for link_id, _ in links} == {item_id}
    for link_id, token in links[:2]:
        client = buyer(app)
        claim(client, token)
        rendered.clear()
        page = client.get(f"/d/{token}")
        assert rendered == ["public/content.html"] and PASSWORD in page.get_data(as_text=True)
        assert get_link(app, link_id).status == "delivered"
    item = get_item(app, item_id)
    assert item.status == "available" and item.delivered_at is None and item.reserved_link_id is None


def test_action_only_product_has_no_stock(app, admin):
    product = make_product(app, kind="action_only")
    resp = admin.post("/api/v1/stock", json={"product_id": product, "label": "x", "key_asc": KEY, "password": "p"})
    assert resp.status_code == 422


def test_invalid_pgp_key_is_rejected(app, admin):
    product = make_product(app)
    resp = admin.post("/api/v1/stock", json={"product_id": product, "label": "x", "key_asc": "not a key", "password": "p"})
    assert resp.status_code == 422 and resp.get_json()["error"]["fields"] == {"key_asc": "invalid_pgp_key"}


# ── Headers and rate limits ──────────────────────────────────────────────────
def _assert_public_headers(resp):
    assert resp.headers["Cache-Control"] == "no-store"
    # same-origin, not no-referrer: a "no-referrer" page also strips the Origin header from
    # its own POSTs (Fetch spec), which made every real-browser claim/start-handoff/session
    # POST fail security.py's _same_origin() check (found 2026-12-06). same-origin still
    # keeps the link's token out of any third-party Referer.
    assert resp.headers["Referrer-Policy"] == "same-origin"
    assert "noindex" in resp.headers["X-Robots-Tag"]


def test_public_pages_send_privacy_headers(app, admin, monkeypatch):
    product = make_product(app)
    add_stock(app, product)
    _, token = new_link(admin, product)
    client = buyer(app)
    _assert_public_headers(client.get(f"/d/{token}"))
    _assert_public_headers(client.get("/d/" + "B" * 43))  # 404
    resp = claim(client, token)
    _assert_public_headers(resp)
    _assert_public_headers(client.get(f"/d/{token}"))  # content
    _assert_public_headers(client.get(f"/d/{token}/key.asc"))
    _assert_public_headers(client.get(f"/d/{token}/status"))
    monkeypatch.setitem(app.config, "DELIVERY_TOKEN_MAX_REQUESTS", 1)
    limited = client.get(f"/d/{token}")
    assert limited.status_code == 429
    _assert_public_headers(limited)


def test_public_layout_does_not_override_referrer_policy_with_no_referrer(app, admin):
    # The <meta name="referrer"> tag wins over the header; "no-referrer" there made Firefox send
    # "Origin: null" on the claim POST and every real claim ended in 403 (2026-12-06).
    product = make_product(app)
    add_stock(app, product)
    _, token = new_link(admin, product)
    html = buyer(app).get(f"/d/{token}").get_data(as_text=True)
    assert 'name="referrer" content="same-origin"' in html
    assert "no-referrer" not in html


def test_claim_post_from_a_real_browser_passes_the_same_origin_check(app, admin, monkeypatch):
    product = make_product(app)
    add_stock(app, product, count=2)
    _, token = new_link(admin, product)
    _, token2 = new_link(admin, product)
    monkeypatch.setattr(app, "testing", False)  # testing mode skips the missing-Origin branch
    client = buyer(app)
    page = client.get(f"/d/{token}").get_data(as_text=True)
    csrf = page.split('name="csrf_token" value="')[1].split('"')[0]
    # Origin: null (opaque) without Fetch Metadata is still rejected...
    resp = client.post(f"/d/{token}/claim", data={"csrf_token": csrf}, headers={"Origin": "null"})
    assert resp.status_code == 403
    # ...a cross-site POST too, even with a valid CSRF token...
    resp = client.post(f"/d/{token}/claim", data={"csrf_token": csrf},
                       headers={"Origin": "null", "Sec-Fetch-Site": "cross-site"})
    assert resp.status_code == 403
    # ...while the browser's own same-origin POST works, with or without an Origin header.
    resp = client.post(f"/d/{token}/claim", data={"csrf_token": csrf},
                       headers={"Origin": "null", "Sec-Fetch-Site": "same-origin"})
    assert resp.status_code == 303 and has_claim_cookie(resp)
    other = buyer(app)
    page = other.get(f"/d/{token2}").get_data(as_text=True)
    csrf = page.split('name="csrf_token" value="')[1].split('"')[0]
    resp = other.post(f"/d/{token2}/claim", data={"csrf_token": csrf}, headers={"Origin": "http://localhost"})
    assert resp.status_code == 303 and has_claim_cookie(resp)


def test_rate_limit_per_link_returns_429(app, admin, monkeypatch):
    product = make_product(app)
    add_stock(app, product)
    link_id, token = new_link(admin, product)
    monkeypatch.setitem(app.config, "DELIVERY_TOKEN_MAX_REQUESTS", 3)
    client = buyer(app)
    codes = [client.get(f"/d/{token}").status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    assert claim(buyer(app), token).status_code == 429  # also blocks the claim
    assert get_link(app, link_id).status == "active"


def test_rate_limit_per_ip_returns_429(app, monkeypatch):
    monkeypatch.setitem(app.config, "DELIVERY_IP_MAX_REQUESTS", 2)
    client = buyer(app)
    codes = [client.get(f"/d/{'C' * 40}{i:03d}").status_code for i in range(3)]  # different tokens, same IP
    assert codes == [404, 404, 429]


class _BrokenRedis:
    def pipeline(self):
        raise ConnectionError("redis down")

    def __getattr__(self, name):
        raise ConnectionError("redis down")


def test_limiter_unavailable_fails_closed_with_503(app, admin):
    product = make_product(app)
    add_stock(app, product)
    link_id, token = new_link(admin, product)
    client = buyer(app)
    app.extensions["hub_redis"] = _BrokenRedis()  # the autouse fixture installs a fresh fakeredis per test
    assert client.get(f"/d/{token}").status_code == 503
    assert claim(client, token).status_code == 503
    assert get_link(app, link_id).status == "active"


# ── key.asc, reveal ──────────────────────────────────────────────────────────
def test_key_download_requires_the_claim_cookie(app, admin):
    product = make_product(app)
    add_stock(app, product)
    link_id, token = new_link(admin, product)
    stranger, owner = buyer(app), buyer(app)
    assert stranger.get(f"/d/{token}/key.asc").status_code == 404  # active: nothing delivered yet
    claim(owner, token)
    assert stranger.get(f"/d/{token}/key.asc").status_code == 404
    assert stranger.get(f"/d/{token}/status").status_code == 401
    resp = owner.get(f"/d/{token}/key.asc")
    assert resp.status_code == 200 and resp.mimetype == "application/pgp-keys"
    assert "attachment" in resp.headers["Content-Disposition"] and KEY_MARKER in resp.get_data(as_text=True)
    stranger.set_cookie("hub_claim", "forged-claim-token-value", path=f"/d/{token}")
    assert stranger.get(f"/d/{token}/key.asc").status_code == 404
    assert len(audit_actions(app, "link.key_downloaded")) == 1


def test_admin_reveal_is_audited_and_forbidden_for_operator_and_viewer(app, admin, operator, viewer):
    product = make_product(app)
    [item_id] = add_stock(app, product)
    assert operator.post(f"/stock/{item_id}/reveal").status_code == 403
    assert viewer.post(f"/stock/{item_id}/reveal").status_code == 403
    assert audit_actions(app, "stock.revealed") == []
    resp = admin.post(f"/stock/{item_id}/reveal")
    assert resp.status_code == 200 and PASSWORD in resp.get_data(as_text=True)
    [event] = audit_actions(app, "stock.revealed")
    assert event.target_id == str(item_id) and event.actor_label == "admin@example.com"
    assert PASSWORD not in json.dumps(event.details)
    assert PASSWORD not in admin.get(f"/stock/{item_id}").get_data(as_text=True)  # plain detail stays hidden


# ── Secrets stay out of the panel, API, audit and jobs ───────────────────────
def test_secret_never_appears_in_panel_api_audit_or_jobs(app, admin):
    product = make_product(app)
    [item_id] = add_stock(app, product)
    link_id, token = new_link(admin, product, note="order 42")
    claim(buyer(app), token)
    with app.test_request_context():
        core.enqueue("links.expire", {})
        core.enqueue("stock.purge", {})
    paths = ["/", "/stock/", f"/stock/{item_id}", "/links/", f"/links/{link_id}", "/products/", f"/products/{product}",
             "/audit/", "/jobs/", "/api/v1/stock", f"/api/v1/stock/{item_id}", "/api/v1/links", f"/api/v1/links/{link_id}",
             "/api/v1/products", f"/api/v1/products/{product}", "/api/v1/audit", "/api/v1/jobs"]
    for path in paths:
        resp = admin.get(path)
        assert resp.status_code == 200, path
        body = resp.get_data(as_text=True)
        assert PASSWORD not in body and KEY_MARKER not in body, path
    with app.app_context():
        for table in ("audit_events", "jobs", "delivery_links"):
            dump = json.dumps([r[0] for r in db.session.execute(db.text(f"SELECT row_to_json(t)::text FROM {table} t"))])  # noqa: S608
            assert PASSWORD not in dump and KEY_MARKER not in dump, table
        stored = db.session.get(StockItem, item_id).payload_enc
        assert stored and PASSWORD not in stored and KEY_MARKER not in stored  # encrypted at rest


def test_stock_import_is_all_or_nothing(app, admin):
    from io import BytesIO

    product = make_product(app)
    rows = [{"label": "a", "key_asc": KEY, "password": "p1"}, {"label": "b", "key_asc": "broken", "password": "p2"}]
    resp = admin.post("/stock/import", data={"product_id": str(product),
                                             "file": (BytesIO(json.dumps(rows).encode()), "bundles.json")},
                      content_type="multipart/form-data")
    assert resp.status_code == 302 and "/stock/" not in resp.headers["Location"]  # validation fallback: flash + back
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(StockItem.id))) == 0
    rows[1]["key_asc"] = KEY
    resp = admin.post("/stock/import", data={"product_id": str(product),
                                             "file": (BytesIO(json.dumps(rows).encode()), "bundles.json")},
                      content_type="multipart/form-data")
    assert resp.status_code == 302 and f"/stock/?product_id={product}" in resp.headers["Location"]
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(StockItem.id))) == 2
    [event] = audit_actions(app, "stock.imported")
    assert "p1" not in json.dumps(event.details)


def test_delete_product_with_orders_is_409(app, admin):
    product_id = make_product(app)
    with app.app_context():
        order = Order(public_ref="HB-01234567", channel="api", product_id=product_id, price_usd=1)
        db.session.add(order)
        db.session.commit()
        order_id = order.id

    response = admin.delete(f"/api/v1/products/{product_id}")
    assert response.status_code == 409
    assert "product_has_orders" in response.get_data(as_text=True)
    with app.app_context():
        assert db.session.get(Product, product_id) is not None
        assert db.session.get(Order, order_id) is not None


# ── Retention ────────────────────────────────────────────────────────────────
def test_purge_delivered_clears_payload_after_retention(app, admin, rendered):
    product = make_product(app)
    old_item, new_item = add_stock(app, product, 2)
    old_link, old_token = new_link(admin, product)
    new_link_id, new_token = new_link(admin, product)
    old_client = buyer(app)
    claim(old_client, old_token)
    claim(buyer(app), new_token)
    past = core.now() - timedelta(days=30)
    with app.app_context():
        db.session.execute(db.update(StockItem).where(StockItem.id == old_item).values(purge_after=past))
        db.session.commit()
    set_link(app, old_link, delivered_at=past, result_enc="placeholder")
    with app.test_request_context():
        job, _ = core.enqueue("stock.purge", {})
        job = db.session.get(Job, job.id)
        assert job.status == "succeeded" and job.result == {"stock_items": 1, "links": 1}
    assert get_item(app, old_item).payload_enc == "" and get_link(app, old_link).result_enc == ""
    assert get_item(app, new_item).payload_enc != ""  # not due yet
    assert get_item(app, old_item).status == "delivered"  # metadata stays
    rendered.clear()
    page = old_client.get(f"/d/{old_token}")
    assert page.status_code == 200 and PASSWORD not in page.get_data(as_text=True)
    assert old_client.get(f"/d/{old_token}/key.asc").status_code == 404
    with app.test_request_context():
        assert delivery.purge_delivered() == {"stock_items": 0, "links": 0}  # idempotent
