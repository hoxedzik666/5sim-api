"""M1/M2 witness verdicts, privacy policy and independent-operator quorum."""
from __future__ import annotations

from dataclasses import replace

import pytest

from app.services.payments.chain.rpc_transport import RpcError
from app.services.payments.chain.types import BlockView, ChainInfo, NodeConfig, TxView
from app.services.payments.chain.witness import Candidate, collect, judge

TX = "a" * 64
OTHER = "b" * 64
HASH = "c" * 64
TIP = "d" * 64
CANDIDATE = Candidate(TX, 100, 10)
CHAIN = ChainInfo(110, TIP, True, False, True)
BLOCK = BlockView(100, HASH, 9, False, frozenset({TX}))
EMPTY = replace(BLOCK, tx_hashes=frozenset())
MISSED = TxView(TX, False, False, None, None, False)
FOUND = TxView(TX, True, False, 100, 10, False)


@pytest.mark.parametrize(
    ("info", "block", "tx", "since", "verdict", "reason"),
    [
        (CHAIN, BLOCK, None, None, "agree", "included"),
        (replace(CHAIN, synchronized=False), BLOCK, None, None, "inconclusive", "not_synchronized"),
        (replace(CHAIN, untrusted=True), BLOCK, None, None, "inconclusive", "untrusted_bootstrap"),
        (CHAIN, replace(BLOCK, depth=8), None, None, "inconclusive", "witness_lagging"),
        (replace(CHAIN, height=109), BLOCK, None, None, "inconclusive", "witness_lagging"),
        (CHAIN, replace(BLOCK, orphan=True), None, None, "inconclusive", "orphan"),
        (CHAIN, EMPTY, None, None, "inconclusive", "tx_not_in_block"),
        (CHAIN, EMPTY, MISSED, None, "conflict", "tx_missing"),
        (replace(CHAIN, height=109), EMPTY, MISSED, None, "inconclusive", "witness_lagging"),
        (CHAIN, EMPTY, replace(FOUND, in_pool=True, block_height=None), None, "conflict", "in_pool"),
        (CHAIN, EMPTY, replace(FOUND, double_spend_seen=True), None, "conflict", "double_spend"),
        (CHAIN, EMPTY, replace(FOUND, block_height=101), None, "inconclusive", "height_mismatch"),
        (CHAIN, EMPTY, replace(FOUND, block_height=101), 101, "inconclusive", "height_mismatch"),
        (CHAIN, EMPTY, replace(FOUND, block_height=101), 100, "conflict", "height_mismatch"),
        (CHAIN, EMPTY, FOUND, None, "inconclusive", "inconsistent_witness"),
        (CHAIN, RpcError("refused"), FOUND, None, "agree", "tx_lookup"),
        (CHAIN, RpcError("refused"), None, None, "inconclusive", "refused"),
        (CHAIN, RpcError("unavailable"), None, None, "inconclusive", "unavailable"),
        (CHAIN, RpcError("contract_error"), None, None, "inconclusive", "contract_error"),
    ],
)
def test_judge(info, block, tx, since, verdict, reason):
    proofs = judge([CANDIDATE], info, {100: block}, required=10,
                   txs={TX: tx} if tx else None, mismatch_since={TX: since} if since is not None else None)
    assert len(proofs) == 1
    assert (proofs[0].tx_hash, proofs[0].primary_height, proofs[0].verdict, proofs[0].reason) == (TX, 100, verdict, reason)
    assert proofs[0].assurance == "inclusion"


class FakeWitness:
    def __init__(self, node_id, *, operator=None, block=BLOCK, tx=None, lookup=False, chain=CHAIN, transport="tor"):
        self.node = NodeConfig(node_id, "witness", operator or node_id, transport, "fixture")
        self.block = block
        self.tx = tx
        self.tx_lookup_enabled = lookup
        self.chain = chain
        self.calls = []

    def chain_info(self):
        self.calls.append("info")
        if isinstance(self.chain, RpcError):
            raise self.chain
        return self.chain

    def block_at(self, height):
        self.calls.append(("block", height))
        if isinstance(self.block, RpcError):
            raise self.block
        return self.block

    def lookup_txs(self, keys):
        self.calls.append(("lookup", tuple(keys)))
        return [self.tx]


def test_collect_batches_shared_height_and_stops_at_quorum():
    a = FakeWitness("a", block=replace(BLOCK, tx_hashes=frozenset({TX, OTHER})))
    b = FakeWitness("b")
    run = collect([CANDIDATE, Candidate(OTHER, 100, 10)], [a, b], required=10)
    assert run.verdict == "agree"
    assert a.calls == ["info", ("block", 100)]
    assert not b.calls
    assert run.checks[0].method == "block_inclusion"


def test_collect_counts_unique_operators_and_skips_duplicate_nodes():
    a = FakeWitness("a", operator="same")
    b = FakeWitness("b", operator="SAME")
    run = collect([CANDIDATE], [a, a, b], required=10, min_agree=2)
    assert run.verdict == "inconclusive"
    assert len(run.checks) == 2
    assert a.calls == ["info", ("block", 100)]


def test_collect_conflict_overrides_previous_agreement():
    a = FakeWitness("a")
    b = FakeWitness("b", block=EMPTY, tx=MISSED, lookup=True)
    run = collect([CANDIDATE], [a, b], required=10, min_agree=2)
    assert run.verdict == "conflict"
    assert [check.proofs[0].verdict for check in run.checks] == ["agree", "conflict"]
    assert run.checks[1].method == "get_transactions"


def test_collect_treats_incompatible_block_hashes_as_conflict():
    a = FakeWitness("a")
    b = FakeWitness("b", block=replace(BLOCK, hash="e" * 64))
    run = collect([CANDIDATE], [a, b], required=10, min_agree=2)
    assert run.verdict == "conflict"
    assert run.checks[-1].proofs[0].reason == "block_hash_mismatch"


@pytest.mark.parametrize(
    "client",
    [FakeWitness("a", block=EMPTY, transport="tls", lookup=True),
     FakeWitness("b", block=RpcError("contract_error"), lookup=True),
     FakeWitness("c", block=RpcError("unavailable"), lookup=True),
     FakeWitness("d", block=replace(BLOCK, orphan=True), lookup=True)],
)
def test_collect_does_not_fall_back_on_disallowed_transports_or_unverified_data(client):
    assert collect([CANDIDATE], [client], required=10).verdict == "inconclusive"
    assert client.calls == ["info", ("block", 100)]


def test_collect_records_refusal_and_tries_next_witness():
    a = FakeWitness("a", block=RpcError("refused"))
    b = FakeWitness("b")
    run = collect([CANDIDATE], [a, b], required=10)
    assert run.verdict == "agree"
    assert [(check.node.id, check.proofs[0].reason) for check in run.checks] == [("a", "refused"), ("b", "included")]
