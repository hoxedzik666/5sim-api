"""Witness and probe persistence against the migrated PostgreSQL test database."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event

from app.extensions import db
from app.models import AppSetting, MoneroNodeObservation, PaymentTransaction, PaymentWitnessCheck
from app.services.payments import policy
from app.services.payments.chain.probe import probe_nodes
from app.services.payments.chain.rpc_transport import RpcError
from app.services.payments.chain.witness import Candidate, collect, persist
from app.services.payments.chain.witness_store import latest_evidence
from tests.test_payments_schema import _integration, _invoice, _order, _product, _transaction
from tests.test_witness_judge import BLOCK, CHAIN, EMPTY, MISSED, TX, FakeWitness


def _transaction_fixture():
    invoice = _invoice(_order(_product()), _integration())
    tx_id = _transaction(invoice, tx_hash=TX)
    tx = db.session.get(PaymentTransaction, tx_id)
    tx.height, tx.confirmations, tx.locked = 100, 10, False
    db.session.commit()
    return invoice, tx


def test_persist_sets_witness_fields_once_and_keeps_db_evidence_readable(app):
    with app.app_context():
        invoice_id, tx = _transaction_fixture()
        one = FakeWitness("one")
        two = FakeWitness("two")
        run = collect([Candidate(TX, 100, 10)], [one, two], required=10, min_agree=2)
        statements = []

        def capture(conn, cursor, statement, params, context, executemany):
            statements.append(statement)

        engine = db.engine
        event.listen(engine, "before_cursor_execute", capture)
        try:
            checks = persist(invoice_id, run)
        finally:
            event.remove(engine, "before_cursor_execute", capture)
        assert all("FOR UPDATE" not in statement.upper() for statement in statements)
        assert len(checks) == 2
        first_id = checks[0].id
        assert (tx.witness_check_id, tx.witness_block_hash, tx.witness_assurance) == (first_id, BLOCK.hash, "inclusion")
        assert tx.witness_verified_at == run.checked_at
        assert set(checks[0].txs[0]) == {
            "tx_hash", "primary_height", "witness_height", "witness_confirmations", "block_hash", "verdict", "reason",
        }
        db.session.commit()

        again = collect([Candidate(TX, 100, 10)], [one, two], required=10, min_agree=2)
        repeated = persist(invoice_id, again)
        assert repeated[0].id != first_id
        db.session.commit()
        assert tx.witness_check_id == first_id
        evidence = latest_evidence(invoice_id, cutoff=run.checked_at)
        assert evidence.txs[TX].agreeing_nodes == 2
        assert evidence.txs[TX].witness_confirmations == 10


@pytest.mark.parametrize("reason", ["witness_conflict", "reorg"])
def test_persist_preserves_evidence_without_stamping_conflicts_or_outdated_height(app, reason):
    with app.app_context():
        invoice_id, tx = _transaction_fixture()
        agreeing = FakeWitness("same-height")
        if reason == "witness_conflict":
            conflicting = FakeWitness("missing", block=EMPTY, tx=MISSED, lookup=True)
            run = collect([Candidate(TX, 100, 10)], [agreeing, conflicting], required=10, min_agree=2)
        else:
            run = collect([Candidate(TX, 100, 10)], [agreeing], required=10)
            tx.height = 101
            db.session.commit()

        checks = persist(invoice_id, run)
        assert checks
        assert tx.witness_check_id is None
        db.session.rollback()
        assert db.session.scalar(db.select(PaymentWitnessCheck.id)) is None


class ProbeWitness(FakeWitness):
    def header_at(self, height):
        if isinstance(self.block, RpcError):
            raise self.block
        return replace(self.block, height=height)


def _probe_clients(*, block=BLOCK):
    primary = ProbeWitness("primary")
    primary.node = replace(primary.node, role="primary", active=True)
    witness = ProbeWitness("witness", block=block)
    return primary, witness


def test_probe_records_observations_and_unblocks_intake(app):
    now = datetime.now(timezone.utc)
    with app.app_context():
        assert policy.node_health(now).intake_paused
        health = probe_nodes(_probe_clients(), now=now)
        assert health.status == "healthy" and not health.intake_paused and health.witness_available
        assert policy.primary_height(now) == CHAIN.height
        assert policy.node_health(now) == health
        assert db.session.scalars(db.select(MoneroNodeObservation)).all()
        db.session.rollback()
        assert policy.node_health(now).intake_paused
        assert db.session.scalar(db.select(MoneroNodeObservation.id)) is None


def test_probe_latches_fork_and_preserves_operator_conflict_pause(app):
    now = datetime.now(timezone.utc)
    with app.app_context():
        fork = probe_nodes(_probe_clients(block=replace(BLOCK, hash="e" * 64)), now=now)
        assert (fork.status, fork.reason, fork.intake_paused) == ("forked", "forked", True)
        db.session.commit()
        healthy = _probe_clients()
        assert probe_nodes(healthy, now=now + timedelta(seconds=60)).intake_paused
        db.session.commit()
        row = db.session.get(AppSetting, policy.NODE_STATE_KEY)
        row.value = {**row.value, "intake_paused": True, "reason": "witness_conflict"}
        db.session.commit()
        assert probe_nodes(healthy, now=now + timedelta(seconds=120)).reason == "witness_conflict"


def test_probe_requires_live_matching_headers_and_quorum(app):
    now = datetime.now(timezone.utc)
    with app.app_context():
        assert probe_nodes(_probe_clients(block=RpcError("refused")), now=now).reason == "no_witness"
        assert probe_nodes(_probe_clients(), now=now, min_agree=2).intake_paused


def test_conflict_survives_a_later_agree_from_the_same_node(app):
    """Security review: the newest row per node used to win, so a node's later "agree" erased its
    earlier conflict. A conflict inside the evidence window now always counts."""
    with app.app_context():
        invoice_id, _ = _transaction_fixture()
        start = datetime.now(timezone.utc) - timedelta(minutes=2)
        entry = {"tx_hash": TX, "primary_height": 100, "witness_height": 100, "witness_confirmations": 10,
                 "block_hash": BLOCK.hash, "reason": "ok"}
        for offset, verdict in ((0, "conflict"), (60, "agree")):
            db.session.add(PaymentWitnessCheck(
                invoice_id=invoice_id, node_id="one", operator="op-one", transport="tor",
                method="block_inclusion", verdict=verdict, reason="ok",
                txs=[{**entry, "verdict": verdict}], created_at=start + timedelta(seconds=offset)))
        db.session.commit()
        evidence = latest_evidence(invoice_id, cutoff=start - timedelta(seconds=1))
        assert evidence is not None and evidence.txs[TX].verdict == "conflict"
