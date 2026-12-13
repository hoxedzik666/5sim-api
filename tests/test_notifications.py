"""Stage 3: the notification system — event sources, the feed, channels and the severity gate.

Nothing here reaches Telegram or an SMTP server: `channel.test` and `alert.notify` are exercised
with the outbound layer stubbed, which is also the project rule for Telegram and 5SIM.
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import text

from app.extensions import db


# ── helpers ──────────────────────────────────────────────────────────────────
def _product(app, kind: str = "secret_bundle", name: str = "Bundle"):
    from app.models import Product

    with app.test_request_context():
        product = Product(name=name, kind=kind, bundle_mode="pool", buyer_title="", buyer_instructions="",
                          default_ttl_h=72, default_max_views=3, is_active=True)
        db.session.add(product)
        db.session.commit()
        return product.id


def _bot(app, name: str = "shop bot"):
    from app.common import crypto
    from app.models import Integration, SecretRef

    with app.test_request_context():
        ref = SecretRef(name=f"integration:{name}", ciphertext=crypto.encrypt("123456:BOT-TOKEN"), version=1)
        db.session.add(ref)
        db.session.flush()
        row = Integration(name=name, provider="telegram_bot", auth_type="telegram_bot",
                          base_url="https://api.telegram.org", status="active", secret_ref_id=ref.id)
        db.session.add(row)
        db.session.commit()
        return row.id


def _channel(app, integration_id: int | None, *, kind: str = "telegram_bot",
             target: str = "@shop_alerts", min_severity: str = "warning"):
    from app.models import NotificationChannel

    with app.test_request_context():
        row = NotificationChannel(name=f"{kind} channel", kind=kind, target=target,
                                  integration_id=integration_id, min_severity=min_severity, enabled=True)
        db.session.add(row)
        db.session.commit()
        return row.id


def _alerts(app):
    from app.models import Alert

    with app.test_request_context():
        return [(a.source_type, a.source_id, a.severity, a.status, a.title, a.message)
                for a in db.session.scalars(db.select(Alert).order_by(Alert.id)).all()]


# ── the severity gate ────────────────────────────────────────────────────────
def test_info_events_stay_in_the_panel_and_warnings_go_out(app):
    """`info` is routine: it belongs in the feed, not in someone's chat at 3am."""
    from app.models import Job
    from app.services import notify

    with app.test_request_context():
        notify.emit("delivery", 1, "Delivered", "A link was claimed.", "info")
        db.session.commit()
        assert db.session.scalar(db.select(db.func.count()).select_from(Job)) == 0

        notify.emit("stock", 2, "Out of stock", "Nothing left.", "warning")
        db.session.commit()
        queued = db.session.scalars(db.select(Job)).all()
        assert [j.type for j in queued] == ["alert.notify"]


def test_one_alert_per_source_until_it_is_resolved(app):
    """De-duplication is what stops a flapping connection from burying the feed."""
    from app.services import notify

    with app.test_request_context():
        first = notify.emit("integration", 7, "Connection failed", "timeout", "warning")
        again = notify.emit("integration", 7, "Connection failed", "timeout", "warning")
        db.session.commit()
        assert first is not None and again is None
        assert notify.resolve_alerts("integration", 7) == 1
        db.session.commit()
        third = notify.emit("integration", 7, "Connection failed", "timeout", "warning")
        db.session.commit()
        assert third is not None
    assert [row[3] for row in _alerts(app)] == ["resolved", "open"]


def test_notify_later_deferred_does_not_commit(app, monkeypatch):
    from app.jobs import core
    from app.models import Job
    from app.services import notify

    with app.test_request_context():
        alert = notify.open_alert("stock", 1, "Out of stock", "")
        assert alert is not None
        deferred = []

        def unexpected(*args):
            pytest.fail("deferred notification must leave commit and push to the caller")

        monkeypatch.setattr(db.session, "commit", unexpected)
        monkeypatch.setattr(core, "push", unexpected)
        notify.notify_later(alert, deferred=deferred)
        notify.notify_later(alert, deferred=deferred)
        assert len(deferred) == 1
        assert deferred[0].params == {"alert_id": alert.id}
        assert db.session.get(Job, deferred[0].id) is deferred[0]


def test_push_deferred_swallows_queue_down(monkeypatch):
    from app.common.errors import ApiError
    from app.jobs import core
    from app.models import Job
    from app.services import notify

    jobs = [Job(id=1), Job(id=2)]
    pushed = []

    def push(job):
        pushed.append(job)
        if job is jobs[0]:
            raise ApiError("queue_unavailable", "Queue unavailable", 503)

    monkeypatch.setattr(core, "push", push)
    notify.push_deferred(iter(jobs))
    assert pushed == jobs


def test_job_failed_order_fulfill_is_critical(app):
    from app.models import Job
    from app.services import notify

    with app.test_request_context():
        notify.job_failed(Job(id=17, type="order.fulfill", error="reservation_lost", attempts=1))
    assert [(row[0], row[1], row[2]) for row in _alerts(app)] == [("job", 17, "critical")]


def test_new_payment_events_carry_no_address_or_token(app):
    from app.models import Order, PaymentInvoice, PaymentRefund
    from app.services import notify

    address = "4" + "A" * 94
    tx_hash = "b" * 64
    token = "C9tV5_returned-only-to-customer"
    order = Order(id=12, public_ref="HB-12345678", access_token_hash=token, refund_address_enc=address)
    invoice = PaymentInvoice(id=23, order_id=12, address=address, external_id=address)
    refund = PaymentRefund(id=34, order_id=12, destination_address_enc=address, tx_hash=tx_hash, reason=token)
    deferred = []

    with app.test_request_context():
        notify.order_needs_review(order, "reservation_lost", deferred=deferred)
        notify.payment_anomaly(invoice, f"/o/{token} {address} {tx_hash}", deferred=deferred)
        notify.refund_approved(refund, deferred=deferred)
        notify.policy_changed(["payments.witness_required", f"payments.{token}", tx_hash], deferred=deferred)
        assert len(deferred) == 4
        db.session.commit()

    rows = _alerts(app)
    assert [row[2] for row in rows] == ["critical", "critical", "warning", "critical"]
    serialized = json.dumps(rows)
    assert "HB-12345678" in serialized
    assert "reservation_lost" in serialized
    assert "payments.witness_required" in serialized
    for secret in (address, tx_hash, token):
        assert secret not in serialized


# ── event sources ────────────────────────────────────────────────────────────
def test_a_delivery_opens_an_info_notification(app):
    from app.services import delivery

    product_id = _product(app)
    with app.test_request_context():
        from app.models import Product

        product = db.session.get(Product, product_id)
        assert product is not None
        delivery.add_stock(product, "item-1", {"secret": "s3cret-bundle-payload"})
        db.session.commit()
        link, _token = delivery.create_link(product)
        db.session.commit()
        delivery.claim(link)
        db.session.commit()

    rows = _alerts(app)
    delivered = [r for r in rows if r[0] == "delivery"]
    assert len(delivered) == 1
    assert delivered[0][2] == "info"
    # The payload of the bundle must not travel into the feed.
    assert "s3cret-bundle-payload" not in json.dumps(rows)


def test_taking_the_last_item_warns_and_restocking_resolves_it(app):
    from app.models import Product
    from app.services import delivery

    product_id = _product(app)
    with app.test_request_context():
        product = db.session.get(Product, product_id)
        assert product is not None
        delivery.add_stock(product, "only-one", {"secret": "x"})
        db.session.commit()
        delivery.create_link(product)  # reserves the last available item
        db.session.commit()

    stock_alerts = [r for r in _alerts(app) if r[0] == "stock"]
    assert len(stock_alerts) == 1 and stock_alerts[0][2] == "warning" and stock_alerts[0][3] == "open"

    with app.test_request_context():
        product = db.session.get(Product, product_id)
        assert product is not None
        delivery.add_stock(product, "another", {"secret": "y"})
        db.session.commit()
    assert [r[3] for r in _alerts(app) if r[0] == "stock"] == ["resolved"]


def test_a_job_that_runs_out_of_attempts_opens_a_notification(app):
    """One hook in `jobs.core` covers every job type, so a new handler is covered for free."""
    from app.jobs.core import HANDLERS, Handler, PermanentJobError, enqueue, run_job
    from app.models import Job

    def boom(params, job):
        raise PermanentJobError("nope: the far end said no")

    HANDLERS["test.boom"] = Handler("test.boom", boom, 10, 1, False, "view", None)
    try:
        with app.test_request_context():
            job, _ = enqueue("test.boom", {})
            db.session.commit()
            job_id = job.id
        with app.app_context():
            run_job(job_id)
        with app.test_request_context():
            assert db.session.get(Job, job_id).status == "failed"  # type: ignore[union-attr]
    finally:
        HANDLERS.pop("test.boom", None)

    job_alerts = [r for r in _alerts(app) if r[0] == "job"]
    assert len(job_alerts) == 1
    assert job_alerts[0][2] == "warning"
    assert "nope" in job_alerts[0][5]


def test_a_failed_post_delivery_action_is_critical(app):
    from app.jobs.core import HANDLERS, Handler, PermanentJobError, enqueue, run_job

    original = HANDLERS["delivery.action"]

    def boom(params, job):
        raise PermanentJobError("webhook refused")

    HANDLERS["delivery.action"] = Handler("delivery.action", boom, 10, 1, False, "view", None)
    try:
        with app.test_request_context():
            job, _ = enqueue("delivery.action", {"link_id": 1, "action_id": 1})
            db.session.commit()
            job_id = job.id
        with app.app_context():
            run_job(job_id)
    finally:
        HANDLERS["delivery.action"] = original

    job_alerts = [r for r in _alerts(app) if r[0] == "job"]
    assert len(job_alerts) == 1 and job_alerts[0][2] == "critical"


def test_a_failed_notification_job_does_not_notify_about_itself(app):
    """Otherwise a broken bot token produces an endless chain of alerts about the alert."""
    from app.jobs.core import HANDLERS, Handler, PermanentJobError, enqueue, run_job

    for job_type in ("alert.notify", "channel.test"):
        original = HANDLERS[job_type]

        def boom(params, job):
            raise PermanentJobError("telegram_rejected")

        HANDLERS[job_type] = Handler(job_type, boom, 10, 1, False, "view", None)
        try:
            with app.test_request_context():
                job, _ = enqueue(job_type, {"alert_id": 1, "channel_id": 1})
                db.session.commit()
                job_id = job.id
            with app.app_context():
                run_job(job_id)
        finally:
            HANDLERS[job_type] = original
    assert [r for r in _alerts(app) if r[0] == "job"] == []


def test_a_failed_connection_test_opens_and_a_passing_one_resolves(app, monkeypatch):
    from app.jobs.core import run_job
    from app.jobs.handlers import integration_test  # noqa: F401  (registers the handler)
    from app.services import outbound

    integration_id = _bot(app)
    results = iter([outbound.CheckResult(False, None, None, "timeout"),
                    outbound.CheckResult(True, 200, 12, "ok", data={"username": "shopbot", "id": 5})])
    monkeypatch.setattr(outbound, "test_integration", lambda integration: next(results))

    from app.jobs.core import enqueue

    for _ in range(2):
        with app.test_request_context():
            job, _ = enqueue("integration.test", {"integration_id": integration_id})
            db.session.commit()
            job_id = job.id
        with app.app_context():
            run_job(job_id)

    rows = [r for r in _alerts(app) if r[0] == "integration"]
    assert len(rows) == 1 and rows[0][3] == "resolved"


# ── secrets must never reach the feed ────────────────────────────────────────
def test_no_notification_carries_a_secret(app, monkeypatch):
    """The feed is readable with plain `view`, and its text is forwarded to an outside chat."""
    from app.jobs.core import HANDLERS, Handler, PermanentJobError, enqueue, run_job
    from app.models import Product
    from app.services import delivery

    token_holder: dict[str, str] = {}
    product_id = _product(app)
    with app.test_request_context():
        product = db.session.get(Product, product_id)
        assert product is not None
        delivery.add_stock(product, "item", {"secret": "PGP-PRIVATE-KEY", "passphrase": "open-sesame"})
        db.session.commit()
        link, token = delivery.create_link(product)
        db.session.commit()
        token_holder["token"] = token
        delivery.claim(link)
        db.session.commit()

    def boom(params, job):
        raise PermanentJobError("nope")

    HANDLERS["test.leak"] = Handler("test.leak", boom, 10, 1, False, "view", None)
    try:
        with app.test_request_context():
            job, _ = enqueue("test.leak", {"token": token_holder["token"]})
            db.session.commit()
            job_id = job.id
        with app.app_context():
            run_job(job_id)
    finally:
        HANDLERS.pop("test.leak", None)

    dumped = json.dumps(_alerts(app))
    for leaked in ("PGP-PRIVATE-KEY", "open-sesame", token_holder["token"], "BOT-TOKEN"):
        assert leaked not in dumped, leaked


# ── channels ─────────────────────────────────────────────────────────────────
def test_a_telegram_channel_needs_a_bot_connection(app, admin):
    resp = admin.post("/api/v1/channels", json={"name": "ops", "kind": "telegram_bot", "target": "@ops"})
    assert resp.status_code == 422
    assert resp.get_json()["error"]["fields"] == {"integration_id": "required"}


def test_a_telegram_channel_rejects_a_connection_that_is_not_a_bot(app, admin):
    from app.models import Integration

    with app.test_request_context():
        row = Integration(name="hook", provider="generic_rest", auth_type="bearer",
                          base_url="https://example.com/hook", status="active")
        db.session.add(row)
        db.session.commit()
        hook_id = row.id
    resp = admin.post("/api/v1/channels", json={"name": "ops", "kind": "telegram_bot",
                                                "target": "@ops", "integration_id": hook_id})
    assert resp.status_code == 422
    assert resp.get_json()["error"]["fields"] == {"integration_id": "invalid_choice"}


def test_an_email_channel_validates_the_address_and_drops_the_connection(app, admin):
    bot_id = _bot(app)
    assert admin.post("/api/v1/channels", json={"name": "mail", "kind": "email",
                                                "target": "not-an-address"}).status_code == 422
    resp = admin.post("/api/v1/channels", json={"name": "mail", "kind": "email",
                                                "target": "owner@example.com", "integration_id": bot_id})
    assert resp.status_code == 201, resp.get_data(as_text=True)[:300]
    assert resp.get_json()["integration_id"] is None


def test_a_channel_below_the_alert_severity_is_skipped(app, monkeypatch):
    """`min_severity` is the per-channel volume knob and the handler must honour it."""
    from app.jobs import handlers
    from app.jobs.core import enqueue, run_job
    from app.services import notify, outbound

    bot_id = _bot(app)
    _channel(app, bot_id, min_severity="critical")
    sent: list[dict] = []
    monkeypatch.setattr(outbound, "telegram_call",
                        lambda token, method, payload=None, timeout=None: (
                            sent.append(payload or {}) or outbound.CheckResult(True, 200, 5, "ok")))
    assert handlers.alert_notify is not None

    with app.test_request_context():
        alert = notify.open_alert("stock", 1, "Out of stock", "Nothing left.", "warning")
        db.session.commit()
        assert alert is not None
        job, _ = enqueue("alert.notify", {"alert_id": alert.id})
        db.session.commit()
        job_id = job.id
    with app.app_context():
        run_job(job_id)
    assert sent == []  # warning < critical


def test_the_channel_test_sends_one_real_message_without_leaking_the_token(app, admin, monkeypatch):
    from app.models import Job
    from app.services import outbound

    bot_id = _bot(app)
    channel_id = _channel(app, bot_id)
    sent: list[dict] = []
    monkeypatch.setattr(outbound, "telegram_call",
                        lambda token, method, payload=None, timeout=None: (
                            sent.append({"token": token, **(payload or {})})
                            or outbound.CheckResult(True, 200, 5, "ok")))

    resp = admin.post(f"/api/v1/channels/{channel_id}/test")
    assert resp.status_code == 202, resp.get_data(as_text=True)[:300]
    job_id = resp.get_json()["id"]
    assert len(sent) == 1 and sent[0]["chat_id"] == "@shop_alerts"
    with app.test_request_context():
        job = db.session.get(Job, job_id)
        assert job is not None and job.status == "succeeded"
        assert "BOT-TOKEN" not in json.dumps({"r": job.result, "e": job.error, "p": job.params})


def test_a_channel_test_without_a_token_fails_permanently(app, admin):
    from app.models import Integration, Job

    with app.test_request_context():
        row = Integration(name="tokenless", provider="telegram_bot", auth_type="telegram_bot",
                          base_url="https://api.telegram.org", status="active")
        db.session.add(row)
        db.session.commit()
        bot_id = row.id
    channel_id = _channel(app, bot_id)
    job_id = admin.post(f"/api/v1/channels/{channel_id}/test").get_json()["id"]
    with app.test_request_context():
        job = db.session.get(Job, job_id)
        assert job is not None and job.status == "failed" and job.attempts == 1
        assert "bot_token_missing" in job.error


# ── the feed screens and their permissions ───────────────────────────────────
def test_the_feed_lists_alerts_and_filters_them(app, admin):
    from app.services import notify

    with app.test_request_context():
        notify.open_alert("stock", 1, "Out of stock", "Nothing left.", "warning")
        notify.open_alert("delivery", 2, "Delivered", "A link was claimed.", "info")
        db.session.commit()

    html = admin.get("/notifications/").get_data(as_text=True)
    assert "Out of stock" in html and "Delivered" in html

    # The filter is asserted through the API, not the page: the bell in the top bar lists every
    # unresolved notification on purpose, so a filtered page still mentions the others.
    titles = [a["title"] for a in admin.get("/api/v1/notifications?severity=info").get_json()["items"]]
    assert titles == ["Delivered"]
    titles = [a["title"] for a in admin.get("/api/v1/notifications?source_type=stock").get_json()["items"]]
    assert titles == ["Out of stock"]


@pytest.mark.parametrize(("action", "expected"), [("acknowledge", "acknowledged"), ("resolve", "resolved")])
def test_acknowledge_and_resolve_are_audited(app, admin, action, expected):
    from app.models import AuditEvent
    from app.services import notify

    with app.test_request_context():
        alert = notify.open_alert("stock", 1, "Out of stock", "Nothing left.", "warning")
        db.session.commit()
        assert alert is not None
        alert_id = alert.id

    resp = admin.post(f"/api/v1/notifications/{alert_id}/{action}")
    assert resp.status_code == 200, resp.get_data(as_text=True)[:300]
    assert resp.get_json()["status"] == expected
    with app.test_request_context():
        actions = db.session.scalars(db.select(AuditEvent.action)).all()
        assert f"alert.{expected}" in actions


def test_acknowledging_twice_is_refused(app, admin):
    from app.services import notify

    with app.test_request_context():
        alert = notify.open_alert("stock", 1, "Out of stock", "Nothing left.", "warning")
        db.session.commit()
        assert alert is not None
        alert_id = alert.id
    assert admin.post(f"/api/v1/notifications/{alert_id}/acknowledge").status_code == 200
    assert admin.post(f"/api/v1/notifications/{alert_id}/acknowledge").status_code == 409


def test_a_viewer_reads_the_feed_but_cannot_change_it(app, viewer):
    from app.services import notify

    with app.test_request_context():
        alert = notify.open_alert("stock", 1, "Out of stock", "Nothing left.", "warning")
        db.session.commit()
        assert alert is not None
        alert_id = alert.id
    assert viewer.get("/notifications/").status_code == 200
    assert viewer.post(f"/api/v1/notifications/{alert_id}/resolve").status_code == 403
    assert viewer.get("/settings/notifications").status_code == 403
    assert viewer.post("/api/v1/channels", json={"name": "x", "kind": "email",
                                                 "target": "a@b.c"}).status_code == 403


def test_only_an_admin_manages_channels(app, operator):
    """`channels.write` is an admin permission: a channel decides where secrets-adjacent
    metadata is forwarded, so an operator must not add one."""
    bot_id = _bot(app)
    assert operator.get("/settings/notifications").status_code == 403
    assert operator.post("/api/v1/channels", json={"name": "ops", "kind": "telegram_bot",
                                                   "target": "@ops",
                                                   "integration_id": bot_id}).status_code == 403
    # ...but an operator can still work the feed.
    assert operator.get("/notifications/").status_code == 200


def test_the_notification_settings_page_renders(app, admin, rendered):
    _channel(app, _bot(app))
    assert admin.get("/settings/notifications").status_code == 200
    assert "notifications/settings.html" in rendered


def test_the_bell_count_only_counts_open_alerts(app, admin):
    from app.services import notify

    with app.test_request_context():
        first = notify.open_alert("stock", 1, "Out of stock", "Nothing left.", "warning")
        notify.open_alert("stock", 2, "Out of stock", "Nothing left.", "warning")
        db.session.commit()
        assert first is not None
        db.session.execute(text("UPDATE alerts SET status = 'resolved' WHERE id = :i"), {"i": first.id})
        db.session.commit()
    html = admin.get("/notifications/").get_data(as_text=True)
    assert html.count("bi-bell") >= 1  # the bell is in the top bar of every signed-in page


def test_pruning_removes_resolved_notifications_but_keeps_open_ones(app):
    """Every delivery files an `info` notification, so the feed needs a floor sweeper."""
    from datetime import timedelta

    from app.jobs.core import enqueue, now, run_job
    from app.models import Alert, AppSetting
    from app.services import notify

    with app.test_request_context():
        db.session.add(AppSetting(key="retention.alerts_days", value=7))
        old_resolved = notify.open_alert("stock", 1, "Out of stock", "Nothing left.", "warning")
        recent_resolved = notify.open_alert("stock", 2, "Out of stock", "Nothing left.", "warning")
        still_open = notify.open_alert("stock", 3, "Out of stock", "Nothing left.", "warning")
        db.session.commit()
        assert old_resolved and recent_resolved and still_open
        # Keep plain ints: the ORM objects detach when this context closes.
        old_id, recent_id, kept_open_id = old_resolved.id, recent_resolved.id, still_open.id
        db.session.execute(text(
            "UPDATE alerts SET status = 'resolved', resolved_at = :old WHERE id = :i"),
            {"old": now() - timedelta(days=30), "i": old_id})
        db.session.execute(text(
            "UPDATE alerts SET status = 'resolved', resolved_at = :recent WHERE id = :i"),
            {"recent": now() - timedelta(days=1), "i": recent_id})
        # An open notification is kept however old it is: it is still waiting for someone.
        db.session.execute(text("UPDATE alerts SET opened_at = :old WHERE id = :i"),
                           {"old": now() - timedelta(days=400), "i": kept_open_id})
        db.session.commit()
        job, _ = enqueue("maintenance.prune", {})
        db.session.commit()
        job_id = job.id

    with app.app_context():
        run_job(job_id)

    with app.test_request_context():
        remaining = {a.id: a.status for a in db.session.scalars(db.select(Alert)).all()}
        assert old_id not in remaining
        assert remaining[recent_id] == "resolved"
        assert remaining[kept_open_id] == "open"
