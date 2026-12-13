"""Read append-only witness observations without trusting dashboard flags."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from datetime import datetime
from typing import Any

from app.extensions import db
from app.models import PaymentWitnessCheck
from app.services.payments.chain.types import Assurance, TxWitness, WitnessEvidence


def _integer(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def latest_evidence(invoice_id: int, *, cutoff: datetime) -> WitnessEvidence | None:
    rows = db.session.scalars(db.select(PaymentWitnessCheck).where(
        PaymentWitnessCheck.invoice_id == invoice_id, PaymentWitnessCheck.created_at >= cutoff,
    ).order_by(PaymentWitnessCheck.created_at.desc(), PaymentWitnessCheck.id.desc()).limit(200)).all()
    parsed: dict[str, list[tuple[str, str, datetime, TxWitness]]] = defaultdict(list)
    observed: set[tuple[str, str]] = set()
    for row in rows:
        for data in row.txs:
            if not isinstance(data, dict):
                continue
            tx_hash, verdict, height = data.get("tx_hash"), data.get("verdict"), _integer(data.get("primary_height"))
            if not isinstance(tx_hash, str) or height is None or verdict not in ("agree", "inconclusive", "conflict"):
                continue
            # Newest row per node wins, except that a conflict stays: a later "agree" from the same
            # node does not erase it inside the evidence window.
            if (row.node_id, tx_hash) in observed and verdict != "conflict":
                continue
            observed.add((row.node_id, tx_hash))
            assurance: Assurance = "amount" if row.assurance == "amount" else "inclusion"
            proof = TxWitness(tx_hash, height, verdict, "witness",
                              _integer(data.get("witness_confirmations")), assurance=assurance,
                              witness_amount_atomic=_integer(data.get("witness_amount_atomic")),
                              subaddr_index=_integer(data.get("subaddr_index")))
            parsed[tx_hash].append((row.node_id, row.operator, row.created_at, proof))

    evidence: dict[str, TxWitness] = {}
    node_ids: set[str] = set()
    times: list[datetime] = []
    for key, candidates in parsed.items():
        conflict = next((candidate for candidate in candidates if candidate[3].verdict == "conflict"), None)
        if conflict is not None:
            node, _, checked_at, proof = conflict
            evidence[key] = proof
            node_ids.add(node)
            times.append(checked_at)
            continue
        agrees = [candidate for candidate in candidates if candidate[3].verdict == "agree"]
        if not agrees:
            continue
        _, _, _, proof = next((candidate for candidate in agrees if candidate[3].assurance == "amount"), agrees[0])
        matching = [candidate for candidate in agrees if (
            candidate[3].primary_height, candidate[3].assurance,
            candidate[3].witness_amount_atomic, candidate[3].subaddr_index,
        ) == (proof.primary_height, proof.assurance, proof.witness_amount_atomic, proof.subaddr_index)]
        if proof.assurance == "amount" and any(candidate[3].assurance == "amount" and
                                                 candidate[3].primary_height == proof.primary_height and
                                                 candidate not in matching for candidate in agrees):
            proof = replace(proof, verdict="conflict")
        confirmations = min((candidate[3].witness_confirmations or 0 for candidate in matching), default=0)
        evidence[key] = replace(proof, agreeing_nodes=len({candidate[1] for candidate in matching}),
                                witness_confirmations=confirmations)
        node_ids.update(candidate[0] for candidate in matching)
        times.extend(candidate[2] for candidate in matching)
    return WitnessEvidence(min(times), tuple(sorted(node_ids)), evidence) if times else None
