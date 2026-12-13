from datetime import timedelta
from decimal import Decimal

from app.extensions import db
from app.jobs.core import now
from app.models import Integration, Order, PaymentInvoice
from tests.test_delivery import make_product


def test_payments_panel_requires_login_and_remains_read_only(app, viewer):
    assert app.test_client().get("/payments/").status_code == 302
    result = viewer.get("/payments/")
    assert result.status_code == 200
    assert viewer.post("/payments/").status_code in {400, 405}


def test_payments_details_do_not_render_addresses_or_tokens(app, viewer):
    product = make_product(app)
    address, access_hash = "5" + "A" * 94, "6" * 64
    timestamp = now()
    with app.app_context():
        order = Order(public_ref="HB-12345678", channel="web", price_usd=Decimal("3.55"), product_id=product,
                      access_token_hash=access_hash, status="manual_review")
        integration = Integration(name="fixture payment", provider="moneropay", auth_type="none",
                                  base_url="http://moneropay:5000", status="active")
        db.session.add_all([order, integration])
        db.session.flush()
        db.session.add(PaymentInvoice(order_id=order.id, provider="moneropay", integration_id=integration.id,
                       status="manual_review", address=address, external_id=address, price_usd=Decimal("3.55"),
                       rate_usd=Decimal(75), rate_fetched_at=timestamp, amount_expected_atomic=47_333_333_334,
                       confirmations_required=10, expires_at=timestamp, watch_until=timestamp + timedelta(days=1),
                       review_reason="contract"))
        db.session.commit()
        order_id = order.id
    response = viewer.get(f"/payments/orders/{order_id}")
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert "HB-12345678" in page and "0.047333333334 XMR" in page
    assert address not in page and access_hash not in page
    assert "HB-12345678" in viewer.get("/payments/?review=1").get_data(as_text=True)
