"""v2test only: fill the Delivery Hub of the v2test stack with clearly fake test products.

TEST ONLY - never run against a real database. It refuses to run unless V2TEST_SEED=1 is set (only
`infra/test/run.sh seed` sets it, after checking the v2test guard) and POSTGRES_DB is "hub" (the v2test
stand-in database from infra/test/run.sh prepare). Run it with:

    infra/test/run.sh seed

Idempotent: products are matched by name and created once; stock is topped up to the target count.
Goes through the hub's own services (Fernet-encrypted stock, audit records with actor "v2test-seed").
Prints counts only - never a payload, passphrase or link token. The PGP blocks below are not keys:
they are armoured placeholders that pass the hub's format check and say "TEST ONLY".
"""

from __future__ import annotations

import os
import sys
from decimal import Decimal

if os.environ.get("V2TEST_SEED") != "1" or os.environ.get("POSTGRES_DB") != "hub":
    sys.exit("seed_hub: refusing: run it with infra/test/run.sh seed (v2test only)")

from app import create_app  # noqa: E402 - after the guard on purpose
from app.common import audit  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import AppSetting, Product, StockItem  # noqa: E402
from app.services import delivery  # noqa: E402

FAKE_KEY = """-----BEGIN PGP PRIVATE KEY BLOCK-----

VEVTVCBPTkxZIC0gTk9UIEEgUkVBTCBLRVkgLSB2MnRlc3Qgc2VlZCB7bn0=
=TEST
-----END PGP PRIVATE KEY BLOCK-----"""

PRODUCTS = [
    {"name": "Pakiet PGP Pro (TEST)", "kind": "secret_bundle", "bundle_mode": "pool", "price_usd": Decimal("25.00"),
     "shop_visible": True, "stock": 5,
     "shop_description": "Testowy pakiet: klucz PGP i hasło do zaszyfrowanych plików. Każdy kupujący dostaje inny pakiet.",
     "buyer_title": "Twój pakiet PGP (test)",
     "buyer_instructions": "To dane testowe. Pobierz klucz, zaimportuj go i użyj hasła z tej strony."},
    {"name": "Wydanie 1.0 - klucz wspólny (TEST)", "kind": "secret_bundle", "bundle_mode": "shared",
     "price_usd": Decimal("10.00"), "shop_visible": True, "stock": 1,
     "shop_description": "Testowe wydanie z jednym kluczem dla wszystkich kupujących.",
     "buyer_title": "Wydanie 1.0 (test)", "buyer_instructions": "Klucz wspólny dla wydania 1.0 - dane testowe."},
    {"name": "Licencja Demo (TEST)", "kind": "action_only", "bundle_mode": "pool", "price_usd": Decimal("5.00"),
     "shop_visible": True, "stock": 0,
     "shop_description": "Produkt bez magazynu: towarem są akcje po dostawie (tu: brak akcji, tylko test).",
     "buyer_title": "Licencja Demo (test)", "buyer_instructions": "Produkt testowy bez treści."},
    {"name": "Produkt ukryty (TEST)", "kind": "secret_bundle", "bundle_mode": "pool", "price_usd": Decimal("99.00"),
     "shop_visible": False, "stock": 2,
     "shop_description": "Aktywny, ale niewidoczny w sklepie - nie powinien pojawić się w katalogu.",
     "buyer_title": "Ukryty (test)", "buyer_instructions": ""},
    {"name": "Produkt wycofany (TEST)", "kind": "secret_bundle", "bundle_mode": "pool", "price_usd": Decimal("1.00"),
     "shop_visible": True, "is_active": False, "stock": 0,
     "shop_description": "Nieaktywny - nie powinien pojawić się w katalogu mimo zaznaczonej widoczności.",
     "buyer_title": "Wycofany (test)", "buyer_instructions": ""},
]

SHOP_TEXTS = {
    "shop.title": "Sklep testowy v2test",
    "shop.intro": "Środowisko testowe za WAF-em. Wszystkie produkty są fikcyjne.",
    "shop.contact_links": "E-mail | mailto:test@example.com\nTelegram | @example_test",
}

ACTOR = "v2test-seed"


def main() -> None:
    app = create_app()
    with app.test_request_context():
        created, topped = 0, 0
        for spec in PRODUCTS:
            spec = dict(spec)
            want = spec.pop("stock")
            product = db.session.scalar(db.select(Product).where(Product.name == spec["name"]))
            if product is None:
                product = Product(**spec)
                db.session.add(product)
                db.session.flush()
                audit.record("product.created", "product", product.id, {"name": product.name}, actor_label=ACTOR)
                created += 1
            have = db.session.scalar(db.select(db.func.count(StockItem.id)).where(StockItem.product_id == product.id)) or 0
            for n in range(have, want):
                payload = delivery.bundle_payload(FAKE_KEY.replace("{n}", str(n)), f"test-passphrase-{n}",
                                                  "https://example.com/files/test.zip")
                item = delivery.add_stock(product, f"TEST-{product.id}-{n + 1}", payload)
                item.meta = {"source": ACTOR}
                topped += 1
        new_keys = sorted(k for k in SHOP_TEXTS if db.session.get(AppSetting, k) is None)
        for key in new_keys:
            db.session.add(AppSetting(key=key, value=SHOP_TEXTS[key]))
        if new_keys:  # same shape as the panel's Settings page (app/modules/admin.py)
            audit.record("settings.updated", "settings", "", {"fields": new_keys}, actor_label=ACTOR)
        db.session.commit()
        visible = db.session.scalar(db.select(db.func.count(Product.id)).where(
            Product.shop_visible.is_(True), Product.is_active.is_(True)))
        stock = db.session.scalar(db.select(db.func.count(StockItem.id)).where(StockItem.status == "available"))
        print(f"seed_hub: products created={created}, stock items added={topped}; "
              f"shop-visible active products={visible}, available stock={stock}")


if __name__ == "__main__":
    main()
