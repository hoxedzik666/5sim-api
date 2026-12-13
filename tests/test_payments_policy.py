"""Payment policy, XMR quoting and the payment flags in `app/config.py` (task 1.3 of
docs/superpowers/plans/2026-12-13-xmr-payment-gateway.md; spec 01 §3.1 and §6.2, plan §10).

No network: the rate and the node state are rows in `app_settings`, written here directly.
"""
from __future__ import annotations

import dataclasses
import importlib
import os
import pkgutil
import random
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal, Inexact, getcontext, localcontext
from fractions import Fraction

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session as OrmSession

from app.config import TestConfig
from app.extensions import db
from app.models import Alert, AppSetting, AuditEvent, Product, User
from app.services.payments import PaymentsDisabled, RateUnavailable, policy
from app.services.payments.chain.types import NodeHealth
from tests.conftest import make_user

ATOMIC = 10**12
NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


def put(app, key: str, value) -> None:
    with app.app_context():
        db.session.merge(AppSetting(key=key, value=value))
        db.session.commit()


def exact_ceil(price: Decimal, rate: Decimal) -> int:
    q = Fraction(price) * ATOMIC / Fraction(rate)
    return -((-q.numerator) // q.denominator)


# ── quote_atomic / format_xmr ───────────────────────────────────────────────
@pytest.mark.parametrize(("price", "rate"), [
    ("10.00", "150.12345678"),
    ("1", "1"),
    ("150", "150"),
    ("0.01", "300"),
    ("1", "3"),
    ("99999.99", "0.10000001"),
    ("12.34", "123.45678901"),
])
def test_quote_atomic_rounds_up(price, rate):
    result = policy.quote_atomic(Decimal(price), Decimal(rate))
    assert type(result) is int
    assert result == exact_ceil(Decimal(price), Decimal(rate))
    assert policy.quote_atomic(Decimal("1"), Decimal("3")) == 333_333_333_334  # 333…333.33 rounds UP


def test_quote_atomic_never_undercharges():
    rng = random.Random(20261213)
    for _ in range(10_000):
        price = Decimal(rng.randint(1, 10**7)).scaleb(-2)        # NUMERIC(12,2): 0.01 … 100 000.00 USD
        rate = Decimal(rng.randint(10**7, 10**12)).scaleb(-8)    # NUMERIC(18,8): 0.1 … 10 000 USD/XMR
        atomic = policy.quote_atomic(price, rate)
        due = Fraction(price) * ATOMIC
        assert atomic * Fraction(rate) >= due, (price, rate, atomic)
        assert (atomic - 1) * Fraction(rate) < due, (price, rate, atomic)


@pytest.mark.parametrize("bad", [
    Decimal(0), Decimal("-0"), Decimal("-1"), Decimal("NaN"), Decimal("sNaN"), Decimal("Infinity"),
    Decimal("-Infinity"), 1.5, 1, True, False, "10", None,
])
def test_quote_atomic_rejects_bad_input(bad):
    with pytest.raises(ValueError):
        policy.quote_atomic(bad, Decimal("150"))
    with pytest.raises(ValueError):
        policy.quote_atomic(Decimal("10"), bad)


def test_quote_atomic_rejects_amounts_beyond_bigint():
    assert policy.quote_atomic(Decimal("9223372.036854775807"), Decimal(1)) == 2**63 - 1
    with pytest.raises(ValueError):
        policy.quote_atomic(Decimal("9223372.03685477580700000000000000000000000001"), Decimal(1))


def test_quote_atomic_keeps_global_decimal_context():
    with localcontext() as ctx:
        ctx.prec = 7
        ctx.rounding = ROUND_HALF_EVEN
        ctx.traps[Inexact] = True  # the global context must not leak into, or out of, the quote
        assert policy.quote_atomic(Decimal("1"), Decimal("3")) == 333_333_333_334
        assert policy.format_xmr(123_456_789_012_345_678) == "123456.789012345678"
        assert getcontext().prec == 7
        assert getcontext().rounding == ROUND_HALF_EVEN
        assert getcontext().traps[Inexact] is True


def test_format_xmr_twelve_places():
    assert policy.format_xmr(1) == "0.000000000001"
    assert policy.format_xmr(ATOMIC) == "1.000000000000"
    assert policy.format_xmr(0) == "0.000000000000"
    assert policy.format_xmr(123_456_789_012_345_678) == "123456.789012345678"
    assert policy.format_xmr(-5) == "-0.000000000005"
    for value in (1, 10**18, 7 * 10**12):
        assert "E" not in policy.format_xmr(value).upper()
    for bad in (True, 1.0, Decimal(1), "1"):
        with pytest.raises(ValueError):
            policy.format_xmr(bad)


# ── load / update ────────────────────────────────────────────────────────────
def test_load_defaults_and_clamps(app):
    with app.app_context():
        p = policy.load()
    assert p == policy.DEFAULT_POLICY
    assert p.confirmations_required == 10
    assert p.invoice_ttl == timedelta(minutes=30)
    assert p.late_watch == timedelta(days=7)
    assert p.underpay_tolerance_atomic == 0
    assert p.max_rate_age == timedelta(seconds=900)
    assert p.max_rate_jump_pct == 20
    assert p.late_payment_policy == "manual_review"
    assert p.max_open_invoices == 50
    assert p.max_open_invoices_per_customer == 3
    assert p.max_reserved_pct_per_product == 50
    assert p.order_link_ttl_h == 720
    assert p.sell_telegram_accounts is False
    assert p.witness_required is True
    assert p.witness_min_agree == 1
    assert p.witness_max_age == timedelta(seconds=300)
    assert p.witness_retry == timedelta(seconds=120)
    assert p.witness_pending_alert == timedelta(minutes=15)
    assert p.expiry_requires_healthy == timedelta(seconds=300)

    put(app, "payments.confirmations_required", 0)          # below the minimum → 1, never 0-conf
    put(app, "payments.invoice_ttl_min", 10**9)            # above the maximum → maximum
    put(app, "payments.max_rate_age_s", 10.5)              # a JSON float → default, not truncated
    put(app, "payments.max_open_invoices", "abc")          # garbage → default
    put(app, "payments.max_rate_jump_pct", True)           # bool is not an int here
    put(app, "payments.sell_telegram_accounts", "yes")     # bool fields take only true/false
    put(app, "payments.late_payment_policy", "auto_settle")
    put(app, "payments.witness_required", False)           # fail-closed until the nodes file (task 3.2)
    put(app, "payments.expiry_requires_healthy_s", 0)      # the expiry hold cannot be switched off
    put(app, "payments.witness_min_agree", 3)
    with app.app_context():
        p = policy.load()
    assert p.confirmations_required == 1
    assert p.invoice_ttl == timedelta(minutes=policy.FIELDS["payments.invoice_ttl_min"].hi)
    assert p.max_rate_age == timedelta(seconds=900)
    assert p.max_open_invoices == 50
    assert p.max_rate_jump_pct == 20
    assert p.sell_telegram_accounts is False
    assert p.late_payment_policy == "manual_review"
    assert p.witness_required is True
    assert p.expiry_requires_healthy == timedelta(seconds=policy.FIELDS["payments.expiry_requires_healthy_s"].lo)
    assert p.expiry_requires_healthy > timedelta(0)
    assert p.witness_min_agree == 3


def _count_commits():
    commits: list[int] = []

    def on_commit(session):
        commits.append(1)

    event.listen(OrmSession, "after_commit", on_commit)
    return commits, lambda: event.remove(OrmSession, "after_commit", on_commit)


def test_update_policy_audits_and_alerts_critical(app):
    uid, _ = make_user(app, "admin@example.com", "admin")
    commits, stop = _count_commits()
    try:
        with app.test_request_context():
            actor = db.session.get(User, uid)
            commits.clear()
            p = policy.update({"payments.invoice_ttl_min": 45, "payments.confirmations_required": 12}, actor=actor)
            assert commits == [], "update must not commit; the caller does"
            assert p.confirmations_required == 12 and p.invoice_ttl == timedelta(minutes=45)
            event_row = db.session.scalar(db.select(AuditEvent).where(AuditEvent.action == "payments.policy_updated"))
            assert event_row is not None
            assert event_row.details == {"fields": ["payments.confirmations_required", "payments.invoice_ttl_min"]}
            assert event_row.actor_id == uid
            alert = db.session.scalar(db.select(Alert).where(Alert.source_type == "payment_policy"))
            assert alert is not None and alert.severity == "critical"
            assert "payments.confirmations_required" in alert.message
            db.session.rollback()  # nothing was committed, so nothing stays
            assert policy.load().confirmations_required == 10
            assert db.session.scalar(db.select(Alert)) is None
            assert db.session.scalar(db.select(AuditEvent)) is None
    finally:
        stop()


@pytest.mark.parametrize("changes", [
    {},
    {"payments.unknown": 1},
    {"payments.node_state": {"status": "healthy"}},     # written by the node probe, not a policy key
    {"retention.jobs_days": 5},
    {"payments.confirmations_required": 0},
    {"payments.confirmations_required": True},
    {"payments.confirmations_required": 10.0},
    {"payments.confirmations_required": "10"},
    {"payments.sell_telegram_accounts": 1},
    {"payments.late_payment_policy": "auto_settle"},
    {"payments.underpay_tolerance_atomic": 1},
    {"payments.witness_required": False},
    {"payments.expiry_requires_healthy_s": 0},
    {"payments.invoice_ttl_min": 45, "payments.max_rate_jump_pct": 1000},  # one bad key refuses all
])
def test_update_policy_rejects_bad_changes(app, changes):
    uid, _ = make_user(app, "admin@example.com", "admin")
    with app.test_request_context():
        actor = db.session.get(User, uid)
        with pytest.raises(ValueError):
            policy.update(changes, actor=actor)
        assert db.session.scalar(db.select(AuditEvent).where(AuditEvent.action == "payments.policy_updated")) is None
        assert db.session.scalar(db.select(Alert)) is None
        assert policy.load() == policy.DEFAULT_POLICY


def test_settings_schema_has_no_payment_keys():
    """The Settings page (and any other SETTINGS_SCHEMA) must never be a second way to change the policy."""
    import app.modules as modules

    schemas = {}
    for info in pkgutil.iter_modules(modules.__path__):
        module = importlib.import_module(f"app.modules.{info.name}")
        if isinstance(getattr(module, "SETTINGS_SCHEMA", None), dict):
            schemas[info.name] = module.SETTINGS_SCHEMA
    assert "admin" in schemas
    for name, schema in schemas.items():
        bad = [key for key in schema if str(key).startswith("payments.")]
        assert not bad, f"app/modules/{name}.py SETTINGS_SCHEMA exposes {bad}"


# ── node health (fail-closed, 01 D-27) ──────────────────────────────────────
def node_state(**overrides):
    value = {"primary_id": "n1", "status": "healthy", "reason": None, "since": (NOW - timedelta(hours=1)).isoformat(),
             "intake_paused": False, "config_hash": "abc", "checked_at": (NOW - timedelta(seconds=30)).isoformat(),
             "witness_available": True}
    value.update(overrides)
    return value


def test_node_health_missing_or_stale_is_paused(app):
    with app.app_context():
        health = policy.node_health(NOW)
    assert health.status == "unknown" and health.intake_paused is True and health.witness_available is False

    put(app, policy.NODE_STATE_KEY, node_state())
    with app.app_context():
        health = policy.node_health(NOW)
    assert health.status == "healthy" and health.intake_paused is False and health.witness_available is True
    assert isinstance(health, NodeHealth)

    paused_cases = [
        node_state(checked_at=(NOW - timedelta(minutes=4)).isoformat()),     # stale
        node_state(checked_at=(NOW + timedelta(minutes=10)).isoformat()),    # from the future
        node_state(checked_at=None),
        node_state(checked_at="yesterday"),
        node_state(checked_at="2026-12-13T11:59:30"),
        node_state(status="great"),
        node_state(intake_paused="no"),
        node_state(witness_available=None),
        "healthy",
        [1, 2],
    ]
    for value in paused_cases:
        put(app, policy.NODE_STATE_KEY, value)
        with app.app_context():
            health = policy.node_health(NOW)
        assert health.status == "unknown", value
        assert health.intake_paused is True, value

    # a known unhealthy status pauses intake even if the writer forgot the flag
    put(app, policy.NODE_STATE_KEY, node_state(status="lagging", intake_paused=False, reason="lag"))
    with app.app_context():
        health = policy.node_health(NOW)
    assert health.status == "lagging" and health.intake_paused is True and health.reason == "lag"
    # healthy but paused (e.g. no_witness or an admin-only pause) stays paused
    put(app, policy.NODE_STATE_KEY, node_state(intake_paused=True, reason="no_witness", witness_available=False))
    with app.app_context():
        health = policy.node_health(NOW)
    assert health.status == "healthy" and health.intake_paused is True and health.witness_available is False


# ── rate ─────────────────────────────────────────────────────────────────────
def rate_value(rate="150.12345678", age=timedelta(seconds=60), **extra):
    return {"rate": rate, "fetched_at": (NOW - age).isoformat(), **extra}


def test_current_rate_missing_stale_held(app):
    p = policy.DEFAULT_POLICY

    def reason() -> str:
        with app.app_context(), pytest.raises(RateUnavailable) as exc:
            policy.current_rate(p, NOW)
        return exc.value.reason

    assert reason() == "missing"
    for broken in (rate_value(rate="abc"), rate_value(rate="0"), rate_value(rate="-3"), rate_value(rate="NaN"),
                   rate_value(rate=150.5), {"rate": "150"}, "150", rate_value(rate="0.000000001")):
        put(app, policy.XMR_RATE_KEY, broken)
        assert reason() == "missing", broken

    put(app, policy.XMR_RATE_KEY, rate_value(age=timedelta(seconds=901)))
    assert reason() == "stale"
    put(app, policy.XMR_RATE_KEY, rate_value(age=-timedelta(minutes=10)))  # future timestamp
    assert reason() == "stale"

    put(app, policy.XMR_RATE_KEY, rate_value(held=True))
    assert reason() == "held"
    put(app, policy.XMR_RATE_KEY, rate_value(held="maybe"))  # anything but false holds
    assert reason() == "held"
    put(app, policy.XMR_RATE_KEY, rate_value(rate="181", prev_rate="150"))  # +20.7 % without the flag
    assert reason() == "held"

    put(app, policy.XMR_RATE_KEY, rate_value(rate="179.99", prev_rate="150", held=False))
    with app.app_context():
        assert policy.current_rate(p, NOW).rate_usd == Decimal("179.99")
    put(app, policy.XMR_RATE_KEY, rate_value(rate="150.123456789"))  # rounded DOWN to NUMERIC(18,8)
    with app.app_context():
        rate = policy.current_rate(p, NOW)
    assert rate.rate_usd == Decimal("150.12345678")
    assert rate.fetched_at == NOW - timedelta(seconds=60)


def test_rate_key_matches_price_refresh():
    from app.jobs.handlers import XMR_RATE_KEY

    assert policy.XMR_RATE_KEY == XMR_RATE_KEY


def test_confirm_rate_clears_hold_and_audits(app):
    uid, _ = make_user(app, "admin@example.com", "admin")
    put(app, policy.XMR_RATE_KEY, rate_value(rate="200", prev_rate="150", held=True))
    commits, stop = _count_commits()
    try:
        with app.test_request_context():
            actor = db.session.get(User, uid)
            commits.clear()
            confirmed = policy.confirm_rate(actor=actor)
            assert commits == []
            assert confirmed.rate_usd == Decimal("200")
            assert confirmed.fetched_at == NOW - timedelta(seconds=60)
            assert policy.current_rate(policy.DEFAULT_POLICY, NOW).rate_usd == Decimal("200")
            row = db.session.scalar(db.select(AuditEvent).where(AuditEvent.action == "payments.rate_confirmed"))
            assert row is not None and row.details["manual"] is False and row.actor_id == uid
            alert = db.session.scalar(db.select(Alert).where(Alert.source_type == "payment_rate"))
            assert alert is not None and alert.severity == "critical"
            db.session.commit()
    finally:
        stop()


def test_confirm_rate_manual(app):
    uid, _ = make_user(app, "admin@example.com", "admin")
    with app.test_request_context():
        actor = db.session.get(User, uid)
        for bad in (Decimal(0), Decimal("-1"), Decimal("NaN"), 150.0, 150, True, Decimal("1E+11")):
            with pytest.raises(ValueError):
                policy.confirm_rate(actor=actor, manual_rate=bad)
        rate = policy.confirm_rate(actor=actor, manual_rate=Decimal("151.234567891"))
        assert rate.rate_usd == Decimal("151.23456789")
        now = datetime.now(timezone.utc)
        assert policy.current_rate(policy.DEFAULT_POLICY, now).rate_usd == Decimal("151.23456789")
        row = db.session.scalar(db.select(AuditEvent).where(AuditEvent.action == "payments.rate_confirmed"))
        assert row is not None and row.details["manual"] is True


def test_confirm_rate_without_a_rate_is_missing(app):
    uid, _ = make_user(app, "admin@example.com", "admin")
    with app.test_request_context(), pytest.raises(RateUnavailable) as exc:
        policy.confirm_rate(actor=db.session.get(User, uid))
    assert exc.value.reason == "missing"


# ── sellable ─────────────────────────────────────────────────────────────────
def product(**overrides) -> Product:
    fields = {"name": "P", "kind": "secret_bundle", "is_active": True, "price_usd": Decimal("10.00"),
              "bot_visible": True, "shop_visible": True}
    fields.update(overrides)
    return Product(**fields)


def test_sellable_rules():
    p = policy.DEFAULT_POLICY
    assert policy.sellable(product(), p, channel="telegram") is None
    assert policy.sellable(product(), p, channel="web") is None
    assert policy.sellable(product(kind="action_only"), p, channel="telegram") is None
    assert policy.sellable(product(is_active=False), p, channel="telegram") == "inactive"
    assert policy.sellable(product(bot_visible=False), p, channel="telegram") == "hidden"
    assert policy.sellable(product(bot_visible=False), p, channel="web") is None
    assert policy.sellable(product(shop_visible=False), p, channel="web") == "hidden"
    assert policy.sellable(product(price_usd=None), p, channel="telegram") == "unpriced"
    assert policy.sellable(product(price_usd=Decimal("0")), p, channel="telegram") == "unpriced"
    assert policy.sellable(product(price_usd=Decimal("-1")), p, channel="telegram") == "unpriced"
    assert policy.sellable(product(price_usd=Decimal("NaN")), p, channel="telegram") == "unpriced"
    assert policy.sellable(product(kind="file"), p, channel="telegram") == "kind_not_sellable"
    assert policy.sellable(product(kind="telegram_account"), p, channel="telegram") == "kind_not_sellable"
    with_tg = dataclasses.replace(p, sell_telegram_accounts=True)
    assert policy.sellable(product(kind="telegram_account"), with_tg, channel="telegram") is None
    assert policy.sellable(product(kind="file"), with_tg, channel="telegram") == "kind_not_sellable"
    with pytest.raises(ValueError):
        policy.sellable(product(), p, channel="carrier-pigeon")


# ── switches ─────────────────────────────────────────────────────────────────
def test_payments_enabled_and_ensure_enabled(app, monkeypatch):
    with app.app_context():
        assert app.config["PAYMENTS_ENABLED"] is False
        assert policy.payments_enabled() is False
        with pytest.raises(PaymentsDisabled):
            policy.ensure_enabled()
        monkeypatch.setitem(app.config, "PAYMENTS_ENABLED", "true")  # only a real bool switches it on
        assert policy.payments_enabled() is False
        monkeypatch.setitem(app.config, "PAYMENTS_ENABLED", True)
        assert policy.payments_enabled() is True
        policy.ensure_enabled()


def test_config_payment_defaults_from_environment():
    """Read in a fresh interpreter: the class attributes are evaluated once, at import."""
    code = ("from app.config import Config\n"
            "print(repr((Config.PAYMENTS_ENABLED, Config.MONERO_NETWORK, Config.MONERO_AMOUNT_WITNESS)))")
    env = {**os.environ, "PYTHON_DOTENV_DISABLED": "1",
           "PAYMENTS_ENABLED": "", "MONERO_NETWORK": "", "MONERO_AMOUNT_WITNESS": ""}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,  # noqa: S603 (fixed code, this interpreter)
                         env=env, cwd=os.path.dirname(os.path.dirname(__file__)))
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip() == "(False, 'stagenet', False)"
    env.update({"PAYMENTS_ENABLED": "true", "MONERO_NETWORK": " TestNet ", "MONERO_AMOUNT_WITNESS": "1"})
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,  # noqa: S603
                         env=env, cwd=os.path.dirname(os.path.dirname(__file__)))
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip() == "(True, 'testnet', True)"


def _config(**attrs) -> TestConfig:
    attrs.setdefault("PUBLIC_BASE_URL", "https://shop.invalid")
    return type("C", (TestConfig,), attrs)()


def test_config_validates_monero_network():
    assert (TestConfig.PAYMENTS_ENABLED, TestConfig.MONERO_NETWORK, TestConfig.MONERO_AMOUNT_WITNESS) == (
        False, "stagenet", False)
    for network in ("stagenet", "testnet"):
        _config(MONERO_NETWORK=network).validate()
        _config(MONERO_NETWORK=network, PAYMENTS_ENABLED=True).validate()
    for network in ("regtest", "Mainnet", "", "main net"):
        with pytest.raises(RuntimeError, match="MONERO_NETWORK"):
            _config(MONERO_NETWORK=network).validate()


def test_config_refuses_mainnet_payments_even_with_amount_witness_flag():
    """Mainnet stays disabled until the amount-witness path and subaddress indices are implemented."""
    _config(MONERO_NETWORK="mainnet").validate()  # payments off: nothing is sold, nothing to guard
    for witness in (False, "yes", True):
        with pytest.raises(RuntimeError, match="Mainnet payments"):
            _config(MONERO_NETWORK="mainnet", PAYMENTS_ENABLED=True, MONERO_AMOUNT_WITNESS=witness).validate()


def test_probe_fork_pause_is_sticky_even_when_stale(app):
    """The probe writes reason "forked"; that manual pause must hold after the state goes stale."""
    from datetime import UTC, datetime, timedelta

    from app.extensions import db
    from app.models import AppSetting

    with app.app_context():
        stale = (datetime.now(UTC) - timedelta(days=1)).isoformat()
        db.session.merge(AppSetting(key=policy.NODE_STATE_KEY, value={
            "status": "forked", "reason": "forked", "intake_paused": True, "witness_available": False,
            "checked_at": stale}))
        db.session.commit()
        health = policy.node_health(datetime.now(UTC))
        assert (health.status, health.intake_paused, health.reason) == ("forked", True, "forked")
