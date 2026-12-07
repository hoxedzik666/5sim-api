"""Client Hub (stage 7, ADR-012): the HUB_ROLE=shop process, its catalogue, contact page and the panel fields."""
from __future__ import annotations

import base64
import os
import subprocess
import sys
from datetime import datetime, timezone
from decimal import Decimal

import fakeredis
import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.jobs.handlers import XMR_RATE_KEY
from app.models import AppSetting, Product
from app.services import shop as shop_service
from tests.test_delivery import add_stock, make_product

#: A throwaway ed25519 test key (public part only); GnuPG reports this fingerprint for it.
PUBLIC_KEY = """-----BEGIN PGP PUBLIC KEY BLOCK-----

mDMEaxYwCRYJKwYBBAHaRw8BAQdABeoNMwKuWbKrUhQkvTE0qxw9Dbin0m7LO97J
qoqBVIK0IFNob3AgVGVzdCA8c2hvcEBleGFtcGxlLmludmFsaWQ+iJMEExYKADsW
IQQJyHtc4ZOw053dVnMkPvklvAyiIAUCaxYwCQIbAwULCQgHAgIiAgYVCgkICwIE
FgIDAQIeBwIXgAAKCRAkPvklvAyiIJyOAQChaIapTZacM96B1etjdyAxJmf161Og
3A1rsQuXAJQgXwD6A7UUsTl5tqotNh6DXP0WI2fSKwxcLmPMqB6qnAT7tQM=
=0Ykl
-----END PGP PUBLIC KEY BLOCK-----"""
FINGERPRINT = "09C8 7B5C E193 B0D3 9DDD 5673 243E F925 BC0C A220"


class ShopConfig(TestConfig):
    HUB_ROLE = "shop"
    RQ_SYNC = True


@pytest.fixture(scope="module")
def shop_app(app):  # depends on `app`: the test database is already migrated
    return create_app(ShopConfig)


@pytest.fixture
def shop(shop_app):
    shop_app.extensions["hub_redis"] = fakeredis.FakeRedis()
    return shop_app.test_client()


def setting(app, key: str, value) -> None:
    with app.app_context():
        db.session.merge(AppSetting(key=key, value=value))
        db.session.commit()


def update_product(app, product_id: int, **values) -> None:
    with app.app_context():
        product = db.session.get(Product, product_id)
        for name, value in values.items():
            setattr(product, name, value)
        db.session.commit()


# ── Process split ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("path", ["/login", "/login/mfa", "/setup/", "/products/", "/jobs/", "/settings/",
                                  "/api/v1/products", "/api/v1/jobs", "/api/v1/external/links", "/account",
                                  "/integrations/", "/links/", "/stock/"])
def test_shop_process_has_no_panel_api_or_login(shop, path):
    resp = shop.get(path)
    assert resp.status_code == 404, path
    html = resp.get_data(as_text=True)
    assert 'href="/login' not in html and "hub_session" not in resp.headers.get("Set-Cookie", "")


def test_shop_process_rejects_panel_posts_too(shop):
    assert shop.post("/login", data={"email": "a@b.c", "password": "x"}).status_code in (404, 405)
    assert shop.post("/api/v1/external/links", json={}).status_code in (404, 405)


def test_shop_process_keeps_health_and_buyer_pages(shop, shop_app):
    assert shop.get("/healthz").status_code == 200
    assert shop.get("/d/" + "x" * 30).status_code == 404  # public blueprint answers (unknown token)
    rules = {rule.endpoint.split(".")[0] for rule in shop_app.url_map.iter_rules()}
    assert rules == {"health", "public", "shop", "static"}


def test_panel_process_has_no_shop_routes(app, admin):
    assert "shop" not in {rule.endpoint.split(".")[0] for rule in app.url_map.iter_rules()}
    assert admin.get("/contact").status_code == 404


def test_shop_uses_its_own_session_cookie_name(shop_app, app):
    assert shop_app.config["SESSION_COOKIE_NAME"] != app.config["SESSION_COOKIE_NAME"]


def test_unknown_role_is_refused():
    class Bad(TestConfig):
        HUB_ROLE = "admin"

    with pytest.raises(RuntimeError, match="HUB_ROLE"):
        create_app(Bad)



def test_shop_process_registers_the_job_handlers():
    """A claim on /d/* enqueues `delivery.action`: the shop process must know the job types itself.

    Runs in a fresh interpreter: in this one the panel app (and this module's imports) already
    filled the registry, which hid a shop process with no handlers at all.
    """
    code = ("from app.config import TestConfig\n"
            "class C(TestConfig):\n    HUB_ROLE = 'shop'\n"
            "from app import create_app\nfrom app.jobs import core\n"
            "create_app(C)\nprint(sorted(core.HANDLERS))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,  # noqa: S603 (fixed code, this interpreter)
                         env={**os.environ, "HUB_ROLE": "shop"}, cwd=os.path.dirname(os.path.dirname(__file__)))
    assert out.returncode == 0, out.stderr[-2000:]
    assert "'delivery.action'" in out.stdout and "'links.expire'" in out.stdout

# ── Catalogue ───────────────────────────────────────────────────────────────
def test_catalog_lists_only_visible_active_products_with_availability_not_counts(app, shop):
    in_stock = make_product(app, name="PGP bundle A")
    add_stock(app, in_stock, 7)
    empty = make_product(app, name="PGP bundle B")
    hidden = make_product(app, name="Secret internal")
    inactive = make_product(app, name="Old product")
    service = make_product(app, kind="action_only", name="Service C")
    update_product(app, in_stock, shop_visible=True, shop_description="Fresh key, ready now.")
    update_product(app, empty, shop_visible=True)
    update_product(app, inactive, shop_visible=True, is_active=False)
    update_product(app, service, shop_visible=True)
    assert hidden

    html = shop.get("/").get_data(as_text=True)
    assert "PGP bundle A" in html and "PGP bundle B" in html and "Service C" in html
    assert "Secret internal" not in html and "Old product" not in html
    assert "Fresh key, ready now." in html
    assert ">7<" not in html and " 7 " not in html  # never the stock count
    a, b, c = (html.index(name) for name in ("PGP bundle A", "PGP bundle B", "Service C"))
    assert ("Dostępne" in html[a:b] or "Available" in html[a:b])
    assert ("Chwilowo brak" in html[b:c] or "Temporarily out of stock" in html[b:c])
    assert ("Dostępne" in html[c:] or "Available" in html[c:])  # action_only sells without stock



def test_catalog_lists_telegram_accounts_by_stock(app, shop):
    """Owner decision (2026-12-07, ADR-011/012): accounts are listed like any stocked product."""
    from tests.test_telegram import add_tg_stock_item

    accounts = make_product(app, kind="telegram_account", name="Telegram accounts")
    update_product(app, accounts, shop_visible=True)
    with app.app_context():
        [row] = shop_service.catalog()
        assert row["product"].id == accounts and row["available"] is False  # no stock yet
    add_tg_stock_item(app, accounts)
    with app.app_context():
        assert shop_service.catalog()[0]["available"] is True
    assert "Telegram accounts" in shop.get("/").get_data(as_text=True)

def test_catalog_shows_usd_and_dated_xmr_price(app, shop):
    pid = make_product(app, name="Priced")
    update_product(app, pid, shop_visible=True, price_usd=Decimal("40.00"))
    html = shop.get("/").get_data(as_text=True)
    assert "40.00 USD" in html and "XMR" in html and "0.2500" not in html  # no rate yet: no number
    setting(app, XMR_RATE_KEY, {"rate": "160", "fetched_at": datetime.now(timezone.utc).isoformat()})
    html = shop.get("/").get_data(as_text=True)
    assert "0.2500 XMR" in html and "<time" in html


def test_offer_button_only_for_an_https_offer_link(app, shop):
    with_link = make_product(app, kind="action_only", name="Has offer")
    without = make_product(app, kind="action_only", name="No offer")
    legacy_http = make_product(app, kind="action_only", name="Http offer")
    update_product(app, with_link, shop_visible=True, offer_url="https://xmrbazaar.com/listing/abc/")
    update_product(app, without, shop_visible=True)
    update_product(app, legacy_http, shop_visible=True, offer_url="http://xmrbazaar.com/listing/zzz/")
    html = shop.get("/").get_data(as_text=True)
    assert 'href="https://xmrbazaar.com/listing/abc/" rel="noopener noreferrer nofollow"' in html
    assert "http://xmrbazaar.com/listing/zzz/" not in html  # stored before validation existed: not linked
    assert html.count('href="/contact"') >= 3  # the nav link plus two "ask about availability" buttons


def test_shop_pages_are_noindex_and_carry_security_headers(shop):
    resp = shop.get("/")
    assert resp.status_code == 200
    assert resp.headers["X-Robots-Tag"] == "noindex, nofollow"
    assert "default-src 'self'" in resp.headers["Content-Security-Policy"]
    assert '<meta name="robots" content="noindex, nofollow">' in resp.get_data(as_text=True)
    assert "Set-Cookie" not in resp.headers  # no session for anonymous browsing


def test_shop_is_rate_limited_and_fails_closed(shop, shop_app):
    shop_app.config["SHOP_IP_MAX_REQUESTS"], before = 2, shop_app.config["SHOP_IP_MAX_REQUESTS"]
    try:
        assert shop.get("/").status_code == 200
        assert shop.get("/contact").status_code == 200
        assert shop.get("/").status_code == 429
    finally:
        shop_app.config["SHOP_IP_MAX_REQUESTS"] = before

    class Down:
        def pipeline(self):
            raise ConnectionError("redis down")

    shop_app.extensions["hub_redis"] = Down()
    assert shop.get("/").status_code == 503


def test_shop_error_page_has_no_panel_links(shop):
    html = shop.get("/nope").get_data(as_text=True)
    assert 'href="/"' in html and "/login" not in html and "/settings" not in html


def test_language_switch_stays_on_the_shop(shop):
    resp = shop.get("/lang/en", headers={"Referer": "http://evil.example/"})
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/")
    assert "lang=en" in resp.headers["Set-Cookie"]
    assert "Products" in shop.get("/").get_data(as_text=True)


# ── Contact and PGP ─────────────────────────────────────────────────────────
def test_contact_page_links_only_safe_schemes(app, shop):
    setting(app, "shop.contact_links", "Telegram | @shop_support\nE-mail | mailto:hi@example.com\n"
                                       "XMPP | xmpp:shop@example.org\nSite | https://example.com\n"
                                       "Bad | javascript:alert(1)\nSession | 05 1234 5678")
    html = shop.get("/contact").get_data(as_text=True)
    assert 'href="https://t.me/shop_support"' in html and 'href="mailto:hi@example.com"' in html
    assert 'href="xmpp:shop@example.org"' in html and 'href="https://example.com"' in html
    assert 'href="javascript' not in html and "javascript:alert(1)" in html  # shown as text only
    assert "05 1234 5678" in html


def test_contact_page_publishes_the_public_key_with_its_fingerprint(app, shop):
    assert shop.get("/pgp.asc").status_code == 404
    setting(app, "shop.pgp_public_key", PUBLIC_KEY)
    html = shop.get("/contact").get_data(as_text=True)
    assert FINGERPRINT in html and "BEGIN PGP PUBLIC KEY BLOCK" in html
    download = shop.get("/pgp.asc")
    assert download.status_code == 200 and download.mimetype == "application/pgp-keys"
    assert download.get_data(as_text=True).strip() == PUBLIC_KEY
    assert "attachment" in download.headers["Content-Disposition"]


def test_fingerprint_matches_gnupg():
    assert shop_service.pgp_public_key_info(PUBLIC_KEY) == {"fingerprint": FINGERPRINT}
    assert shop_service.pgp_public_key_info(PUBLIC_KEY.replace("\n", "\r\n"))["fingerprint"] == FINGERPRINT


def test_private_or_broken_keys_are_refused():
    with pytest.raises(ValueError, match="pgp_private_key"):
        shop_service.pgp_public_key_info("-----BEGIN PGP PRIVATE KEY BLOCK-----\n\nabc\n-----END PGP PRIVATE KEY BLOCK-----")
    secret_packet = base64.b64encode(b"\xc5\x03\x04ab").decode()
    disguised = f"-----BEGIN PGP PUBLIC KEY BLOCK-----\n\n{secret_packet}\n-----END PGP PUBLIC KEY BLOCK-----"
    with pytest.raises(ValueError, match="pgp_private_key"):
        shop_service.pgp_public_key_info(disguised)
    # a real public key followed by a secret-subkey packet (tag 7): every packet is checked, not just the first
    body = PUBLIC_KEY.split("\n\n", 1)[1].rsplit("\n-----END", 1)[0]
    data = base64.b64decode("".join(line for line in body.split("\n") if line and not line.startswith("=")))
    smuggled = base64.b64encode(data + b"\xc7\x03\x04ab").decode()
    with pytest.raises(ValueError, match="pgp_private_key"):
        shop_service.pgp_public_key_info(f"-----BEGIN PGP PUBLIC KEY BLOCK-----\n\n{smuggled}\n"
                                          "-----END PGP PUBLIC KEY BLOCK-----")
    truncated = base64.b64encode(b"\xc6\xc0").decode()  # a length byte that runs past the end: no 500
    for broken in ("", "hello", "-----BEGIN PGP PUBLIC KEY BLOCK-----\n\n!!!\n-----END PGP PUBLIC KEY BLOCK-----",
                   f"-----BEGIN PGP PUBLIC KEY BLOCK-----\n\n{truncated}\n-----END PGP PUBLIC KEY BLOCK-----"):
        with pytest.raises(ValueError, match="invalid_pgp_key"):
            shop_service.pgp_public_key_info(broken)


# ── Panel side ──────────────────────────────────────────────────────────────
def test_settings_save_the_shop_texts_and_refuse_a_private_key(app, admin):
    ok = admin.post("/settings/", data={"shop.title": "Night Market", "shop.pgp_public_key": PUBLIC_KEY + "\r\n"})
    assert ok.status_code == 302
    with app.app_context():
        assert db.session.get(AppSetting, "shop.title").value == "Night Market"
        assert db.session.get(AppSetting, "shop.pgp_public_key").value == PUBLIC_KEY
    bad = admin.post("/settings/", data={"shop.pgp_public_key": "-----BEGIN PGP PRIVATE KEY BLOCK-----\nx\n"
                                                                 "-----END PGP PRIVATE KEY BLOCK-----"})
    assert bad.status_code == 422
    assert "PRIVATE KEY BLOCK" not in bad.get_data(as_text=True)  # a secret key is never echoed back
    with app.app_context():
        assert db.session.get(AppSetting, "shop.pgp_public_key").value == PUBLIC_KEY  # unchanged


def test_product_shop_fields_in_the_api_with_https_only_offer_links(app, admin):
    resp = admin.post("/api/v1/products", json={"name": "Shop item", "kind": "action_only", "shop_visible": True,
                                                "offer_url": "https://xmrbazaar.com/listing/1/",
                                                "shop_description": "Short text"})
    assert resp.status_code == 201, resp.get_json()
    body = resp.get_json()
    assert body["shop_visible"] is True and body["offer_url"] == "https://xmrbazaar.com/listing/1/"
    plain = admin.post("/api/v1/products", json={"name": "Plain", "kind": "action_only",
                                                 "offer_url": "http://xmrbazaar.com/listing/2/"})
    assert plain.status_code == 422 and plain.get_json()["error"]["fields"] == {"offer_url": "https_required"}
    default = admin.post("/api/v1/products", json={"name": "Default", "kind": "action_only"}).get_json()
    assert default["shop_visible"] is False and default["offer_url"] == ""


def test_product_page_flags_a_missing_offer_link(app, admin):
    pid = make_product(app, kind="action_only", name="Listed")
    update_product(app, pid, shop_visible=True)
    html = admin.get(f"/products/{pid}").get_data(as_text=True)
    assert "Brak linku do oferty" in html or "No offer link" in html
