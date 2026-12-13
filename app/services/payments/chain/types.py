"""Normalized chain data. Providers never pass raw RPC responses to the verifier."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

NodeRole = Literal["primary", "witness"]
Transport = Literal["tor", "tls", "docker"]
Verdict = Literal["agree", "inconclusive", "conflict"]
Assurance = Literal["inclusion", "amount"]
HealthStatus = Literal["healthy", "lagging", "unreachable", "unsynced", "forked", "unknown"]


@dataclass(frozen=True)
class NodeConfig:
    id: str
    role: NodeRole
    operator: str
    transport: Transport
    url: str
    active: bool = False
    secret: str | None = None
    tls_fingerprints: tuple[str, ...] = ()
    probe_interval_s: int = 60
    monthly_request_budget: int | None = None


@dataclass(frozen=True)
class ChainInfo:
    height: int
    top_block_hash: str
    synchronized: bool
    untrusted: bool
    restricted: bool


@dataclass(frozen=True)
class BlockView:
    height: int
    hash: str
    depth: int
    orphan: bool
    tx_hashes: frozenset[str]


@dataclass(frozen=True)
class TxView:
    tx_hash: str
    found: bool
    in_pool: bool
    block_height: int | None
    confirmations: int | None
    double_spend_seen: bool


class ChainWitness(Protocol):
    node: NodeConfig

    def chain_info(self) -> ChainInfo: ...
    def block_at(self, height: int) -> BlockView: ...
    def lookup_txs(self, tx_hashes: Sequence[str]) -> list[TxView]: ...


@dataclass(frozen=True)
class TxWitness:
    tx_hash: str
    primary_height: int
    verdict: Verdict
    reason: str
    witness_confirmations: int | None = None
    block_hash: str | None = None
    assurance: Assurance = "inclusion"
    witness_amount_atomic: int | None = None
    subaddr_index: int | None = None
    agreeing_nodes: int = 1


@dataclass(frozen=True)
class WitnessEvidence:
    checked_at: datetime
    node_ids: tuple[str, ...]
    txs: Mapping[str, TxWitness]


@dataclass(frozen=True)
class NodeHealth:
    status: HealthStatus
    intake_paused: bool
    reason: str | None
    witness_available: bool
