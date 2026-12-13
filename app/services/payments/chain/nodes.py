"""Validate the owner-managed daemon inventory without resolving or connecting to any host."""
from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.services.payments.chain.types import NodeConfig

_NETWORKS = ("stagenet", "testnet", "mainnet")
_NODE_KEYS = frozenset({
    "id", "role", "operator", "transport", "url", "active", "secret", "tls_fingerprints",
    "probe_interval_s", "monthly_request_budget", "witness_required",
})
_HOST = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_ENDPOINTS = {
    "tor": r"http://([a-z2-7]{56}\.onion):([0-9]{1,5})",
    "tls": rf"https://({_HOST}(?:\.{_HOST})*):([0-9]{{1,5}})",
    "docker": r"http://([a-z][a-z0-9-]{0,62}):([0-9]{1,5})",
}
_PROXY = re.compile(rf"socks5h://({_HOST}(?:\.{_HOST})*):([0-9]{{1,5}})")
_PIN = r"sha256:[0-9a-fA-F]{64}"
_SECRET = r"monero_node_[a-z0-9_]{1,40}"
_MAX_FILE_BYTES = 64 * 1024


class NodeConfigError(RuntimeError):
    """A safe, fixed error code for an invalid inventory or transport configuration."""


def _matches(pattern: str, value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def _endpoint(pattern: str | re.Pattern[str], url: Any) -> tuple[str, int]:
    match = re.fullmatch(pattern, url) if isinstance(url, str) and len(url) <= 270 else None
    if match is None or not 1 <= int(match[2]) <= 65535:
        raise NodeConfigError("invalid_endpoint")
    return match[1].lower(), int(match[2])


def validate_transport(node: NodeConfig) -> None:
    """Check transport again at the RPC boundary, including directly built NodeConfig objects."""
    if node.transport not in _ENDPOINTS:
        raise NodeConfigError("invalid_transport")
    host, _ = _endpoint(_ENDPOINTS[node.transport], node.url)
    if node.transport == "docker" and (host == "localhost" or node.operator != "self"):
        raise NodeConfigError("docker_requires_self")
    if node.transport == "tls":
        if host.endswith(".onion") or host == "onion":
            raise NodeConfigError("onion_requires_tor")
        if not 1 <= len(node.tls_fingerprints) <= 4 or any(not _matches(_PIN, pin) for pin in node.tls_fingerprints):
            raise NodeConfigError("tls_fingerprint_required")


def proxy_address(value: str) -> tuple[str, int]:
    host, port = _endpoint(_PROXY, value)
    if host.endswith(".onion") or host == "onion":
        raise NodeConfigError("invalid_tor_proxy")
    return host, port


def secret_path(directory: str | Path, name: str) -> Path:
    if not _matches(_SECRET, name):
        raise NodeConfigError("invalid_secret_name")
    return Path(directory) / name


def _parse_node(value: Any, secrets_dir: str | Path) -> NodeConfig:
    if not isinstance(value, dict) or value.keys() - _NODE_KEYS:
        raise NodeConfigError("invalid_node")
    node_id, operator = value.get("id"), value.get("operator")
    if (not isinstance(node_id, str) or not re.fullmatch(r"[a-z0-9-]{1,40}", node_id)
            or not isinstance(operator, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,63}", operator)):
        raise NodeConfigError("invalid_node_identity")
    role, transport, url = value.get("role"), value.get("transport"), value.get("url")
    active, required = value.get("active", False), value.get("witness_required", True)
    if role not in ("primary", "witness") or transport not in ("tor", "tls", "docker") or not isinstance(url, str):
        raise NodeConfigError("invalid_node_role_or_transport")
    if type(active) is not bool or type(required) is not bool or (active and role != "primary"):
        raise NodeConfigError("invalid_node_flags")
    operator = operator.strip().lower()
    if not required and operator != "self":
        raise NodeConfigError("witness_required")
    interval, budget = value.get("probe_interval_s", 60), value.get("monthly_request_budget")
    if type(interval) is not int or not 1 <= interval <= 86400:
        raise NodeConfigError("invalid_probe_interval")
    if budget is not None and (type(budget) is not int or not 1 <= budget <= 2**31 - 1):
        raise NodeConfigError("invalid_request_budget")
    pins = value.get("tls_fingerprints", [])
    if not isinstance(pins, list) or (transport != "tls" and pins):
        raise NodeConfigError("invalid_tls_fingerprints")
    secret = value.get("secret")
    if secret is not None and not secret_path(secrets_dir, secret).is_file():
        raise NodeConfigError("missing_node_secret")
    node = NodeConfig(node_id, role, operator, transport, url, active, secret, tuple(pins), interval, budget)
    validate_transport(node)
    return node


def _unique_json(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def load(
    path: str | Path, *, network: str = "stagenet", tor_socks: str = "",
    secrets_dir: str | Path = "/run/secrets", witness_required: bool = True,
) -> list[NodeConfig]:
    """Read inventory version 1. Errors contain codes only, never URL, path, or JSON."""
    try:
        with Path(path).open("rb") as stream:
            data = stream.read(_MAX_FILE_BYTES + 1)
        if len(data) > _MAX_FILE_BYTES:
            raise ValueError("file too large")
        inventory = json.loads(data, parse_float=str, object_pairs_hook=_unique_json)
    except (OSError, ValueError, RecursionError):
        raise NodeConfigError("invalid_nodes_file") from None

    if (not isinstance(inventory, dict) or inventory.keys() != {"version", "network", "nodes"}
            or type(inventory["version"]) is not int or inventory["version"] != 1
            or not isinstance(inventory["nodes"], list) or len(inventory["nodes"]) > 32):
        raise NodeConfigError("invalid_nodes_schema")
    if network not in _NETWORKS or inventory["network"] != network:
        raise NodeConfigError("network_mismatch")
    nodes = [_parse_node(value, secrets_dir) for value in inventory["nodes"]]
    primaries = [node for node in nodes if node.role == "primary"]
    witnesses = [node for node in nodes if node.role == "witness"]
    active = [node for node in primaries if node.active]
    if len(active) != 1:
        raise NodeConfigError("active_primary_count")
    if len({node.id for node in nodes}) != len(nodes) or len({node.url.lower() for node in nodes}) != len(nodes):
        raise NodeConfigError("duplicate_node")
    if len({node.operator for node in witnesses}) < 2:
        raise NodeConfigError("insufficient_independent_witnesses")
    if {node.operator for node in primaries} & {node.operator for node in witnesses}:
        raise NodeConfigError("shared_operator")
    if type(witness_required) is not bool or (not witness_required and active[0].operator != "self"):
        raise NodeConfigError("witness_required")
    if any(node.transport == "tor" for node in nodes):
        proxy_address(tor_socks)
    return nodes


def from_config(config: Mapping[str, Any], *, witness_required: bool = True) -> list[NodeConfig]:
    """Load at payments worker startup and on a job after inventory changes."""
    path = config.get("MONERO_NODES_FILE")
    if not path or not isinstance(path, (str, Path)):
        raise NodeConfigError("missing_nodes_file")
    return load(path, network=config.get("MONERO_NETWORK", "stagenet"),
                tor_socks=config.get("MONERO_TOR_SOCKS", ""),
                secrets_dir=config.get("MONERO_SECRETS_DIR", "/run/secrets"), witness_required=witness_required)
