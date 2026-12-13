"""Validation of owner-provided daemon inventories, without DNS or RPC."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.payments.chain import nodes

EXAMPLE = Path(__file__).resolve().parents[1] / "infra/payments/monero-nodes.example.json"
SOCKS = "socks5h://tor:9050"


@pytest.fixture
def inventory(tmp_path):
    data = json.loads(EXAMPLE.read_text())
    path = tmp_path / "nodes.json"

    def load(**kwargs):
        path.write_text(json.dumps(data))
        return nodes.load(path, tor_socks=SOCKS, secrets_dir=tmp_path, **kwargs)

    return data, load


def test_example_file_is_valid_for_stagenet():
    loaded = nodes.from_config({"MONERO_NODES_FILE": EXAMPLE, "MONERO_TOR_SOCKS": SOCKS})
    assert len(loaded) == 3
    assert [node.id for node in loaded if node.active] == ["stagenet-primary"]


@pytest.mark.parametrize(
    ("updates", "code"),
    [
        ({"url": "http://example.test:38081"}, "invalid_endpoint"),
        ({"url": "http://aaaaaaaaaaaaaaaa.onion:38081"}, "invalid_endpoint"),
        ({"url": "http://" + "a" * 56 + ".onion:0"}, "invalid_endpoint"),
        ({"url": "https://example.test:443", "transport": "tls"}, "tls_fingerprint_required"),
        ({"url": "https://" + "a" * 56 + ".onion:443", "transport": "tls"}, "onion_requires_tor"),
        ({"url": "http://monerod:38081", "transport": "docker"}, "docker_requires_self"),
        ({"url": "http://private-user:sentinel@host:38081"}, "invalid_endpoint"),
        ({"secret": "monero_node_missing"}, "missing_node_secret"),
        ({"secret": "../unsafe"}, "invalid_secret_name"),
        ({"probe_interval_s": True}, "invalid_probe_interval"),
        ({"active": "true"}, "invalid_node_flags"),
    ],
)
def test_rejects_bad_node_values(inventory, updates, code):
    data, load = inventory
    data["nodes"][0].update(updates)
    with pytest.raises(nodes.NodeConfigError, match=f"^{code}$"):
        load()


def test_two_active_primaries(inventory):
    data, load = inventory
    data["nodes"][1].update(role="primary", active=True)
    with pytest.raises(nodes.NodeConfigError, match="active_primary_count"):
        load()


def test_shared_operator_across_pools(inventory):
    data, load = inventory
    data["nodes"][1]["operator"] = data["nodes"][0]["operator"].upper() + " "
    with pytest.raises(nodes.NodeConfigError, match="shared_operator"):
        load()


def test_fewer_than_two_independent_witnesses(inventory):
    data, load = inventory
    data["nodes"][2]["operator"] = data["nodes"][1]["operator"]
    with pytest.raises(nodes.NodeConfigError, match="insufficient_independent_witnesses"):
        load()


def test_network_mismatch(inventory):
    _, load = inventory
    with pytest.raises(nodes.NodeConfigError, match="network_mismatch"):
        load(network="mainnet")


def test_optional_witness_requires_self(inventory):
    data, load = inventory
    with pytest.raises(nodes.NodeConfigError, match="witness_required"):
        load(witness_required=False)
    data["nodes"][0].update(operator="self", transport="docker", url="http://monerod:38081")
    assert load(witness_required=False)[0].operator == "self"


@pytest.mark.parametrize("proxy", ["", "socks5://tor:9050", "socks5h://user:pw@tor:9050", "socks5h://host.onion:9050"])
def test_tor_proxy_is_mandatory(proxy):
    with pytest.raises(nodes.NodeConfigError):
        nodes.from_config({"MONERO_NODES_FILE": EXAMPLE, "MONERO_TOR_SOCKS": proxy})
