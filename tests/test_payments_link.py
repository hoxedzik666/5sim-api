"""Transactions and stock reservations for delivery links attached to payments."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import event

from app.common.errors import ApiError
from app.extensions import db
from app.jobs import core
from app.models import Alert, AuditEvent, DeliveryLink, Job, Order, PaymentEvent, Product
from app.services import delivery


def _product_and_item():
    product = Product(name="Paid bundle", kind="secret_bundle", bundle_mode="pool",
                      default_ttl_h=24, default_max_views=3, is_active=True)
    db.session.add(product)
    db.session.flush()
    item = delivery.add_stock(product, "item", {"secret": "fixture-payload"})
    return product, item


def _order(product, ref="HB-12345678"):
    order = Order(product_id=product.id, channel="web", public_ref=ref, price_usd=Decimal("10.00"), status="paid")
    db.session.add(order)
    db.session.flush()
    return order


def _reserve(item, order):
    item.status = "reserved"
    item.reserved_order_id = order.id
    db.session.flush()


def _attach(order, link):
    order.status = "fulfilled"
    order.delivery_link_id = link.id
    db.session.commit()


def test_build_link_does_not_commit(app, monkeypatch):
    with app.test_request_context():
        product, item = _product_and_item()
        db.session.commit()
        deferred = []

        def unexpected(*args):
            pytest.fail("_build_link must leave commit and push to the caller")

        monkeypatch.setattr(db.session, "commit", unexpected)
        monkeypatch.setattr(core, "push", unexpected)
        link, token = delivery._build_link(product, deferred=deferred)

        assert delivery.find_link(token).id == link.id
        assert item.reserved_link_id == link.id
        assert [job.type for job in deferred] == ["alert.notify"]
        db.session.rollback()
        assert db.session.scalar(db.select(DeliveryLink.id)) is None
        assert db.session.scalar(db.select(Alert.id)) is None
        assert db.session.scalar(db.select(Job.id)) is None


def test_create_link_single_commit_then_push(app, monkeypatch):
    with app.test_request_context():
        product, _ = _product_and_item()
        db.session.commit()
        operations = []
        monkeypatch.setattr(core, "push", lambda job: operations.append(job.type))
        session = db.session()

        def record_commit(session):
            if not session.in_nested_transaction():
                operations.append("commit")

        event.listen(session, "after_commit", record_commit)
        try:
            delivery.create_link(product)
        finally:
            event.remove(session, "after_commit", record_commit)

        assert operations == ["commit", "alert.notify"]


def test_create_link_last_item_queue_down_returns_link(app, monkeypatch):
    def queue_unavailable(*args):
        raise ConnectionError

    monkeypatch.setattr(core, "_queue", queue_unavailable)
    with app.test_request_context():
        product, item = _product_and_item()
        link, token = delivery.create_link(product)
        assert delivery.find_link(token).id == link.id
        assert item.reserved_link_id == link.id
        audit = db.session.scalar(db.select(AuditEvent).where(AuditEvent.action == "link.created"))
        assert audit.target_id == str(link.id)
        job = db.session.scalar(db.select(Job).where(Job.type == "alert.notify"))
        assert (job.status, job.error) == ("failed", "queue_unavailable")


def test_build_link_rejects_item_of_other_order(app):
    with app.test_request_context():
        product, item = _product_and_item()
        owner = _order(product)
        another = _order(product, "HB-87654321")
        _reserve(item, owner)
        deferred = []
        with pytest.raises(ApiError) as error, db.session.begin_nested():
            delivery._build_link(product, deferred=deferred, stock_item_id=item.id, order_id=another.id)

        assert (error.value.code, error.value.status) == ("reservation_lost", 409)
        assert item.reserved_order_id == owner.id
        assert item.reserved_link_id is None
        assert db.session.scalar(db.select(DeliveryLink.id)) is None
        assert deferred == []


def _order_link():
    product, item = _product_and_item()
    order = _order(product)
    _reserve(item, order)
    deferred = []
    link, _ = delivery._build_link(product, deferred=deferred, stock_item_id=item.id, order_id=order.id)
    assert (item.status, item.reserved_order_id, item.reserved_link_id) == ("reserved", None, link.id)
    assert deferred == []
    _attach(order, link)
    return product, item, order, link


def _assert_lapsed(order, item, link, flag):
    db.session.refresh(link)
    assert (link.status, link.token_enc, link.file_enc) == (flag.removeprefix("delivery_"), "", "")
    assert (item.status, item.reserved_order_id, item.reserved_link_id) == ("reserved", None, link.id)
    assert (order.status, order.flags, order.delivery_link_id) == ("fulfilled", [flag], link.id)
    payment_event = db.session.scalars(db.select(PaymentEvent).where(PaymentEvent.order_id == order.id)).one()
    assert (payment_event.kind, payment_event.data) == (f"order.{flag}", {"link_id": link.id})


def test_expire_due_keeps_order_item_reserved(app):
    with app.test_request_context():
        _, item, order, link = _order_link()
        link.expires_at = core.now() - timedelta(seconds=1)
        db.session.commit()
        assert delivery.expire_due() == 1
        assert delivery.expire_due() == 0
        _assert_lapsed(order, item, link, "delivery_expired")


def test_revoke_order_link_keeps_item(app):
    with app.test_request_context():
        _, item, order, link = _order_link()
        link.file_enc = "test-ciphertext"
        db.session.commit()
        delivery.revoke(link)
        _assert_lapsed(order, item, link, "delivery_revoked")


def test_expire_due_skips_locked_order_and_expires_other_links(app, monkeypatch):
    with app.test_request_context():
        _, item, order, order_link = _order_link()
        product, legacy_item = _product_and_item()
        monkeypatch.setattr(core, "push", lambda job: None)
        legacy_link, _ = delivery.create_link(product)
        order_link.expires_at = legacy_link.expires_at = core.now() - timedelta(seconds=1)
        db.session.commit()

        with db.engine.begin() as locker:
            locker.execute(db.select(Order.id).where(Order.id == order.id).with_for_update())
            assert delivery.expire_due() == 1
            assert (order_link.status, order.flags) == ("active", [])
            assert (legacy_link.status, legacy_item.status) == ("expired", "available")

        assert delivery.expire_due() == 1
        _assert_lapsed(order, item, order_link, "delivery_expired")


def test_build_link_reissues_same_item_once(app):
    with app.test_request_context():
        product, item, order, old_link = _order_link()
        delivery.revoke(old_link)
        deferred = []
        new_link, _ = delivery._build_link(product, deferred=deferred, stock_item_id=item.id,
                                           reissue_from_link_id=old_link.id)
        assert new_link.stock_item_id == old_link.stock_item_id
        assert item.reserved_link_id == new_link.id
        assert deferred == []

        with pytest.raises(ApiError, match="reservation") as error, db.session.begin_nested():
            delivery._build_link(product, deferred=deferred, stock_item_id=item.id, reissue_from_link_id=old_link.id)
        assert error.value.code == "reservation_lost"
        assert item.reserved_link_id == new_link.id
        audit = db.session.scalar(db.select(AuditEvent).where(
            AuditEvent.action == "link.created", AuditEvent.target_id == str(new_link.id)))
        assert audit.details["order_id"] == order.id
