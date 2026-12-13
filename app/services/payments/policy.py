"""Payment settings, intake health and exact XMR quotes."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import ROUND_CEILING, ROUND_DOWN, Context, Decimal, DecimalException, localcontext
from fractions import Fraction
from typing import Any

from flask import current_app

from app.common import audit
from app.extensions import db
from app.models import AppSetting, Product, User
from app.services import notify
from app.services.payments import LimitExceeded, PaymentsDisabled, RateUnavailable
from app.services.payments.chain.types import NodeHealth

XMR_RATE_KEY = "price.xmr_usd"
NODE_STATE_KEY = "payments.node_state"
ATOMIC_PER_XMR = 10**12
MAX_BIGINT = 2**63 - 1
NODE_STATE_MAX_AGE = timedelta(minutes=3)
NODE_STATUSES = ("healthy", "lagging", "unreachable", "unsynced", "forked", "unknown")


@dataclass(frozen=True)
class Policy:
    confirmations_required: int = 10
    invoice_ttl: timedelta = timedelta(minutes=30)
    late_watch: timedelta = timedelta(days=7)
    underpay_tolerance_atomic: int = 0
    max_rate_age: timedelta = timedelta(minutes=15)
    max_rate_jump_pct: int = 20
    late_payment_policy: str = "manual_review"
    max_open_invoices: int = 50
    max_open_invoices_per_customer: int = 3
    max_reserved_pct_per_product: int = 50
    order_link_ttl_h: int = 720
    sell_telegram_accounts: bool = False
    witness_required: bool = True
    witness_min_agree: int = 1
    witness_max_age: timedelta = timedelta(seconds=300)
    witness_retry: timedelta = timedelta(seconds=120)
    witness_pending_alert: timedelta = timedelta(minutes=15)
    expiry_requires_healthy: timedelta = timedelta(seconds=300)
    witness_txhash_lookup: str = "tor_only"
    node_max_lag_blocks: int = 5


@dataclass(frozen=True)
class Rate:
    rate_usd: Decimal
    fetched_at: datetime


@dataclass(frozen=True)
class _Field:
    attr: str
    lo: int = 0
    hi: int = 0
    unit: timedelta | None = None
    choices: tuple[str | bool, ...] = ()

    def value(self, raw: Any, *, strict: bool = False) -> Any:
        default = getattr(DEFAULT_POLICY, self.attr)
        if self.choices:
            if type(raw) is type(default) and raw in self.choices:
                return raw
        elif type(raw) is int and (self.lo <= raw <= self.hi or not strict):
            bounded = min(max(raw, self.lo), self.hi)
            return bounded if self.unit is None else bounded * self.unit
        if strict:
            raise ValueError(f"Invalid payment policy value for {self.attr}")
        return default


DEFAULT_POLICY = Policy()
_SECOND = timedelta(seconds=1)
_MINUTE = timedelta(minutes=1)
FIELDS = {
    "payments.confirmations_required": _Field("confirmations_required", 1, 1000),
    "payments.invoice_ttl_min": _Field("invoice_ttl", 1, 1440, _MINUTE),
    "payments.late_watch_days": _Field("late_watch", 1, 90, timedelta(days=1)),
    # MVP settles full payments only (D-18).
    "payments.underpay_tolerance_atomic": _Field("underpay_tolerance_atomic", 0, 0),
    "payments.max_rate_age_s": _Field("max_rate_age", 1, 900, _SECOND),
    "payments.max_rate_jump_pct": _Field("max_rate_jump_pct", 0, 100),
    "payments.late_payment_policy": _Field("late_payment_policy", choices=("manual_review",)),
    "payments.max_open_invoices": _Field("max_open_invoices", 1, 10000),
    "payments.max_open_invoices_per_customer": _Field("max_open_invoices_per_customer", 1, 10000),
    "payments.max_reserved_pct_per_product": _Field("max_reserved_pct_per_product", 1, 100),
    "payments.order_link_ttl_h": _Field("order_link_ttl_h", 1, 8760),
    "payments.sell_telegram_accounts": _Field("sell_telegram_accounts", choices=(False, True)),
    # A validated self-operated primary is a prerequisite for making this configurable.
    "payments.witness_required": _Field("witness_required", choices=(True,)),
    "payments.witness_min_agree": _Field("witness_min_agree", 1, 100),
    "payments.witness_max_age_s": _Field("witness_max_age", 1, 3600, _SECOND),
    "payments.witness_retry_s": _Field("witness_retry", 1, 3600, _SECOND),
    "payments.witness_pending_alert_min": _Field("witness_pending_alert", 1, 1440, _MINUTE),
    "payments.expiry_requires_healthy_s": _Field("expiry_requires_healthy", 1, 3600, _SECOND),
    "payments.witness_txhash_lookup": _Field("witness_txhash_lookup", choices=("never", "tor_only")),
    "payments.node_max_lag_blocks": _Field("node_max_lag_blocks", 0, 100),
}


def load() -> Policy:
    rows = db.session.scalars(db.select(AppSetting).where(AppSetting.key.in_(FIELDS))).all()
    return Policy(**{FIELDS[row.key].attr: FIELDS[row.key].value(row.value) for row in rows})


def update(changes: dict[str, Any], *, actor: User) -> Policy:
    """Apply validated settings in the caller's transaction after authorization and step-up."""
    if not changes or changes.keys() - FIELDS.keys():
        raise ValueError("Expected known payment policy fields")
    for key, raw in changes.items():
        FIELDS[key].value(raw, strict=True)
    for key in sorted(changes):
        db.session.merge(AppSetting(key=key, value=changes[key], updated_at=datetime.now(timezone.utc)))
    keys = sorted(changes)
    audit.record("payments.policy_updated", "payment_policy", details={"fields": keys}, actor=actor)
    # notify.emit commits in the current API. The feed alert participates in this transaction;
    # outbound notifications require the deferred notification API (task 2.2).
    notify.open_alert("payment_policy", None, "Payment policy updated", ", ".join(keys), "critical")
    return load()


def editable(field: _Field) -> bool:
    """A setting the panel may change. Single-valued fields are fixed in the MVP (D-18, witness)."""
    return len(field.choices) > 1 or (not field.choices and field.hi > field.lo)


def to_form(policy: Policy) -> dict[str, int | str | bool]:
    """Current values in the units of the form (minutes, seconds, days), keyed like `FIELDS`."""
    values: dict[str, int | str | bool] = {}
    for key, field in FIELDS.items():
        value = getattr(policy, field.attr)
        values[key] = value // field.unit if field.unit is not None else value
    return values


def parse_form(form: Mapping[str, str], current: Policy) -> tuple[dict[str, Any], dict[str, str]]:
    """Changed editable fields as `update()` expects them, and field errors (i18n `error.*` codes)."""
    changes: dict[str, Any] = {}
    errors: dict[str, str] = {}
    before = to_form(current)
    for key, field in FIELDS.items():
        if not editable(field):
            continue
        raw = (form.get(key) or "").strip()
        value: int | str | bool
        if field.choices:
            options = {str(choice).lower(): choice for choice in field.choices}
            if raw.lower() not in options:
                errors[key] = "invalid_choice"
                continue
            value = options[raw.lower()]
        else:
            if not raw.isdigit() or len(raw) > 9:
                errors[key] = "invalid_number"
                continue
            value = int(raw)
            if value < field.lo:
                errors[key] = "too_small"
                continue
            if value > field.hi:
                errors[key] = "too_large"
                continue
        if value != before[key]:
            changes[key] = value
    return changes, errors


def stored_rate() -> dict[str, Any] | None:
    """The stored quote for display (rate, fetch time, held flag), or None when it is unusable."""
    row = db.session.get(AppSetting, XMR_RATE_KEY)
    if row is None or not isinstance(row.value, dict):
        return None
    try:
        rate = _read_rate(row.value)
    except RateUnavailable:
        return None
    return {"rate": rate.rate_usd, "fetched_at": rate.fetched_at, "held": row.value.get("held") is True}


def parse_manual_rate(raw: str) -> Decimal | None:
    """An operator-typed XMR/USD rate, or None for "approve the fetched quote". ValueError if invalid."""
    raw = (raw or "").strip()
    return _parse_rate(raw) if raw else None


#: Intake pauses that only an administrator lifts (03 §5.4): a fork or a witness conflict.
MANUAL_PAUSE_REASONS = ("forked", "fork_detected", "witness_conflict")


def manual_pause_reason() -> str | None:
    row = db.session.get(AppSetting, NODE_STATE_KEY)
    if row is None or not isinstance(row.value, dict) or row.value.get("intake_paused") is not True:
        return None
    reason = row.value.get("reason")
    return reason if reason in MANUAL_PAUSE_REASONS else None


def resume_intake(*, actor: User) -> str:
    """Lift a manual pause in the caller's transaction, after `payments.configure` and step-up.

    Fail closed: intake stays paused with reason `manual_resume`, and the node probe reopens it only
    after its usual run of healthy samples (a fork still present pauses it again at once).
    """
    row = db.session.get(AppSetting, NODE_STATE_KEY, with_for_update=True, populate_existing=True)
    value = row.value if row is not None and isinstance(row.value, dict) else {}
    previous = value.get("reason")
    if value.get("intake_paused") is not True or previous not in MANUAL_PAUSE_REASONS:
        raise LimitExceeded("intake_not_held")
    assert row is not None
    row.value = {**value, "status": "unknown", "reason": "manual_resume", "intake_paused": True,
                 "healthy_since": None, "healthy_streak": 0}
    row.updated_at = datetime.now(timezone.utc)
    audit.record("payments.intake_resumed", "payment_intake", details={"previous_reason": previous}, actor=actor)
    notify.open_alert("payment_intake", None, "Payment intake resume approved",
                      f"An administrator lifted the {previous} pause; intake reopens after healthy probes.",
                      "critical")
    return str(previous)


def _timestamp(raw: Any) -> datetime | None:
    if isinstance(raw, str):
        try:
            parsed = datetime.fromisoformat(raw)
            if parsed.tzinfo is not None:
                return parsed.astimezone(timezone.utc)
        except (ValueError, OverflowError):
            pass
    return None


def node_health(now: datetime) -> NodeHealth:
    unknown = NodeHealth(status="unknown", intake_paused=True, reason=None, witness_available=False)
    row = db.session.get(AppSetting, NODE_STATE_KEY)
    if row is None or not isinstance(row.value, dict) or now.utcoffset() is None:
        return unknown
    state = row.value
    # A manual pause (the probe writes "forked", the witness "witness_conflict") is sticky: it holds
    # even when the stored state is stale, until an admin resumes intake.
    if state.get("intake_paused") is True and state.get("reason") in MANUAL_PAUSE_REASONS:
        return NodeHealth("forked", True, state["reason"], False)
    checked_at = _timestamp(state.get("checked_at"))
    if checked_at is None or not timedelta(0) <= now - checked_at <= NODE_STATE_MAX_AGE:
        return unknown
    status = state.get("status")
    paused = state.get("intake_paused")
    witness_available = state.get("witness_available")
    if status not in NODE_STATUSES or type(paused) is not bool or type(witness_available) is not bool:
        return unknown
    reason = state.get("reason")
    return NodeHealth(status=status, intake_paused=paused or status != "healthy",
                      reason=reason if isinstance(reason, str) else None, witness_available=witness_available)


def primary_height(now: datetime) -> int | None:
    if node_health(now).status != "healthy":
        return None
    row = db.session.get(AppSetting, NODE_STATE_KEY)
    if row is None or not isinstance(row.value, dict):
        return None
    height = row.value.get("primary_height")
    return height if type(height) is int and 0 < height < 1 << 62 else None


def expiry_safe(now: datetime, policy: Policy) -> bool:
    if node_health(now).intake_paused:
        return False
    row = db.session.get(AppSetting, NODE_STATE_KEY)
    if row is None or not isinstance(row.value, dict):
        return False
    healthy_since = _timestamp(row.value.get("healthy_since"))
    return healthy_since is not None and now - healthy_since >= policy.expiry_requires_healthy


def payments_enabled() -> bool:
    return current_app.config.get("PAYMENTS_ENABLED") is True


def ensure_enabled() -> None:
    if not payments_enabled():
        raise PaymentsDisabled()


def _positive_decimal(value: Any) -> bool:
    return isinstance(value, Decimal) and value.is_finite() and value > 0


def _normalize_rate(value: Decimal) -> Decimal:
    if not _positive_decimal(value) or not Decimal("0.00000001") <= value < Decimal("1e10"):
        raise ValueError("Rate outside NUMERIC(18,8) range")
    with localcontext(Context(prec=40, rounding=ROUND_DOWN)):
        return value.quantize(Decimal("0.00000001"))


def _parse_rate(value: Any) -> Decimal:
    if not isinstance(value, str):
        raise ValueError("Expected a decimal rate string")
    try:
        return _normalize_rate(Decimal(value, context=Context()))
    except DecimalException as exc:
        raise ValueError("Invalid decimal rate") from exc


def _read_rate(value: Any) -> Rate:
    if isinstance(value, dict):
        fetched_at = _timestamp(value.get("fetched_at"))
        if fetched_at is not None:
            try:
                return Rate(_parse_rate(value.get("rate")), fetched_at)
            except ValueError:
                pass
    raise RateUnavailable("missing")


def current_rate(policy: Policy, now: datetime) -> Rate:
    row = db.session.get(AppSetting, XMR_RATE_KEY)
    if row is None or not isinstance(row.value, dict):
        raise RateUnavailable("missing")
    value = row.value
    rate = _read_rate(value)
    if now.utcoffset() is None or not timedelta(0) <= now - rate.fetched_at <= policy.max_rate_age:
        raise RateUnavailable("stale")
    if value.get("held", False) is not False:
        raise RateUnavailable("held")
    previous_raw = value.get("prev_rate")
    if previous_raw is not None:
        try:
            previous = Fraction(_parse_rate(previous_raw))
        except ValueError:
            raise RateUnavailable("held") from None
        if abs(Fraction(rate.rate_usd) - previous) * 100 > previous * policy.max_rate_jump_pct:
            raise RateUnavailable("held")
    return rate


def confirm_rate(*, actor: User, manual_rate: Decimal | None = None) -> Rate:
    """Confirm a fetched quote or enter a manual quote in the caller's transaction."""
    now = datetime.now(timezone.utc)
    override = Rate(_normalize_rate(manual_rate), now) if manual_rate is not None else None
    row = db.session.get(AppSetting, XMR_RATE_KEY, with_for_update=True, populate_existing=True)
    rate = override if override is not None else _read_rate(row.value if row is not None else None)
    # The approved rate becomes the baseline. A fetched quote keeps its original age.
    value = {"rate": str(rate.rate_usd), "fetched_at": rate.fetched_at.isoformat(),
             "prev_rate": str(rate.rate_usd), "held": False}
    if row is None:
        db.session.add(AppSetting(key=XMR_RATE_KEY, value=value, updated_at=now))
    else:
        row.value = value
        row.updated_at = now
    audit.record("payments.rate_confirmed", "payment_rate", details={"manual": override is not None}, actor=actor)
    notify.open_alert("payment_rate", None, "XMR rate confirmed", "XMR/USD rate approved by an administrator.", "critical")
    return rate


def quote_atomic(price_usd: Decimal, rate_usd: Decimal) -> int:
    if not _positive_decimal(price_usd) or not _positive_decimal(rate_usd):
        raise ValueError("Expected positive finite Decimal price and rate")
    try:
        with localcontext(Context(prec=40, rounding=ROUND_CEILING)):
            # Within BIGINT, every piconero boundary is exactly representable at this precision.
            amount = (price_usd / rate_usd).scaleb(12).to_integral_value()
    except DecimalException as exc:
        raise ValueError("Quote outside BIGINT range") from exc
    if amount > MAX_BIGINT:
        raise ValueError("Quote outside BIGINT range")
    return int(amount)


def format_xmr(atomic: int) -> str:
    if type(atomic) is not int:
        raise ValueError("Expected integer piconero")
    whole, fractional = divmod(abs(atomic), ATOMIC_PER_XMR)
    sign = "-" if atomic < 0 else ""
    return f"{sign}{whole}.{fractional:012d}"


def sellable(product: Product, policy: Policy, *, channel: str) -> str | None:
    if channel not in ("telegram", "web", "api", "xmrbazaar"):
        raise ValueError("Unknown order channel")
    if not product.is_active:
        return "inactive"
    if (channel == "telegram" and not product.bot_visible) or (channel == "web" and not product.shop_visible):
        return "hidden"
    if not _positive_decimal(product.price_usd):
        return "unpriced"
    if product.kind in ("secret_bundle", "action_only") or (product.kind == "telegram_account" and policy.sell_telegram_accounts):
        return None
    return "kind_not_sellable"
