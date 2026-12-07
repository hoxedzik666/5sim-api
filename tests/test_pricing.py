"""Product price in USD and its Monero equivalent (stage 4.2): the `price.refresh` job and the panel display."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.common import ui_helpers
from app.extensions import db
from app.jobs import core
from app.jobs.handlers import XMR_RATE_KEY
from app.models import AppSetting, Integration, Job, Product
from app.services import outbound
from app.services.outbound import CheckResult
from tests.test_delivery import make_product


def store_rate(app, rate: str, fetched_at: datetime) -> None:
    with app.app_context():
        db.session.merge(AppSetting(key=XMR_RATE_KEY, value={"rate": rate, "fetched_at": fetched_at.isoformat()}))
        db.session.commit()


def set_price(app, product_id: int, price: str | None) -> None:
    with app.app_context():
        db.session.get(Product, product_id).price_usd = Decimal(price) if price is not None else None
        db.session.commit()


def run_refresh(app) -> Job:
    with app.test_request_context():
        job, _ = core.enqueue("price.refresh", {})
        db.session.expire_all()
        return db.session.get(Job, job.id)


# ── price.refresh ───────────────────────────────────────────────────────────
def test_refresh_stores_the_rate_with_a_timestamp(app, monkeypatch):
    seen: list[Integration] = []

    def fake(integration):
        seen.append(integration)
        return CheckResult(True, 200, 12, "XMR/USD 150.25", data={"usd": 150.25})

    monkeypatch.setattr(outbound, "test_integration", fake)
    job = run_refresh(app)
    assert job.status == "succeeded"
    with app.app_context():
        value = db.session.get(AppSetting, XMR_RATE_KEY).value
    assert value["rate"] == "150.25"
    assert datetime.fromisoformat(value["fetched_at"]) > datetime.now(timezone.utc) - timedelta(minutes=1)
    # Without an active coingecko integration the catalogue default is used, never a stored secret.
    assert seen[0].provider == "coingecko" and seen[0].base_url == "https://api.coingecko.com/api/v3"


def test_refresh_prefers_the_owners_active_coingecko_integration(app, monkeypatch):
    with app.app_context():
        db.session.add(Integration(name="cg proxy", provider="coingecko", auth_type="none",
                                   base_url="https://cg.example.com/api/v3", status="active"))
        db.session.commit()
    seen: list[str] = []

    def fake(integration):
        seen.append(integration.base_url)
        return CheckResult(True, 200, 5, "ok", data={"usd": "99.5"})

    monkeypatch.setattr(outbound, "test_integration", fake)
    assert run_refresh(app).status == "succeeded"
    assert seen == ["https://cg.example.com/api/v3"]


def test_response_without_a_rate_fails_at_once_and_keeps_the_old_rate(app, monkeypatch):
    old = datetime.now(timezone.utc) - timedelta(hours=2)
    store_rate(app, "140", old)
    calls = []

    def fake(integration):
        calls.append(1)
        return CheckResult(False, 200, 5, "no_rate_in_response")

    monkeypatch.setattr(outbound, "test_integration", fake)
    job = run_refresh(app)
    assert job.status == "failed" and job.attempts == 1 and len(calls) == 1
    with app.app_context():
        assert db.session.get(AppSetting, XMR_RATE_KEY).value["rate"] == "140"


def test_unreachable_coingecko_is_retried(app, monkeypatch):
    calls = []

    def fake(integration):
        calls.append(1)
        return CheckResult(False, None, None, "timeout")

    monkeypatch.setattr(outbound, "test_integration", fake)
    job = run_refresh(app)
    assert job.status == "failed" and job.attempts == 3 and len(calls) == 3
    with app.app_context():
        assert db.session.get(AppSetting, XMR_RATE_KEY) is None


def test_refresh_is_a_system_job():
    from app.jobs.scheduler import SYSTEM_JOBS

    assert ("price.refresh", 3600) in SYSTEM_JOBS


# ── xmr_price ───────────────────────────────────────────────────────────────
def test_xmr_price_from_a_fresh_rate(app):
    store_rate(app, "160", datetime.now(timezone.utc) - timedelta(hours=1))
    with app.test_request_context():
        quote = ui_helpers.xmr_price(Decimal("40.00"))
    assert quote is not None and quote["amount"] == "0.2500" and quote["rate"] == "160"


def test_no_xmr_price_without_a_price_a_rate_or_with_a_stale_rate(app):
    with app.test_request_context():
        assert ui_helpers.xmr_price(None) is None
        assert ui_helpers.xmr_price(Decimal("10")) is None  # no rate stored yet
    store_rate(app, "160", datetime.now(timezone.utc) - timedelta(hours=25))
    with app.test_request_context():
        assert ui_helpers.xmr_price(Decimal("10")) is None  # older than 24 h: never shown
    for bad in ("0", "-3", "NaN", "abc"):
        store_rate(app, bad, datetime.now(timezone.utc))
        with app.test_request_context():
            assert ui_helpers.xmr_price(Decimal("10")) is None, bad


# ── Panel ───────────────────────────────────────────────────────────────────
def test_product_api_accepts_and_returns_the_price(app, admin):
    resp = admin.post("/api/v1/products", json={"name": "Priced", "kind": "action_only", "price_usd": "12.5"})
    assert resp.status_code == 201, resp.get_json()
    assert resp.get_json()["price_usd"] in ("12.50", 12.5, "12.5")
    bad = admin.post("/api/v1/products", json={"name": "Negative", "kind": "action_only", "price_usd": "-1"})
    assert bad.status_code == 422


def test_product_pages_show_usd_and_xmr_with_the_rate_date(app, admin):
    pid = make_product(app)
    set_price(app, pid, "40.00")
    store_rate(app, "160", datetime.now(timezone.utc) - timedelta(minutes=5))
    detail = admin.get(f"/products/{pid}").get_data(as_text=True)
    assert "40.00 USD" in detail and "0.2500 XMR" in detail
    listing = admin.get("/products/").get_data(as_text=True)
    assert "40.00 USD" in listing and "0.2500 XMR" in listing


def test_product_page_says_the_rate_is_unavailable_instead_of_guessing(app, admin):
    pid = make_product(app)
    set_price(app, pid, "40.00")
    detail = admin.get(f"/products/{pid}").get_data(as_text=True)
    assert "40.00 USD" in detail
    assert "XMR rate unavailable" in detail or "Kurs XMR niedostępny" in detail
    assert "0.2500" not in detail
    unpriced = make_product(app, name="Unpriced")
    assert admin.get(f"/products/{unpriced}").status_code == 200
