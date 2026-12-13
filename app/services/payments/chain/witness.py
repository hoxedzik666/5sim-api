"""Judge independent chain observations and persist normalized inclusion evidence."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from time import monotonic_ns
from typing import Literal

from app.extensions import db
from app.models import PaymentTransaction, PaymentWitnessCheck
from app.services.payments.chain.rpc_transport import MAX_HEIGHT, MAX_LOOKUP, TX_HASH, RpcError
from app.services.payments.chain.types import BlockView, ChainInfo, ChainWitness, NodeConfig, TxView, TxWitness, Verdict

Method = Literal["block_inclusion", "get_transactions"]


@dataclass(frozen=True)
class Candidate:
    tx_hash: str
    height: int
    confirmations: int


@dataclass(frozen=True)
class NodeCheck:
    node: NodeConfig
    method: Method
    chain: ChainInfo | None
    proofs: tuple[TxWitness, ...]
    latency_ms: int


@dataclass(frozen=True)
class WitnessRun:
    checks: tuple[NodeCheck, ...]
    verdict: Verdict
    required: int
    min_agree: int
    checked_at: datetime
    agreed_hashes: frozenset[str] = frozenset()


def _validate(candidates: Sequence[Candidate], required: int) -> None:
    if type(required) is not int or not 1 <= required <= 1_000_000:
        raise ValueError("invalid_witness_confirmations")
    seen = set()
    for candidate in candidates:
        if (not isinstance(candidate.tx_hash, str) or not TX_HASH.fullmatch(candidate.tx_hash)
                or type(candidate.height) is not int or not 0 <= candidate.height <= MAX_HEIGHT
                or type(candidate.confirmations) is not int or not 0 <= candidate.confirmations <= MAX_HEIGHT
                or candidate.tx_hash in seen):
            raise ValueError("invalid_witness_candidate")
        seen.add(candidate.tx_hash)


def _proof(
    candidate: Candidate, verdict: Verdict, reason: str, *, confirmations: int | None = None, block_hash: str | None = None,
) -> TxWitness:
    return TxWitness(candidate.tx_hash, candidate.height, verdict, reason, confirmations, block_hash,
                     agreeing_nodes=int(verdict == "agree"))


def _judge_one(
    candidate: Candidate, chain: ChainInfo, block: BlockView | RpcError | None, tx: TxView | RpcError | None,
    required: int, mismatch_since: int | None,
) -> TxWitness:
    if chain.untrusted:
        return _proof(candidate, "inconclusive", "untrusted_bootstrap")
    if not chain.synchronized:
        return _proof(candidate, "inconclusive", "not_synchronized")
    if isinstance(tx, TxView) and tx.double_spend_seen:
        return _proof(candidate, "conflict", "double_spend")
    if candidate.confirmations < required:
        return _proof(candidate, "inconclusive", "primary_unconfirmed")
    if isinstance(block, BlockView) and block.orphan:
        return _proof(candidate, "inconclusive", "orphan")
    available = max(0, chain.height - candidate.height)
    if isinstance(block, BlockView) and candidate.tx_hash in block.tx_hashes:
        confirmations = min(block.depth + 1, available)
        if confirmations >= required:
            return _proof(candidate, "agree", "included", confirmations=confirmations, block_hash=block.hash)
        return _proof(candidate, "inconclusive", "witness_lagging", confirmations=confirmations, block_hash=block.hash)
    if isinstance(block, RpcError) and block.code != "refused":
        return _proof(candidate, "inconclusive", block.code)
    if isinstance(tx, RpcError):
        return _proof(candidate, "inconclusive", tx.code)
    if isinstance(tx, TxView):
        if available < required:
            return _proof(candidate, "inconclusive", "witness_lagging")
        if not tx.found:
            return _proof(candidate, "conflict", "tx_missing")
        if tx.in_pool:
            return _proof(candidate, "conflict", "in_pool")
        if tx.block_height != candidate.height:
            verdict: Verdict = "conflict" if mismatch_since is not None and chain.height - mismatch_since >= required else "inconclusive"
            return _proof(candidate, verdict, "height_mismatch")
        # A hash lookup cannot negate a contradictory block observed by the same daemon.
        if isinstance(block, BlockView):
            return _proof(candidate, "inconclusive", "inconsistent_witness")
        confirmations = min(tx.confirmations or 0, available)
        if confirmations >= required:
            return _proof(candidate, "agree", "tx_lookup", confirmations=confirmations)
        return _proof(candidate, "inconclusive", "witness_lagging", confirmations=confirmations)
    if isinstance(block, RpcError):
        return _proof(candidate, "inconclusive", block.code)
    if available < required:
        return _proof(candidate, "inconclusive", "witness_lagging")
    return _proof(candidate, "inconclusive", "tx_not_in_block" if block is not None else "unavailable")


def judge(
    candidates: Sequence[Candidate], chain_info: ChainInfo, blocks: Mapping[int, BlockView | RpcError],
    *, required: int, txs: Mapping[str, TxView | RpcError] | None = None,
    mismatch_since: Mapping[str, int] | None = None,
) -> list[TxWitness]:
    """Evaluate one independent witness. M1 absence alone is inconclusive."""
    _validate(candidates, required)
    return [
        _judge_one(candidate, chain_info, blocks.get(candidate.height), (txs or {}).get(candidate.tx_hash),
                   required, (mismatch_since or {}).get(candidate.tx_hash))
        for candidate in candidates
    ]


def _inspect(
    candidates: Sequence[Candidate], client: ChainWitness, required: int, since: Mapping[str, int],
) -> list[NodeCheck]:
    started = monotonic_ns()
    try:
        chain = client.chain_info()
    except RpcError as exc:
        failures = tuple(_proof(candidate, "inconclusive", exc.code) for candidate in candidates)
        return [NodeCheck(client.node, "block_inclusion", None, failures, (monotonic_ns() - started) // 1_000_000)]

    blocks: dict[int, BlockView | RpcError] = {}
    fallback: list[str] = []
    if chain.synchronized and not chain.untrusted:
        for height in sorted({candidate.height for candidate in candidates if candidate.height < chain.height}):
            try:
                blocks[height] = client.block_at(height)
            except RpcError as exc:
                blocks[height] = exc
        if client.node.transport == "tor" and getattr(client, "tx_lookup_enabled", False) is True:
            for candidate in candidates:
                block = blocks.get(candidate.height)
                missing = isinstance(block, BlockView) and not block.orphan and candidate.tx_hash not in block.tx_hashes
                refused = isinstance(block, RpcError) and block.code == "refused"
                if (missing or refused) and chain.height - candidate.height >= required:
                    fallback.append(candidate.tx_hash)

    lookups: dict[str, TxView | RpcError] = {}
    for start in range(0, len(fallback), MAX_LOOKUP):
        requested = fallback[start:start + MAX_LOOKUP]
        try:
            lookups.update((view.tx_hash, view) for view in client.lookup_txs(requested))
        except RpcError as exc:
            lookups.update(dict.fromkeys(requested, exc))
    proofs = judge(candidates, chain, blocks, required=required, txs=lookups, mismatch_since=since)
    latency = (monotonic_ns() - started) // 1_000_000
    methods: dict[Method, list[TxWitness]] = defaultdict(list)
    for proof in proofs:
        methods["get_transactions" if proof.tx_hash in lookups else "block_inclusion"].append(proof)
    return [NodeCheck(client.node, method, chain, tuple(entries), latency) for method, entries in methods.items()]


def collect(
    candidates: Sequence[Candidate], clients: Sequence[ChainWitness], *, required: int, min_agree: int = 1,
    mismatch_since: Mapping[tuple[str, str], int] | None = None,
) -> WitnessRun:
    """Collect outside the DB transaction. Supply clients in preferred retry order."""
    _validate(candidates, required)
    if type(min_agree) is not int or min_agree < 1:
        raise ValueError("invalid_witness_quorum")
    checked_at = datetime.now(timezone.utc)
    eligible = [candidate for candidate in candidates if candidate.confirmations >= required]
    if not eligible:
        return WitnessRun((), "inconclusive", required, min_agree, checked_at)
    operators: dict[str, set[str]] = defaultdict(set)
    block_hashes: dict[str, str] = {}
    primary_operators = {client.node.operator.casefold() for client in clients if client.node.role == "primary"}
    seen_nodes: set[str] = set()
    checks: list[NodeCheck] = []
    for client in clients:
        node = client.node
        operator = node.operator.casefold()
        if node.role != "witness" or node.id in seen_nodes or operator in primary_operators:
            continue
        seen_nodes.add(node.id)
        since = {key: height for (node_id, key), height in (mismatch_since or {}).items() if node_id == node.id}
        conflict = False
        for check in _inspect(eligible, client, required, since):
            adjusted = []
            for proof in check.proofs:
                if proof.verdict == "agree":
                    if proof.block_hash and block_hashes.setdefault(proof.tx_hash, proof.block_hash) != proof.block_hash:
                        proof = replace(proof, verdict="conflict", reason="block_hash_mismatch", agreeing_nodes=0)
                    else:
                        operators[proof.tx_hash].add(operator)
                conflict |= proof.verdict == "conflict"
                adjusted.append(proof)
            checks.append(replace(check, proofs=tuple(adjusted)))
        if conflict:
            return WitnessRun(tuple(checks), "conflict", required, min_agree, checked_at)
        if all(len(operators[candidate.tx_hash]) >= min_agree for candidate in eligible):
            return WitnessRun(tuple(checks), "agree", required, min_agree, checked_at, frozenset(operators))
    agreed = frozenset(key for key, votes in operators.items() if len(votes) >= min_agree)
    return WitnessRun(tuple(checks), "inconclusive", required, min_agree, checked_at, agreed)


def height_mismatch_starts(
    invoice_id: int, candidates: Sequence[Candidate], *, cutoff: datetime,
) -> dict[tuple[str, str], int]:
    """Return each witness's continuous mismatch run for current primary heights.

    Read while taking the candidate snapshot and pass the result to collect after ending the read transaction.
    """
    heights = {candidate.tx_hash: candidate.height for candidate in candidates}
    if not heights:
        return {}
    rows = db.session.scalars(db.select(PaymentWitnessCheck).where(
        PaymentWitnessCheck.invoice_id == invoice_id, PaymentWitnessCheck.created_at >= cutoff,
    ).order_by(PaymentWitnessCheck.created_at.desc(), PaymentWitnessCheck.id.desc()).limit(200)).all()
    starts: dict[tuple[str, str], int] = {}
    ended: set[tuple[str, str]] = set()
    for row in rows:
        for data in row.txs:
            if not isinstance(data, dict):
                continue
            tx_hash = data.get("tx_hash")
            if not isinstance(tx_hash, str) or tx_hash not in heights:
                continue
            key = row.node_id, tx_hash
            if key in ended:
                continue
            if (data.get("primary_height") != heights[tx_hash] or data.get("reason") != "height_mismatch"
                    or type(row.witness_height) is not int or row.witness_height > starts.get(key, MAX_HEIGHT)):
                ended.add(key)
            else:
                starts[key] = row.witness_height
    return starts


def _summary(proofs: tuple[TxWitness, ...]) -> TxWitness:
    rank = {"agree": 0, "inconclusive": 1, "conflict": 2}
    return max(proofs, key=lambda proof: rank[proof.verdict])


def persist(invoice_id: int, run: WitnessRun) -> list[PaymentWitnessCheck]:
    """Append checks and stamp current transactions once, in the caller's write transaction."""
    rows = []
    for check in run.checks:
        summary = _summary(check.proofs)
        chain = check.chain
        entries = [{
            "tx_hash": proof.tx_hash, "primary_height": proof.primary_height, "witness_height": chain.height if chain else None,
            "witness_confirmations": proof.witness_confirmations, "block_hash": proof.block_hash,
            "verdict": proof.verdict, "reason": proof.reason,
        } for proof in check.proofs]
        row = PaymentWitnessCheck(
            invoice_id=invoice_id, node_id=check.node.id, operator=check.node.operator, transport=check.node.transport,
            method=check.method, assurance="inclusion", verdict=summary.verdict, reason=summary.reason,
            witness_height=chain.height if chain else None, witness_top_hash=chain.top_block_hash if chain else None,
            txs=entries, latency_ms=check.latency_ms, created_at=run.checked_at,
        )
        rows.append(row)
    if not rows:
        return rows
    db.session.add_all(rows)
    db.session.flush()
    if not run.agreed_hashes or run.verdict == "conflict":
        return rows

    stamped: set[str] = set()
    # Prefer the M1 record (which also carries a block hash) for the set-once references.
    for row in sorted(rows, key=lambda item: item.method != "block_inclusion"):
        for data in row.txs:
            key = data["tx_hash"]
            if data["verdict"] != "agree" or key not in run.agreed_hashes or key in stamped:
                continue
            db.session.execute(db.update(PaymentTransaction).where(
                PaymentTransaction.invoice_id == invoice_id, PaymentTransaction.tx_hash == key,
                PaymentTransaction.height == data["primary_height"], PaymentTransaction.confirmations >= run.required,
                PaymentTransaction.locked.is_(False), PaymentTransaction.double_spend_seen.is_(False),
                PaymentTransaction.witness_verified_at.is_(None), PaymentTransaction.witness_check_id.is_(None),
                PaymentTransaction.witness_block_hash.is_(None), PaymentTransaction.witness_assurance.is_(None),
            ).values(witness_verified_at=run.checked_at, witness_check_id=row.id,
                     witness_block_hash=data["block_hash"], witness_assurance="inclusion"))
            stamped.add(key)
    return rows
