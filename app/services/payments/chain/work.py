"""Entrypoints for chain I/O on the isolated payments worker."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from flask import current_app
from sqlalchemy import delete

from app.extensions import db, get_redis
from app.jobs.core import create_job, now
from app.models import AppSetting, Job, MoneroNodeObservation, PaymentInvoice, PaymentTransaction
from app.services import notify
from app.services.payments import policy
from app.services.payments.chain import nodes, witness
from app.services.payments.chain.daemon import DaemonWitness
from app.services.payments.chain.probe import probe_nodes
from app.services.payments.chain.rpc_transport import RpcTransport
from app.services.payments.chain.types import NodeConfig


def _reserve(node: NodeConfig) -> bool:
    limit = node.monthly_request_budget
    if limit is None:
        return True
    current = datetime.now(UTC)
    key = f"xmr:node-budget:{node.id}:{current:%Y%m}"
    try:
        pipe = get_redis().pipeline()
        pipe.incr(key)
        pipe.expire(key, timedelta(days=32), nx=True)
        count = int(pipe.execute()[0])
    except Exception:
        return False
    return count <= limit


def _clients(pol: policy.Policy, *, budget: int) -> list[DaemonWitness]:
    config = current_app.config
    rpc = RpcTransport.from_config(config, budget_s=budget, reserve_request=_reserve)
    return [DaemonWitness(node, rpc=rpc, txhash_lookup=pol.witness_txhash_lookup)
            for node in nodes.from_config(config, witness_required=True)]


def probe() -> dict[str, str | bool]:
    if not policy.payments_enabled():
        return {"status": "disabled"}
    pol = policy.load()
    before = policy.node_health(now())
    db.session.rollback()
    timestamp = now()
    health = probe_nodes(_clients(pol, budget=65), now=timestamp,
                         min_agree=pol.witness_min_agree, max_lag_blocks=pol.node_max_lag_blocks)
    if (before.status, before.reason) != (health.status, health.reason) and health.intake_paused:
        notify.open_alert("payment_node", None, "Monero intake paused", health.reason or health.status, "warning")
    db.session.execute(delete(MoneroNodeObservation)
                       .where(MoneroNodeObservation.observed_at < timestamp - timedelta(days=14)))
    db.session.commit()
    return {"status": health.status, "intake_paused": health.intake_paused}


def check(invoice_id: int) -> dict[str, str]:
    if not policy.payments_enabled():
        return {"status": "disabled"}
    invoice = db.session.get(PaymentInvoice, invoice_id)
    if invoice is None or invoice.address is None or invoice.watch_until < now():
        return {"status": "skipped"}
    required = invoice.confirmations_required
    rows = db.session.execute(db.select(PaymentTransaction.tx_hash, PaymentTransaction.height,
                                        PaymentTransaction.confirmations).where(
        PaymentTransaction.invoice_id == invoice_id, PaymentTransaction.height.is_not(None),
        PaymentTransaction.confirmations >= required, PaymentTransaction.locked.is_(False),
    ).order_by(PaymentTransaction.id).limit(16)).all()
    candidates = [witness.Candidate(tx_hash, height, confirmations) for tx_hash, height, confirmations in rows
                  if height is not None]
    pol = policy.load()
    db.session.rollback()
    if not candidates:
        return {"status": "skipped"}
    result = witness.collect(candidates, _clients(pol, budget=135), required=required,
                             min_agree=pol.witness_min_agree)
    witness.persist(invoice_id, result)
    if result.verdict == "conflict":
        state = db.session.get(AppSetting, policy.NODE_STATE_KEY, with_for_update=True)
        if state is not None and isinstance(state.value, dict):
            state.value = {**state.value, "status": "forked", "reason": "witness_conflict",
                           "intake_paused": True, "healthy_since": None}
    deferred: list[Job] = []
    if result.verdict != "inconclusive":
        job, created = create_job("payments.check_invoice", {"invoice_id": invoice_id},
                                  idempotency_key=f"payments.witness_result:{invoice_id}:"
                                  f"{int(result.checked_at.timestamp()) // 15}")
        if created:
            deferred.append(job)
    db.session.commit()
    notify.push_deferred(deferred)
    return {"status": result.verdict}
