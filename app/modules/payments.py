"""XMR payments in the panel: read-only views with narrow projections, operator actions
(`payments.manage`, `bot.manage`) and admin actions behind a fresh TOTP step (`payments.settle`,
`payments.configure`; docs/superpowers/specs/xmr/01 §5).

Every mutation is a POST with CSRF and the same-origin check (both app-wide) and is audited. The web
process never calls MoneroPay: actions that need the provider are jobs on the `payments` queue.
Step-up views follow one order: `@require(perm)` -> validate the form and the current state without
changing ORM objects -> `verify_step_up` (commits the consumed step) -> the action in its own
transaction. The HTML never carries an invoice address, a `/d/` or `/o/` token (except the one-time
reissue result) or a TOTP code.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from flask import Blueprint, Response, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user

from app.common import audit
from app.common.auth import STEP_UP_FIELD, require, verify_step_up
from app.common.errors import ApiError
from app.extensions import db
from app.jobs.core import HANDLERS, now
from app.models import AppSetting, DeliveryLink, Integration, Job, Order, PaymentEvent, PaymentInvoice, Product, User
from app.services import delivery, notify
from app.services.payments import (
    IllegalTransition,
    LimitExceeded,
    PaymentsDisabled,
    ProviderContractError,
    ledger,
    orchestrator,
    policy,
)
from app.services.payments.policy import format_xmr, node_health, payments_enabled
from app.services.providers import MONEROPAY_ID

bp = Blueprint("payments", __name__, url_prefix="/payments")
_PAGE_SIZE = 50
_MAX_ID = 1 << 63

#: Form pages guarded by a STEP_UP_PERMISSIONS permission, with the step-up action each one passes to
#: verify_step_up (tests/test_step_up.py::test_step_up_routes_complete checks that the list is complete).
STEP_UP_FORM_VIEWS = {
    "payments.settle": "payments.settle",
    "payments.reject": "payments.reject_review",
    "payments.policy_update": "payments.policy_update",
    "payments.confirm_rate": "payments.confirm_rate",
    "payments.resume_intake": "payments.resume_intake",
    "payments.bot_integration": "bot.integration_id",
}

#: Error codes a refused action may show; each has `error.<code>` in both catalogues.
_REFUSALS = frozenset({
    "payments_state_changed", "payments_disabled", "second_person_required", "fulfillment_in_progress",
    "reservation_lost", "out_of_stock", "product_inactive", "worker_action_unavailable", "intake_not_held",
    "rate_missing",
})

#: Merchant bot settings (02 §9) that `bot.manage` changes. Text is stored as typed and escaped where it
#: is shown (Jinja autoescape here; the bot escapes for Telegram). It is never stored as HTML.
BOT_FLAGS = {"bot.enabled": False, "bot.sales_enabled": True}
BOT_TEXTS = {"bot.welcome_pl": (1000, True), "bot.welcome_en": (1000, True), "bot.support_contact": (200, False)}


def _id_or_404(value: int) -> int:
    if not 0 < value < _MAX_ID:
        abort(404)
    return value


def _refusal(exc: Exception) -> tuple[str, int]:
    """Map a service refusal to an i18n error code and an HTTP status. Anything else propagates."""
    if isinstance(exc, LimitExceeded):
        return (exc.code if exc.code in _REFUSALS else "payments_state_changed"), 409
    if isinstance(exc, IllegalTransition):
        return "payments_state_changed", 409
    if isinstance(exc, PaymentsDisabled):
        return "payments_disabled", 409
    if isinstance(exc, ProviderContractError) and exc.code in ("invoice_missing", "order_missing"):
        abort(404)
    if isinstance(exc, ApiError) and exc.code in _REFUSALS:
        return exc.code, exc.status
    raise exc


_SERVICE_ERRORS = (LimitExceeded, IllegalTransition, PaymentsDisabled, ProviderContractError, ApiError)


def _flash_refusal(code: str) -> None:
    flash("error." + (code if code in _REFUSALS else "payments_state_changed"), "error")


def _actor() -> User:
    user = db.session.get(User, current_user.id)
    if user is None:
        abort(403)
    return user


def _step_up(action: str, target: str) -> None:
    """Spend one fresh TOTP step for this action (raises ApiError). Nothing may be pending here."""
    verify_step_up(_actor(), request.form.get(STEP_UP_FIELD, ""), action=action, target=target)


def _setting(key: str, default: Any) -> Any:
    row = db.session.get(AppSetting, key)
    return row.value if row is not None else default


# ── Read-only views ─────────────────────────────────────────────────────────
@bp.get("/")
@require("payments.view")
def index() -> Any:
    review = request.args.get("review") == "1"
    before = request.args.get("before", type=int)
    orders = db.select(Order.id, Order.public_ref, Product.name, Order.status, Order.created_at).join(Product)
    if review:
        orders = orders.where(Order.status == "manual_review")
    if before is not None and 0 < before < _MAX_ID:
        orders = orders.where(Order.id < before)
    rows = db.session.execute(orders.order_by(Order.id.desc()).limit(_PAGE_SIZE + 1)).all()
    return render_template("payments/index.html", orders=rows[:_PAGE_SIZE], review=review,
                           before=rows[_PAGE_SIZE - 1].id if len(rows) > _PAGE_SIZE else None,
                           enabled=payments_enabled(), health=node_health(now()),
                           network=current_app.config["MONERO_NETWORK"])


def _detail_context(order_id: int) -> dict[str, Any]:
    order = db.session.execute(db.select(
        Order.id, Order.public_ref, Product.name, Order.status, Order.created_at, Order.flags,
        Order.delivery_link_id, Order.fulfill_job_id,
    ).join(Product).where(Order.id == order_id)).one_or_none()
    if order is None:
        abort(404)
    invoice = db.session.execute(db.select(
        PaymentInvoice.id, PaymentInvoice.status, PaymentInvoice.amount_expected_atomic,
        PaymentInvoice.amount_received_atomic, PaymentInvoice.amount_confirmed_atomic, PaymentInvoice.review_reason,
        PaymentInvoice.last_checked_at, PaymentInvoice.flags,
    ).where(PaymentInvoice.order_id == order_id).order_by(PaymentInvoice.id.desc()).limit(1)).one_or_none()
    history = db.session.execute(db.select(
        PaymentEvent.kind, PaymentEvent.from_status, PaymentEvent.to_status, PaymentEvent.created_at,
    ).where(PaymentEvent.order_id == order_id).order_by(PaymentEvent.id.desc()).limit(_PAGE_SIZE)).all()
    link_status = db.session.scalar(db.select(DeliveryLink.status).where(DeliveryLink.id == order.delivery_link_id)) \
        if order.delivery_link_id is not None else None
    job_status = db.session.scalar(db.select(Job.status).where(Job.id == order.fulfill_job_id)) \
        if order.fulfill_job_id is not None else None
    actions = {"cancel": False, "fulfill": False, "reissue": False, "settle": False, "reject": False}
    if invoice is not None:
        actions["cancel"] = (invoice.status == "pending" and order.status == "awaiting_payment"
                             and not invoice.amount_received_atomic)
        actions["settle"] = invoice.status in ("underpaid", "manual_review") or (
            invoice.status == "confirming" and "witness_pending" in (invoice.flags or ()))
        actions["reject"] = invoice.status in ("underpaid", "manual_review") and order.status not in ("paid", "fulfilled")
    actions["fulfill"] = order.delivery_link_id is None and (
        (order.status == "paid" and job_status not in ("queued", "running"))
        or (order.status == "manual_review" and invoice is not None and invoice.status == "confirmed"))
    actions["reissue"] = (order.status == "fulfilled" and link_status in ("expired", "revoked")
                          and bool({"delivery_expired", "delivery_revoked"} & set(order.flags or ())))
    held = ledger.suspense_credit(invoice.id) if invoice is not None else 0
    return {"order": order, "invoice": invoice, "history": history, "format_xmr": format_xmr,
            "link_status": link_status, "job_status": job_status, "actions": actions, "held": held,
            "settle_reasons": orchestrator.SETTLE_REASONS}


def _render_detail(order_id: int, *, errors: dict[str, str] | None = None, values: dict[str, str] | None = None,
                   form: str = "", status: int = 200) -> Any:
    return render_template("payments/detail.html", errors=errors or {}, values=values or {}, form=form,
                           **_detail_context(order_id)), status


@bp.get("/orders/<int:order_id>")
@require("payments.view")
def detail(order_id: int) -> Any:
    return _render_detail(_id_or_404(order_id))


def _settings_context() -> dict[str, Any]:
    bot_values = {key: _setting(key, default) for key, default in BOT_FLAGS.items()}
    bot_values |= {key: str(_setting(key, "") or "") for key in BOT_TEXTS}
    integrations = db.session.execute(db.select(Integration.id, Integration.name).where(
        Integration.provider == "telegram_bot", Integration.status == "active").order_by(Integration.name)).all()
    return {"policy_values": policy.to_form(policy.load()), "policy_fields": policy.FIELDS,
            "editable": policy.editable, "rate": policy.stored_rate(), "pause_reason": policy.manual_pause_reason(),
            "health": node_health(now()), "bot_values": bot_values, "bot_limits": BOT_TEXTS,
            "bot_integration_id": _setting("bot.integration_id", None), "bot_integrations": integrations}


def _render_settings(*, errors: dict[str, str] | None = None, form: str = "", overrides: dict[str, Any] | None = None,
                     status: int = 200) -> Any:
    context = _settings_context()
    if overrides:
        target = "bot_values" if form == "bot" else "policy_values"
        context[target] = {**context[target], **overrides}
    return render_template("payments/settings.html", errors=errors or {}, form=form, **context), status


@bp.get("/settings")
@require("payments.view")
def settings() -> Any:
    return _render_settings()


@bp.get("/provider")
@require("payments.view")
def provider() -> Any:
    """MoneroPay as recorded, read-only. The worker uses its deployment-owned MONEROPAY_URL."""
    rows = db.session.execute(db.select(
        Integration.name, Integration.base_url, Integration.status, Integration.last_tested_at,
        Integration.last_test_ok, Integration.last_test_message,
    ).where(Integration.provider == MONEROPAY_ID).order_by(Integration.id)).all()
    tests = db.session.execute(db.select(Job.id, Job.status, Job.queued_at).where(Job.type == "payments.provider_test")
                               .order_by(Job.id.desc()).limit(5)).all()
    return render_template("payments/provider.html", integrations=rows, tests=tests,
                           process_url=current_app.config.get("MONEROPAY_URL", ""),
                           can_test="payments.provider_test" in HANDLERS)


# ── 8.3 operator actions ────────────────────────────────────────────────────
def _back(order_id: int) -> Any:
    return redirect(url_for("payments.detail", order_id=order_id))


@bp.post("/invoices/<int:invoice_id>/cancel")
@require("payments.manage")
def cancel_invoice(invoice_id: int) -> Any:
    invoice = db.session.get(PaymentInvoice, _id_or_404(invoice_id)) or abort(404)
    order_id = invoice.order_id
    try:
        orchestrator.request_cancel(invoice_id, actor=_actor())
    except _SERVICE_ERRORS as exc:
        _flash_refusal(_refusal(exc)[0])
        return _back(order_id)
    flash("payments.flash.cancel_requested", "success")
    return _back(order_id)


@bp.post("/orders/<int:order_id>/fulfill")
@require("payments.manage")
def retry_fulfillment(order_id: int) -> Any:
    _id_or_404(order_id)
    try:
        orchestrator.retry_fulfillment(order_id, actor=_actor())
    except _SERVICE_ERRORS as exc:
        _flash_refusal(_refusal(exc)[0])
        return _back(order_id)
    flash("payments.flash.fulfillment_queued", "success")
    return _back(order_id)


@bp.post("/orders/<int:order_id>/reissue")
@require("payments.manage")
def reissue_link(order_id: int) -> Any:
    _id_or_404(order_id)
    try:
        link, token = orchestrator.reissue_link(order_id, actor=_actor())
    except _SERVICE_ERRORS as exc:
        _flash_refusal(_refusal(exc)[0])
        return _back(order_id)
    # The raw token exists only in this response (like a newly created link).
    response = Response(render_template("payments/reissued.html", link=link, url=delivery.public_url(token),
                                        order_id=order_id))
    response.headers["Cache-Control"] = "no-store"
    return response


def _bot_form(form) -> tuple[dict[str, Any], dict[str, str]]:
    values: dict[str, Any] = {key: form.get(key) == "1" for key in BOT_FLAGS}
    errors: dict[str, str] = {}
    for key, (limit, multiline) in BOT_TEXTS.items():
        text = (form.get(key) or "").replace("\r\n", "\n").strip()
        values[key] = text
        if len(text) > limit:
            errors[key] = "too_long"
        elif any((ord(ch) < 32 and not (multiline and ch == "\n")) or ord(ch) == 127 for ch in text):
            errors[key] = "invalid_format"
    return values, errors


@bp.post("/settings/bot")
@require("bot.manage")
def bot_settings() -> Any:
    values, errors = _bot_form(request.form)
    if errors:
        return _render_settings(errors=errors, form="bot", overrides=values, status=422)
    changed = []
    for key, value in values.items():
        if _setting(key, BOT_FLAGS.get(key, "")) != value or db.session.get(AppSetting, key) is None:
            db.session.merge(AppSetting(key=key, value=value, updated_at=datetime.now(timezone.utc)))
            changed.append(key)
    if changed:
        audit.record("bot.settings_updated", "bot", "", {"fields": sorted(changed)})  # names, never the text
    db.session.commit()
    flash("flash.saved", "success")
    return redirect(url_for("payments.settings"))


@bp.post("/provider/test")
@require("payments.manage")
def provider_test() -> Any:
    if "payments.provider_test" not in HANDLERS:
        _flash_refusal("worker_action_unavailable")
        return redirect(url_for("payments.provider"))
    try:
        orchestrator.request_provider_test(actor=_actor())
    except ApiError as exc:
        _flash_refusal(_refusal(exc)[0])
        return redirect(url_for("payments.provider"))
    flash("flash.job_queued", "success")
    return redirect(url_for("payments.provider"))


# ── 8.4 admin actions with step-up ──────────────────────────────────────────
def _invoice_or_404(invoice_id: int) -> tuple[Order, PaymentInvoice]:
    invoice = db.session.get(PaymentInvoice, _id_or_404(invoice_id))
    if invoice is None:
        abort(404)
    order = db.session.get(Order, invoice.order_id)
    assert order is not None
    return order, invoice


@bp.post("/invoices/<int:invoice_id>/settle")
@require("payments.settle")
def settle(invoice_id: int) -> Any:
    order, invoice = _invoice_or_404(invoice_id)
    order_id = order.id
    reason = request.form.get("reason", "")
    comment = request.form.get("comment", "")
    values = {"reason": reason, "comment": comment}
    errors: dict[str, str] = {}
    if reason not in orchestrator.SETTLE_REASONS:
        errors["reason"] = "invalid_choice"
    problem = orchestrator.comment_problem(comment)
    if problem:
        errors["comment"] = problem
    if errors:
        return _render_detail(order_id, errors=errors, values=values, form="settle", status=422)
    code = orchestrator.settlement_problem(order, invoice, reason) if payments_enabled() else "payments_disabled"
    if code is None and "payments.settle_manually" not in HANDLERS:
        code = "worker_action_unavailable"
    if code is not None:
        return _render_detail(order_id, errors={"form": code}, values=values, form="settle", status=409)
    db.session.rollback()  # reads only so far; the step-up commits its own record
    try:
        _step_up("payments.settle", f"invoice:{invoice_id}")
    except ApiError as exc:
        return _render_detail(order_id, errors={STEP_UP_FIELD: exc.code}, values=values, form="settle",
                              status=exc.status)
    try:
        orchestrator.request_settlement(invoice_id, actor=_actor(), comment=comment, reason=reason)
    except _SERVICE_ERRORS as exc:
        code, status = _refusal(exc)
        return _render_detail(order_id, errors={"form": code}, values=values, form="settle", status=status)
    flash("payments.flash.settle_requested", "success")
    return _back(order_id)


@bp.post("/invoices/<int:invoice_id>/reject")
@require("payments.settle")
def reject(invoice_id: int) -> Any:
    order, invoice = _invoice_or_404(invoice_id)
    order_id = order.id
    comment = request.form.get("comment", "")
    values = {"comment": comment}
    problem = orchestrator.comment_problem(comment)
    if problem:
        return _render_detail(order_id, errors={"comment": problem}, values=values, form="reject", status=422)
    code = orchestrator.reject_problem(order, invoice)
    if code is not None:
        return _render_detail(order_id, errors={"form": code}, values=values, form="reject", status=409)
    db.session.rollback()
    try:
        _step_up("payments.reject_review", f"invoice:{invoice_id}")
    except ApiError as exc:
        return _render_detail(order_id, errors={STEP_UP_FIELD: exc.code}, values=values, form="reject",
                              status=exc.status)
    try:
        orchestrator.reject_review(invoice_id, actor=_actor(), comment=comment)
    except _SERVICE_ERRORS as exc:
        code, status = _refusal(exc)
        return _render_detail(order_id, errors={"form": code}, values=values, form="reject", status=status)
    flash("payments.flash.review_rejected", "success")
    return _back(order_id)


def _policy_echo() -> dict[str, str]:
    """What the admin typed into the policy form, for re-display (policy fields only, never the code)."""
    return {key: request.form.get(key, "") for key in policy.FIELDS if key in request.form}


@bp.post("/settings/policy")
@require("payments.configure")
def policy_update() -> Any:
    changes, errors = policy.parse_form(request.form, policy.load())
    if errors:
        return _render_settings(errors=errors, form="policy", overrides=_policy_echo(), status=422)
    if not changes:
        flash("payments.flash.policy_unchanged", "info")
        return redirect(url_for("payments.settings"))
    db.session.rollback()
    try:
        _step_up("payments.policy_update", ",".join(sorted(changes)))
    except ApiError as exc:
        return _render_settings(errors={STEP_UP_FIELD: exc.code}, form="policy", overrides=_policy_echo(),
                                status=exc.status)
    policy.update(changes, actor=_actor())
    db.session.commit()
    flash("flash.saved", "success")
    return redirect(url_for("payments.settings"))


@bp.post("/settings/rate")
@require("payments.configure")
def confirm_rate() -> Any:
    try:
        manual = policy.parse_manual_rate(request.form.get("manual_rate", ""))
    except ValueError:
        return _render_settings(errors={"manual_rate": "invalid_number"}, form="rate", status=422)
    if manual is None and policy.stored_rate() is None:
        return _render_settings(errors={"form": "rate_missing"}, form="rate", status=409)
    db.session.rollback()
    try:
        _step_up("payments.confirm_rate", "manual" if manual is not None else "fetched")
    except ApiError as exc:
        return _render_settings(errors={STEP_UP_FIELD: exc.code}, form="rate", status=exc.status)
    policy.confirm_rate(actor=_actor(), manual_rate=manual)
    db.session.commit()
    flash("payments.flash.rate_confirmed", "success")
    return redirect(url_for("payments.settings"))


@bp.post("/settings/resume")
@require("payments.configure")
def resume_intake() -> Any:
    if policy.manual_pause_reason() is None:
        return _render_settings(errors={"form": "intake_not_held"}, form="resume", status=409)
    db.session.rollback()
    try:
        _step_up("payments.resume_intake", "node_state")
    except ApiError as exc:
        return _render_settings(errors={STEP_UP_FIELD: exc.code}, form="resume", status=exc.status)
    try:
        policy.resume_intake(actor=_actor())
    except LimitExceeded as exc:
        db.session.rollback()
        return _render_settings(errors={"form": _refusal(exc)[0]}, form="resume", status=409)
    db.session.commit()
    flash("payments.flash.intake_resumed", "success")
    return redirect(url_for("payments.settings"))


@bp.post("/settings/bot-integration")
@require("payments.configure")
def bot_integration() -> Any:
    """Choose the bot token (= the bot's identity, 02 §9): admin, step-up, audit and alert."""
    raw = (request.form.get("bot.integration_id") or "").strip()
    integration_id: int | None = None
    if raw:
        integration_id = int(raw) if raw.isdigit() and 0 < int(raw) < _MAX_ID else 0
        valid = db.session.scalar(db.select(Integration.id).where(
            Integration.id == integration_id, Integration.provider == "telegram_bot", Integration.status == "active"))
        if valid is None:
            return _render_settings(errors={"bot.integration_id": "invalid_choice"}, form="bot_integration",
                                    status=422)
    db.session.rollback()
    try:
        _step_up("bot.integration_id", str(integration_id or ""))
    except ApiError as exc:
        return _render_settings(errors={STEP_UP_FIELD: exc.code}, form="bot_integration", status=exc.status)
    actor = _actor()
    if integration_id is None:
        db.session.execute(db.delete(AppSetting).where(AppSetting.key == "bot.integration_id"))
    else:
        db.session.merge(AppSetting(key="bot.integration_id", value=integration_id,
                                    updated_at=datetime.now(timezone.utc)))
    audit.record("bot.integration_changed", "bot", "", {"integration_id": integration_id}, actor=actor)
    notify.open_alert("bot_identity", None, "Merchant bot identity changed",
                      "An administrator selected a different Telegram bot integration.", "critical")
    db.session.commit()
    flash("flash.saved", "success")
    return redirect(url_for("payments.settings"))
