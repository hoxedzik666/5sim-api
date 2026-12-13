"""Migration 0014 (payments, merchant bot, Monero node witness): tables, constraints and PL/pgSQL triggers.

Spec: docs/superpowers/specs/xmr/01-backend-data-model-and-services.md §1, §2 and §6.1; bot tables from
02-merchant-bot.md §3.2 and §6.3; witness tables from 03-monero-node-access.md §4.10 and §5.1.

Most violations are provoked with raw SQL on purpose: the database must refuse them whatever the ORM does.
"""
from __future__ import annotations

import itertools

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.extensions import db
from tests.conftest import clean_database, make_user

ADDRESS = "4" + "A" * 94           # matches ck_payment_invoices_address_format (base58 alphabet, 95 chars)
ADDRESS_2 = "8" + "B" * 94
TX_HASH = "a" * 64
TX_HASH_2 = "b" * 64
BLOCK_HASH = "c" * 64

PAYMENT_TABLES = (
    "bot_customers", "bot_updates", "bot_runner_state", "bot_order_messages", "orders", "payment_invoices",
    "payment_witness_checks", "payment_transactions", "payment_events", "ledger_journals", "ledger_entries",
    "payment_refunds", "monero_node_observations",
)
APPEND_ONLY_TABLES = ("payment_events", "payment_witness_checks", "ledger_journals", "ledger_entries")
NO_DELETE_TABLES = ("orders", "payment_invoices", "payment_transactions", "payment_refunds")
TRIGGERS = (
    {f"{t}_append_only" for t in APPEND_ONLY_TABLES}
    | {f"{t}_no_truncate" for t in APPEND_ONLY_TABLES + NO_DELETE_TABLES}
    | {f"{t}_no_delete" for t in NO_DELETE_TABLES}
    | {"ledger_journals_stamp", "ledger_entries_same_transaction", "ledger_entries_balanced",
       "ledger_journals_have_entries", "payment_invoices_immutable", "payment_transactions_witness_once"}
)
FUNCTIONS = {"payments_append_only", "payments_no_delete", "ledger_journals_stamp",
             "ledger_entries_same_transaction", "ledger_journal_balanced", "payment_invoices_immutable",
             "payment_transactions_witness_once"}
STOCK_CONSTRAINTS = {"fk_stock_items_reserved_order_id", "ck_stock_single_reservation", "ck_stock_order_reserved_status"}

_refs = itertools.count(1)


# ── helpers ─────────────────────────────────────────────────────────────────
def _x(sql: str, **params):
    return db.session.execute(text(sql), params)


def _product(name: str = "PGP bundle") -> int:
    return _x("INSERT INTO products (name, kind, bundle_mode, buyer_title, buyer_instructions, default_ttl_h, "
              "default_max_views, is_active, created_at, updated_at) "
              "VALUES (:n, 'secret_bundle', 'pool', '', '', 24, 3, true, now(), now()) RETURNING id",
              n=name).scalar_one()


def _integration(name: str = "MoneroPay") -> int:
    return _x("INSERT INTO integrations (name, provider, base_url, health_path, auth_type, auth_header, status, "
              "currency, notes, attributes, last_test_message, created_at, updated_at) "
              "VALUES (:n, 'moneropay', 'http://moneropay:5000', '/health', 'none', '', 'active', 'USD', '', "
              "'{}'::jsonb, '', now(), now()) RETURNING id", n=name).scalar_one()


def _order(product_id: int, *, status: str = "awaiting_payment", channel: str = "web",
           delivery_link_id: int | None = None) -> int:
    return _x("INSERT INTO orders (public_ref, channel, product_id, price_usd, status, delivery_link_id) "
              "VALUES (:ref, :ch, :p, 12.50, :s, :l) RETURNING id",
              ref=f"HB-{next(_refs):08d}", ch=channel, p=product_id, s=status, l=delivery_link_id).scalar_one()


def _invoice(order_id: int, integration_id: int, *, status: str = "created", address: str | None = None,
             external_id: str | None = None) -> int:
    return _x("INSERT INTO payment_invoices (order_id, provider, integration_id, external_id, address, "
              "amount_expected_atomic, price_usd, rate_usd, rate_fetched_at, confirmations_required, expires_at, "
              "watch_until, status) VALUES (:o, 'moneropay', :i, :e, :a, 83263000000, 12.50, 150.12345678, now(), "
              "10, now() + interval '30 minutes', now() + interval '2 days', :s) RETURNING id",
              o=order_id, i=integration_id, e=external_id, a=address, s=status).scalar_one()


def _stock(product_id: int, *, status: str = "available", order_id: int | None = None,
           link_id: int | None = None) -> int:
    return _x("INSERT INTO stock_items (product_id, label, status, payload_enc, meta, reserved_link_id, "
              "reserved_order_id, created_at, updated_at) VALUES (:p, 'item', :s, '', '{}'::jsonb, :l, :o, now(), now()) "
              "RETURNING id", p=product_id, s=status, l=link_id, o=order_id).scalar_one()


def _witness_check(invoice_id: int, *, txs: str = "[]", method: str = "block_inclusion") -> int:
    return _x("INSERT INTO payment_witness_checks (invoice_id, node_id, operator, transport, method, verdict, reason, "
              "witness_height, witness_top_hash, txs, latency_ms) VALUES (:i, 'witness-1', 'Operator B', 'tor', "
              ":m, 'agree', 'ok', 1700000, :h, CAST(:txs AS jsonb), 820) RETURNING id",
              i=invoice_id, m=method, h=BLOCK_HASH, txs=txs).scalar_one()


def _transaction(invoice_id: int, *, tx_hash: str = TX_HASH) -> int:
    return _x("INSERT INTO payment_transactions (invoice_id, provider, tx_hash, address, amount_atomic, confirmations, "
              "height, unlock_time, locked, double_spend_seen) VALUES (:i, 'moneropay', :h, :a, 83263000000, 1, "
              "1699990, 0, true, false) RETURNING id", i=invoice_id, h=tx_hash, a=ADDRESS).scalar_one()


def _event(order_id: int, invoice_id: int | None) -> int:
    return _x("INSERT INTO payment_events (invoice_id, order_id, kind, from_status, to_status, data) "
              "VALUES (:i, :o, 'invoice.status', 'created', 'pending', '{}'::jsonb) RETURNING id",
              i=invoice_id, o=order_id).scalar_one()


def _journal(order_id: int, invoice_id: int | None, *, idem: str, entries=(5, -5), txid: int | None = None) -> str:
    if txid is None:
        jid = _x("INSERT INTO ledger_journals (kind, invoice_id, order_id, idem_key) VALUES ('receipt', :i, :o, :k) "
                 "RETURNING id", i=invoice_id, o=order_id, k=idem).scalar_one()
    else:
        jid = _x("INSERT INTO ledger_journals (kind, invoice_id, order_id, idem_key, txid) "
                 "VALUES ('receipt', :i, :o, :k, :t) RETURNING id", i=invoice_id, o=order_id, k=idem, t=txid).scalar_one()
    accounts = itertools.cycle(("customer_receipts", "suspense"))
    for amount in entries:
        _entry(jid, next(accounts), amount)
    return str(jid)


def _entry(journal_id, account: str, amount: int) -> None:
    _x("INSERT INTO ledger_entries (journal_id, account, amount_atomic) VALUES (:j, :a, :n)",
       j=journal_id, a=account, n=amount)


def _refund(order_id: int, requested_by: int) -> int:
    return _x("INSERT INTO payment_refunds (order_id, amount_atomic, destination_address_enc, destination_source, "
              "status, requested_by) VALUES (:o, 1000, 'gAAAA-ciphertext', 'customer_bot', 'requested', :u) "
              "RETURNING id", o=order_id, u=requested_by).scalar_one()


@pytest.fixture
def seed(app):
    """A product, a MoneroPay integration and one awaiting order (committed)."""
    with app.app_context():
        product = _product()
        integration = _integration()
        order = _order(product)
        db.session.commit()
    return {"product": product, "integration": integration, "order": order}


def _schema_objects() -> dict[str, set[str]]:
    tables = list(PAYMENT_TABLES + ("stock_items", "products"))
    return {
        "tables": set(_x("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").scalars()),
        "constraints": set(_x("SELECT conname FROM pg_constraint WHERE conrelid::regclass::text = ANY(:t)",
                              t=tables).scalars()),
        "indexes": set(_x("SELECT indexname FROM pg_indexes WHERE tablename = ANY(:t)", t=tables).scalars()),
        "triggers": set(_x("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal").scalars()),
        "functions": set(_x("SELECT proname FROM pg_proc WHERE pronamespace = 'public'::regnamespace").scalars()),
        "columns": set(_x("SELECT table_name || '.' || column_name FROM information_schema.columns "
                          "WHERE table_schema = 'public' AND table_name IN ('products', 'stock_items')").scalars()),
    }


def _migrate(run, **kwargs) -> None:
    db.session.remove()  # no open transaction may block the DDL of the migration
    run(**kwargs)


# ── migration ───────────────────────────────────────────────────────────────
def test_0014_creates_tables_columns_and_triggers(app, seed):
    with app.app_context():
        objects = _schema_objects()
        assert set(PAYMENT_TABLES) <= objects["tables"]
        assert {"products.bot_visible", "stock_items.reserved_order_id"} <= objects["columns"]
        assert objects["triggers"] >= TRIGGERS
        assert objects["functions"] >= FUNCTIONS
        assert objects["constraints"] >= STOCK_CONSTRAINTS
        assert "uq_stock_items_reserved_order" in objects["indexes"]
        assert "uq_payment_invoices_order_live" in objects["indexes"]
        assert _x("SELECT bot_visible FROM products WHERE id = :p", p=seed["product"]).scalar_one() is False
        assert _x("SELECT version_num FROM alembic_version").scalar_one() == "0014"
        # The ledger balance triggers are deferred constraint triggers (checked at COMMIT).
        deferred = dict(_x("SELECT tgname, tgdeferrable AND tginitdeferred FROM pg_trigger "
                           "WHERE tgname IN ('ledger_entries_balanced', 'ledger_journals_have_entries')").all())
        assert deferred == {"ledger_entries_balanced": True, "ledger_journals_have_entries": True}
        # The seeded runner row (02 §3.2).
        assert _x("SELECT id, fence, update_offset, last_error FROM bot_runner_state").one() == (1, 0, None, "")


def test_models_match_0014_schema(app):
    """The ORM models and the hand-written migration describe the same payment tables."""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    with app.app_context(), db.engine.connect() as connection:
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        diff = compare_metadata(context, db.metadata)

    names = set(PAYMENT_TABLES) | STOCK_CONSTRAINTS | {"bot_visible", "reserved_order_id", "uq_stock_items_reserved_order"}

    def touches_payments(item) -> bool:
        return any(f"'{name}'" in repr(item) for name in names)

    relevant = [d for d in diff if touches_payments(d)]
    assert relevant == []


def test_txs_fields_check_text_matches_migration():
    """compare_metadata does not compare CHECK constraints: the copied jsonpath text must stay identical."""
    import importlib.util
    import pathlib

    from app.models import TXS_FIELDS_CHECK

    path = pathlib.Path(__file__).resolve().parent.parent / "migrations" / "versions" / "0014_payments.py"
    spec = importlib.util.spec_from_file_location("migration_0014", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.TXS_FIELDS_CHECK == TXS_FIELDS_CHECK


def test_0014_downgrade_refuses_with_orders(app, seed):
    from flask_migrate import downgrade

    with app.app_context():
        before = _schema_objects()
        # flask_migrate.downgrade turns the RuntimeError into a log line + SystemExit(1); call the command itself.
        with pytest.raises(RuntimeError, match="0014 downgrade refused"):
            _migrate(downgrade.__wrapped__, revision="0013")
        db.session.remove()
        assert _x("SELECT version_num FROM alembic_version").scalar_one() == "0014"
        assert _x("SELECT count(*) FROM orders").scalar_one() == 1
        assert _schema_objects() == before


def test_0014_downgrade_roundtrip_when_empty(app):
    from flask_migrate import downgrade, upgrade

    with app.app_context():
        before = _schema_objects()
        _migrate(downgrade, revision="0013")
        down = _schema_objects()
        assert not set(PAYMENT_TABLES) & down["tables"]
        assert not {"products.bot_visible", "stock_items.reserved_order_id"} & down["columns"]
        assert not TRIGGERS & down["triggers"]
        assert not FUNCTIONS & down["functions"]
        assert not STOCK_CONSTRAINTS & down["constraints"]
        assert "uq_stock_items_reserved_order" not in down["indexes"]
        # A product created at 0013 gets bot_visible = false on the way up.
        product = _product("made at 0013")
        db.session.commit()
        _migrate(upgrade)
        assert _schema_objects() == before
        assert _x("SELECT bot_visible FROM products WHERE id = :p", p=product).scalar_one() is False
        assert _x("SELECT count(*) FROM bot_runner_state WHERE id = 1").scalar_one() == 1


# ── stock_items reservations ────────────────────────────────────────────────
def test_stock_item_cannot_hold_link_and_order_reservation(app, seed):
    with app.app_context():
        item = _stock(seed["product"], status="reserved", order_id=seed["order"])
        db.session.commit()
        with pytest.raises(IntegrityError, match="ck_stock_single_reservation"):
            _x("UPDATE stock_items SET reserved_link_id = 77 WHERE id = :i", i=item)
        db.session.rollback()


def test_order_reservation_requires_reserved_status(app, seed):
    with app.app_context():
        with pytest.raises(IntegrityError, match="ck_stock_order_reserved_status"):
            _stock(seed["product"], status="available", order_id=seed["order"])
        db.session.rollback()
        item = _stock(seed["product"], status="reserved", order_id=seed["order"])
        db.session.commit()
        with pytest.raises(IntegrityError, match="ck_stock_order_reserved_status"):
            _x("UPDATE stock_items SET status = 'delivered' WHERE id = :i", i=item)
        db.session.rollback()


def test_one_reserved_item_per_order(app, seed):
    with app.app_context():
        _stock(seed["product"], status="reserved", order_id=seed["order"])
        db.session.commit()
        with pytest.raises(IntegrityError, match="uq_stock_items_reserved_order"):
            _stock(seed["product"], status="reserved", order_id=seed["order"])
        db.session.rollback()
        # Link reservations (reserved_order_id NULL) are not limited by the partial index.
        _stock(seed["product"], status="reserved", link_id=1)
        _stock(seed["product"], status="reserved", link_id=2)
        db.session.commit()


# ── payment_invoices ────────────────────────────────────────────────────────
def test_live_invoice_unique_per_order_but_failed_allowed(app, seed):
    with app.app_context():
        first = _invoice(seed["order"], seed["integration"])
        db.session.commit()
        with pytest.raises(IntegrityError, match="uq_payment_invoices_order_live"):
            _invoice(seed["order"], seed["integration"])
        db.session.rollback()
        _x("UPDATE payment_invoices SET status = 'failed' WHERE id = :i", i=first)
        _invoice(seed["order"], seed["integration"])
        db.session.commit()
        with pytest.raises(IntegrityError, match="uq_payment_invoices_order_live"):
            _invoice(seed["order"], seed["integration"])
        db.session.rollback()


def test_invoice_provider_and_integration_immutable(app, seed):
    with app.app_context():
        invoice = _invoice(seed["order"], seed["integration"])
        other = _integration("MoneroPay 2")
        db.session.commit()
        with pytest.raises(IntegrityError, match="provider and integration_id are immutable"):
            _x("UPDATE payment_invoices SET provider = 'other' WHERE id = :i", i=invoice)
        db.session.rollback()
        with pytest.raises(IntegrityError, match="provider and integration_id are immutable"):
            _x("UPDATE payment_invoices SET integration_id = :o WHERE id = :i", o=other, i=invoice)
        db.session.rollback()


@pytest.mark.parametrize("assignment", [
    "amount_expected_atomic = amount_expected_atomic + 1", "price_usd = 99.00", "rate_usd = 1.5",
    "rate_fetched_at = now() - interval '1 day'", "confirmations_required = 1", "order_id = order_id + 1000",
])
def test_invoice_terms_frozen(app, seed, assignment):
    with app.app_context():
        invoice = _invoice(seed["order"], seed["integration"])
        db.session.commit()
        with pytest.raises(IntegrityError, match="frozen invoice terms"):
            _x(f"UPDATE payment_invoices SET {assignment} WHERE id = :i", i=invoice)  # noqa: S608 - fixed test values
        db.session.rollback()


def test_invoice_terms_and_address_frozen_once_set(app, seed):
    with app.app_context():
        invoice = _invoice(seed["order"], seed["integration"])
        db.session.commit()
        # The first assignment of address/external_id is allowed (created -> pending).
        _x("UPDATE payment_invoices SET address = :a, external_id = :a, status = 'pending' WHERE id = :i",
           a=ADDRESS, i=invoice)
        db.session.commit()
        with pytest.raises(IntegrityError, match="frozen invoice terms"):
            _x("UPDATE payment_invoices SET address = :a WHERE id = :i", a=ADDRESS_2, i=invoice)
        db.session.rollback()
        with pytest.raises(IntegrityError, match="frozen invoice terms"):
            _x("UPDATE payment_invoices SET external_id = :a WHERE id = :i", a=ADDRESS_2, i=invoice)
        db.session.rollback()
        with pytest.raises(IntegrityError, match="frozen invoice terms"):
            _x("UPDATE payment_invoices SET amount_expected_atomic = 1 WHERE id = :i", i=invoice)
        db.session.rollback()
        # Mutable progress fields still change.
        _x("UPDATE payment_invoices SET status = 'detected', amount_received_atomic = 5, last_checked_at = now(), "
           "flags = ARRAY['late']::varchar[] WHERE id = :i", i=invoice)
        db.session.commit()
        # Pending without an address is refused by ck_payment_invoices_address_set.
        order_2 = _order(seed["product"])
        with pytest.raises(IntegrityError, match="ck_payment_invoices_address_set"):
            _invoice(order_2, seed["integration"], status="pending")
        db.session.rollback()


def test_invoice_flags_allow_witness_values(app, seed):
    with app.app_context():
        invoice = _invoice(seed["order"], seed["integration"])
        db.session.commit()
        _x("UPDATE payment_invoices SET flags = ARRAY['overpaid', 'late', 'witness_pending', 'witness_conflict', "
           "'node_degraded']::varchar[] WHERE id = :i", i=invoice)
        db.session.commit()
        with pytest.raises(IntegrityError, match="ck_payment_invoices_flags"):
            _x("UPDATE payment_invoices SET flags = ARRAY['made_up']::varchar[] WHERE id = :i", i=invoice)
        db.session.rollback()


# ── witness ─────────────────────────────────────────────────────────────────
def test_tx_witness_columns_set_once(app, seed):
    with app.app_context():
        invoice = _invoice(seed["order"], seed["integration"])
        tx = _transaction(invoice)
        check = _witness_check(invoice)
        check_2 = _witness_check(invoice)
        db.session.commit()
        # NULL -> value and the progress counters are allowed.
        _x("UPDATE payment_transactions SET witness_verified_at = now(), witness_check_id = :c, witness_block_hash = :h, "
           "witness_assurance = 'inclusion', confirmations = 10, locked = false, last_seen_at = now() WHERE id = :t",
           c=check, h=BLOCK_HASH, t=tx)
        db.session.commit()
        for assignment, params in (("witness_check_id = :v", {"v": check_2}),
                                   ("witness_block_hash = :v", {"v": "d" * 64}),
                                   ("witness_verified_at = now() + interval '1 hour'", {}),
                                   ("witness_check_id = NULL", {}),
                                   ("witness_assurance = 'amount'", {}),
                                   ("witness_assurance = NULL", {})):
            with pytest.raises(IntegrityError, match="witness columns are set once"):
                _x(f"UPDATE payment_transactions SET {assignment} WHERE id = :t", t=tx, **params)  # noqa: S608
            db.session.rollback()
        for assignment, params in (("amount_atomic = 1", {}), ("tx_hash = :v", {"v": TX_HASH_2}),
                                   ("address = :v", {"v": ADDRESS_2}), ("provider = 'other'", {})):
            with pytest.raises(IntegrityError, match="identity and amount are immutable"):
                _x(f"UPDATE payment_transactions SET {assignment} WHERE id = :t", t=tx, **params)  # noqa: S608
            db.session.rollback()


@pytest.mark.parametrize("method", ["block_inclusion", "get_transactions", "wallet_transfer", "tx_proof"])
def test_witness_check_methods_accepted(app, seed, method):
    with app.app_context():
        invoice = _invoice(seed["order"], seed["integration"])
        _witness_check(invoice, method=method)
        db.session.commit()


@pytest.mark.parametrize("method", ["explorer_api", "", "TX_PROOF"])
def test_witness_check_unknown_method_rejected(app, seed, method):
    with app.app_context():
        invoice = _invoice(seed["order"], seed["integration"])
        db.session.commit()
        with pytest.raises(IntegrityError, match="ck_payment_witness_checks_method"):
            _witness_check(invoice, method=method)
        db.session.rollback()


def test_witness_check_assurance(app, seed):
    with app.app_context():
        invoice = _invoice(seed["order"], seed["integration"])
        check = _witness_check(invoice)
        assert _x("SELECT assurance FROM payment_witness_checks WHERE id = :c", c=check).scalar_one() == "inclusion"
        _x("INSERT INTO payment_witness_checks (invoice_id, node_id, operator, transport, method, assurance, verdict, "
           "reason) VALUES (:i, 'wallet-witness', 'Operator C', 'tor', 'wallet_transfer', 'amount', 'agree', 'ok')",
           i=invoice)
        db.session.commit()
        with pytest.raises(IntegrityError, match="ck_payment_witness_checks_assurance"):
            _x("INSERT INTO payment_witness_checks (invoice_id, node_id, operator, transport, method, assurance, "
               "verdict, reason) VALUES (:i, 'w', 'o', 'tor', 'tx_proof', 'full', 'agree', 'ok')", i=invoice)
        db.session.rollback()
        with pytest.raises(IntegrityError, match='null value in column "assurance"'):  # NOT NULL fires first
            _x("INSERT INTO payment_witness_checks (invoice_id, node_id, operator, transport, method, assurance, "
               "verdict, reason) VALUES (:i, 'w', 'o', 'tor', 'tx_proof', NULL, 'agree', 'ok')", i=invoice)
        db.session.rollback()
        tx = _transaction(invoice)
        db.session.commit()
        with pytest.raises(IntegrityError, match="ck_payment_tx_witness_assurance"):
            _x("UPDATE payment_transactions SET witness_assurance = 'full' WHERE id = :t", t=tx)
        db.session.rollback()


@pytest.mark.parametrize("txs", [
    '[{"tx_hash": "aa", "verdict": "agree"}]',
    '[{"tx_hash": "aa", "witness_amount_atomic": 83263000000, "subaddr_index": 7}]',
    '[{"witness_amount_atomic": 0, "subaddr_index": 0}, {"tx_hash": "bb"}]',
    '[{"witness_amount_atomic": 18446744073709551615}]',
])
def test_witness_check_txs_optional_amount_fields_accepted(app, seed, txs):
    with app.app_context():
        invoice = _invoice(seed["order"], seed["integration"])
        _witness_check(invoice, txs=txs, method="wallet_transfer")
        db.session.commit()


@pytest.mark.parametrize("txs", [
    '[{"witness_amount_atomic": -1}]', '[{"witness_amount_atomic": 1.5}]', '[{"witness_amount_atomic": "5"}]',
    '[{"witness_amount_atomic": null}]', '[{"subaddr_index": -2}]', '[{"subaddr_index": "0"}]',
    '[{"subaddr_index": 0.5}]', '[{"witness_amount_atomic": 1}, {"witness_amount_atomic": -1}]',
])
def test_witness_check_txs_optional_amount_fields_rejected(app, seed, txs):
    with app.app_context():
        invoice = _invoice(seed["order"], seed["integration"])
        db.session.commit()
        with pytest.raises(IntegrityError, match="ck_payment_witness_checks_txs_fields"):
            _witness_check(invoice, txs=txs, method="wallet_transfer")
        db.session.rollback()


def test_witness_check_txs_must_be_array(app, seed):
    with app.app_context():
        invoice = _invoice(seed["order"], seed["integration"])
        db.session.commit()
        _witness_check(invoice, txs='[{"tx_hash": "aa", "verdict": "agree"}]')
        db.session.commit()
        with pytest.raises(IntegrityError, match="ck_payment_witness_checks_txs"):
            _witness_check(invoice, txs="{}")
        db.session.rollback()


# ── ledger ──────────────────────────────────────────────────────────────────
def test_ledger_balanced_journal_commits(app, seed):
    with app.app_context():
        _journal(seed["order"], None, idem="receipt:ok", entries=(10, -7, -3))
        db.session.commit()
        assert _x("SELECT count(*) FROM ledger_entries").scalar_one() == 3


def test_ledger_unbalanced_journal_fails_at_commit(app, seed):
    with app.app_context():
        _journal(seed["order"], None, idem="receipt:bad", entries=(5, -4))   # the INSERTs themselves pass
        with pytest.raises(IntegrityError, match="is not balanced"):
            db.session.commit()
        db.session.rollback()
        assert _x("SELECT count(*) FROM ledger_journals").scalar_one() == 0


@pytest.mark.parametrize("entries", [(5,), ()], ids=["single-entry", "empty"])
def test_ledger_single_entry_and_empty_journal_fail(app, seed, entries):
    with app.app_context():
        _journal(seed["order"], None, idem="receipt:short", entries=entries)
        with pytest.raises(IntegrityError, match="is not balanced"):
            db.session.commit()
        db.session.rollback()
        assert _x("SELECT count(*) FROM ledger_journals").scalar_one() == 0


def test_ledger_cannot_append_to_old_journal(app, seed):
    with app.app_context():
        journal = _journal(seed["order"], None, idem="receipt:old")
        db.session.commit()
        with pytest.raises(IntegrityError, match="was not created in this transaction"):
            _entry(journal, "customer_receipts", 3)
        db.session.rollback()
        assert _x("SELECT count(*) FROM ledger_entries").scalar_one() == 2


def test_ledger_journal_inside_savepoint_accepted(app, seed):
    """Regression D-2: rows written in a SAVEPOINT carry a subtransaction xmin, but txid is the top-level xid."""
    with app.app_context():
        _x("SELECT 1")  # start the outer transaction first
        with db.session.begin_nested():
            journal = _x("INSERT INTO ledger_journals (kind, order_id, idem_key) VALUES ('receipt', :o, 'sp:1') "
                         "RETURNING id", o=seed["order"]).scalar_one()
        with db.session.begin_nested():
            _entry(journal, "customer_receipts", 4)
            _entry(journal, "suspense", -4)
        db.session.commit()
        assert _x("SELECT count(*) FROM ledger_entries WHERE journal_id = :j", j=journal).scalar_one() == 2


def test_ledger_txid_cannot_be_forged(app, seed):
    with app.app_context():
        journal = _journal(seed["order"], None, idem="receipt:forged", txid=42)
        row = _x("SELECT txid, txid = pg_current_xact_id()::text::bigint FROM ledger_journals WHERE id = :j",
                 j=journal).one()
        assert row[0] != 42 and row[1] is True
        db.session.commit()


@pytest.mark.parametrize("table", APPEND_ONLY_TABLES)
def test_append_only_tables_refuse_update_delete_truncate(app, seed, table):
    with app.app_context():
        invoice = _invoice(seed["order"], seed["integration"])
        _event(seed["order"], invoice)
        _witness_check(invoice)
        _journal(seed["order"], invoice, idem="receipt:append")
        db.session.commit()
        # `table` comes from the fixed APPEND_ONLY_TABLES tuple, never from input.
        for statement in (f"UPDATE {table} SET created_at = created_at",  # noqa: S608
                          f"DELETE FROM {table}",  # noqa: S608
                          f"TRUNCATE {table} CASCADE"):
            with pytest.raises(DBAPIError, match=f"{table} is append-only"):
                _x(statement)
            db.session.rollback()
        assert _x(f"SELECT count(*) FROM {table}").scalar_one() >= 1  # noqa: S608 - fixed table names


def test_financial_rows_never_deleted(app, seed):
    """D-8 (recommended, pending postgres-reviewer): no DELETE or TRUNCATE on the financial tables."""
    with app.app_context():
        user_id, _ = make_user(app, "requester@example.com", "operator")
        invoice = _invoice(seed["order"], seed["integration"])
        _transaction(invoice)
        _refund(seed["order"], user_id)
        db.session.commit()
        for table in NO_DELETE_TABLES:
            for statement in (f"DELETE FROM {table}", f"TRUNCATE {table} CASCADE"):  # noqa: S608 - fixed names
                with pytest.raises(DBAPIError, match=f"{table} rows are never deleted"):
                    _x(statement)
                db.session.rollback()
        # Status changes stay possible.
        _x("UPDATE orders SET status = 'cancelled', cancelled_at = now(), version = version + 1 WHERE id = :o",
           o=seed["order"])
        _x("UPDATE payment_refunds SET status = 'cancelled'")
        db.session.commit()


def test_order_fulfilled_requires_link(app, seed):
    with app.app_context():
        with pytest.raises(IntegrityError, match="ck_orders_fulfilled_link"):
            _order(seed["product"], status="fulfilled")
        db.session.rollback()
        with pytest.raises(IntegrityError, match="ck_orders_fulfilled_link"):
            _x("UPDATE orders SET status = 'fulfilled' WHERE id = :o", o=seed["order"])
        db.session.rollback()
        with pytest.raises(IntegrityError, match="ck_orders_telegram_customer"):
            _order(seed["product"], channel="telegram")
        db.session.rollback()
        with pytest.raises(IntegrityError, match="ck_orders_public_ref"):
            _x("UPDATE orders SET public_ref = 'HB-ILOU1234' WHERE id = :o", o=seed["order"])
        db.session.rollback()


# ── bot tables ──────────────────────────────────────────────────────────────
def test_bot_runner_state_is_singleton(app):
    with app.app_context():
        assert _x("SELECT id FROM bot_runner_state").scalars().all() == [1]
        with pytest.raises(IntegrityError, match="ck_bot_runner_state_singleton"):
            _x("INSERT INTO bot_runner_state (id) VALUES (2)")
        db.session.rollback()
        with pytest.raises(IntegrityError):
            _x("INSERT INTO bot_runner_state (id) VALUES (1)")
        db.session.rollback()
        # Fencing CAS (02 §3.3) works on the seeded row.
        assert _x("UPDATE bot_runner_state SET fence = fence + 1, holder = 'host:1:abcd1234' WHERE id = 1 "
                  "RETURNING fence").scalar_one() == 1
        db.session.commit()


def test_bot_order_messages_restrict_order_delete(app, seed):
    with app.app_context():
        customer = _x("INSERT INTO bot_customers (telegram_user_id) VALUES (123456789) RETURNING id").scalar_one()
        order = _x("INSERT INTO orders (public_ref, channel, bot_customer_id, product_id, price_usd, status) "
                   "VALUES ('HB-7KQ2M9AB', 'telegram', :c, :p, 5.00, 'awaiting_payment') RETURNING id",
                   c=customer, p=seed["product"]).scalar_one()
        _x("INSERT INTO bot_order_messages (order_id, chat_id) VALUES (:o, 123456789)", o=order)
        db.session.commit()
        # The D-8 trigger refuses first; with it switched off (inside this transaction only) the FK still refuses.
        _x("ALTER TABLE orders DISABLE TRIGGER orders_no_delete")
        with pytest.raises(IntegrityError, match="bot_order_messages"):
            _x("DELETE FROM orders WHERE id = :o", o=order)
        db.session.rollback()
        assert _x("SELECT tgenabled FROM pg_trigger WHERE tgname = 'orders_no_delete'").scalar_one() == "O"
        assert _x("SELECT count(*) FROM bot_order_messages").scalar_one() == 1


# ── test infrastructure ─────────────────────────────────────────────────────
def test_conftest_cleanup_handles_append_only_tables(app, seed):
    with app.app_context():
        user_id, _ = make_user(app, "cleanup@example.com", "operator")
        invoice = _invoice(seed["order"], seed["integration"])
        _transaction(invoice)
        _event(seed["order"], invoice)
        _witness_check(invoice)
        _journal(seed["order"], invoice, idem="receipt:cleanup")
        _refund(seed["order"], user_id)
        _x("INSERT INTO monero_node_observations (node_id, ok) VALUES ('primary', true)")
        _x("UPDATE bot_runner_state SET fence = 9 WHERE id = 1")
        db.session.commit()

    clean_database(app)

    with app.app_context():
        for table in PAYMENT_TABLES:
            expected = 1 if table == "bot_runner_state" else 0
            assert _x(f"SELECT count(*) FROM {table}").scalar_one() == expected, table  # noqa: S608
        assert _x("SELECT fence FROM bot_runner_state WHERE id = 1").scalar_one() == 0
        # Every user trigger is enabled again, so the protection is back after the cleanup.
        disabled = _x("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal AND tgenabled <> 'O'").scalars().all()
        assert disabled == []
        with pytest.raises(DBAPIError, match="payment_events is append-only"):
            _x("TRUNCATE payment_events")
        db.session.rollback()
