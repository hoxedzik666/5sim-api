"""Normalize monerod responses into ChainWitness data, without retaining raw RPC bodies."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.services.payments.chain.rpc_transport import MAX_HEIGHT, MAX_LOOKUP, TX_HASH, RpcError, RpcMethod, RpcTransport
from app.services.payments.chain.types import BlockView, ChainInfo, NodeConfig, TxView


def _object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise RpcError("contract_error")
    return value


def _number(value: Any) -> int:
    if type(value) is not int or not 0 <= value <= MAX_HEIGHT:
        raise RpcError("contract_error")
    return value


def _boolean(value: Any) -> bool:
    if type(value) is not bool:
        raise RpcError("contract_error")
    return value


def _hash(value: Any) -> str:
    if not isinstance(value, str) or not TX_HASH.fullmatch(value):
        raise RpcError("contract_error")
    return value


def _hashes(value: Any) -> frozenset[str]:
    if not isinstance(value, list):
        raise RpcError("contract_error")
    hashes = frozenset(_hash(item) for item in value)
    if len(hashes) != len(value):
        raise RpcError("contract_error")
    return hashes


class DaemonWitness:
    def __init__(self, node: NodeConfig, *, rpc: RpcTransport, txhash_lookup: str = "never") -> None:
        if txhash_lookup not in ("never", "tor_only"):
            raise ValueError("invalid_txhash_lookup_policy")
        self.node = node
        self._rpc = rpc
        self.tx_lookup_enabled = txhash_lookup == "tor_only" and node.transport == "tor"

    def _result(self, method: RpcMethod, params: Mapping[str, Any]) -> dict[str, Any]:
        data = self._rpc.call(self.node, method, params)
        if method != "get_transactions":
            if data.get("jsonrpc") != "2.0" or data.get("id") != "0":
                raise RpcError("contract_error")
            if "error" in data:
                if "result" in data or not isinstance(data["error"], dict):
                    raise RpcError("contract_error")
                raise RpcError("refused")
            data = _object(data.get("result"))
        status = data.get("status")
        if type(status) is not str:
            raise RpcError("contract_error")
        if status != "OK":
            raise RpcError("refused")
        return data

    def chain_info(self) -> ChainInfo:
        data = self._result("get_info", {})
        if data.get("nettype") != self._rpc.network:
            raise RpcError("contract_error")
        height = _number(data.get("height"))
        if height == 0:
            raise RpcError("contract_error")
        return ChainInfo(height, _hash(data.get("top_block_hash")), _boolean(data.get("synchronized")),
                         _boolean(data.get("untrusted")), _boolean(data.get("restricted")))

    def _block(self, method: RpcMethod, height: int) -> BlockView:
        data = self._result(method, {"height": height})
        if _boolean(data.get("untrusted")):
            raise RpcError("refused")
        header = _object(data.get("block_header"))
        if _number(header.get("height")) != height:
            raise RpcError("contract_error")
        hashes: frozenset[str] = frozenset()
        if method == "get_block":
            # monerod can omit the vector when the block has no non-miner transactions.
            hashes = _hashes(data.get("tx_hashes", []))
            if _number(header.get("num_txes")) != len(hashes):
                raise RpcError("contract_error")
        return BlockView(height, _hash(header.get("hash")), _number(header.get("depth")),
                         _boolean(header.get("orphan_status")), hashes)

    def block_at(self, height: int) -> BlockView:
        return self._block("get_block", height)

    def header_at(self, height: int) -> BlockView:
        """Fetch public block metadata for the health probe without downloading the block."""
        return self._block("get_block_header_by_height", height)

    def lookup_txs(self, tx_hashes: Sequence[str]) -> list[TxView]:
        if not self.tx_lookup_enabled:
            raise RpcError("refused")
        hashes = list(tx_hashes)
        if len(hashes) > MAX_LOOKUP or len(_hashes(hashes)) != len(hashes):
            raise RpcError("contract_error")
        if not hashes:
            return []
        data = self._result("get_transactions", {"txs_hashes": hashes})
        if _boolean(data.get("untrusted")):
            raise RpcError("refused")
        found = data.get("txs", [])
        missed = _hashes(data.get("missed_tx", []))
        if not isinstance(found, list) or len(found) + len(missed) != len(hashes):
            raise RpcError("contract_error")
        views = {key: TxView(key, False, False, None, None, False) for key in missed}
        for item in found:
            tx = _object(item)
            key = _hash(tx.get("tx_hash"))
            if key in views:
                raise RpcError("contract_error")
            in_pool = _boolean(tx.get("in_pool"))
            views[key] = TxView(key, True, in_pool, None if in_pool else _number(tx.get("block_height")),
                                None if in_pool else _number(tx.get("confirmations")), _boolean(tx.get("double_spend_seen")))
        if views.keys() != set(hashes):
            raise RpcError("contract_error")
        return [views[key] for key in hashes]
