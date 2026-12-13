"""Exercise RPC preparation and daemon schemas with in-process HTTP adapter fakes."""
from __future__ import annotations

import hashlib
import io
import json
import socket
from dataclasses import replace
from ssl import SSLSocket
from unittest.mock import Mock

import pytest
import requests
from urllib3.connection import HTTPSConnection
from urllib3.exceptions import SSLError

from app.services.payments.chain.daemon import DaemonWitness
from app.services.payments.chain.rpc_transport import RpcError, RpcTransport, _pin_adapter
from app.services.payments.chain.types import NodeConfig, TxView

NODE = NodeConfig("w1", "witness", "witness-one", "tor", "http://" + "a" * 56 + ".onion:38081")
SOCKS = "socks5h://tor:9050"
HASH = "a" * 64
BLOCK_HASH = "b" * 64
INFO = {"status": "OK", "nettype": "stagenet", "height": 111, "top_block_hash": BLOCK_HASH,
        "synchronized": True, "untrusted": False, "restricted": True}


def _envelope(result):
    return {"jsonrpc": "2.0", "id": "0", "result": result}


def _response(value=None, *, status=200, content_type="application/json", headers=None, raw=None):
    response = requests.Response()
    response.status_code = status
    response.headers.update({"Content-Type": content_type, **(headers or {})})
    response.raw = io.BytesIO(raw if raw is not None else json.dumps(value).encode())
    return response


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("RPC test attempted real network I/O")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", forbidden)


@pytest.fixture
def adapter(monkeypatch):
    def install(*responses):
        calls = []
        pending = iter(responses)

        def send(self, request, **kwargs):
            calls.append((request.copy(), kwargs))
            return next(pending)

        monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
        return calls

    return install


def test_tor_transport_never_resolves_dns_and_disables_trust_env(monkeypatch, adapter):
    responses = adapter(_response(_envelope(INFO)), _response(_envelope(INFO)), _response(_envelope(INFO)))
    trust_env = []
    prepare = requests.Session.prepare_request

    def capture(session, request):
        trust_env.append(session.trust_env)
        return prepare(session, request)

    monkeypatch.setattr(requests.Session, "prepare_request", capture)
    monkeypatch.setenv("HTTP_PROXY", "http://unexpected.test:8080")
    monkeypatch.setenv("ALL_PROXY", "http://unexpected.test:8080")
    first = DaemonWitness(NODE, rpc=RpcTransport(tor_socks=SOCKS))
    assert first.chain_info().height == 111
    assert first.chain_info().restricted
    assert DaemonWitness(NODE, rpc=RpcTransport(tor_socks=SOCKS)).chain_info().synchronized
    assert trust_env == [False, False, False]
    request, options = responses[0]
    assert request.url == NODE.url + "/json_rpc"
    assert options["proxies"]["http"].startswith("socks5h://")
    assert options["proxies"]["http"].endswith("@tor:9050")
    assert options["proxies"]["https"] == options["proxies"]["http"]
    assert options["stream"] is True and options["verify"] is True
    assert options["proxies"] == responses[1][1]["proxies"]
    assert options["proxies"] != responses[2][1]["proxies"]


def test_missing_proxy_or_quota_fails_closed():
    with pytest.raises(RpcError, match="^refused$"):
        DaemonWitness(NODE, rpc=RpcTransport()).chain_info()
    with pytest.raises(RpcError, match="^budget_exhausted$"):
        DaemonWitness(replace(NODE, monthly_request_budget=10), rpc=RpcTransport(tor_socks=SOCKS)).chain_info()


def test_tls_pin_is_enforced_before_http(monkeypatch):
    cert = b"fixture-certificate-der"
    pin = "sha256:" + hashlib.sha256(cert).hexdigest()

    def verified_connect(connection):
        connection.sock = Mock(spec=SSLSocket)
        connection.sock.getpeercert.return_value = cert
        connection.sock.close = Mock()

    monkeypatch.setattr(HTTPSConnection, "connect", verified_connect)
    for allowed in [pin, "sha256:" + "f" * 64]:
        pool = _pin_adapter((allowed,)).poolmanager.connection_from_url("https://node.test")
        connection = pool.ConnectionCls("node.test")
        if allowed == pin:
            connection.connect()
        else:
            with pytest.raises(SSLError, match="certificate_pin_mismatch"):
                connection.connect()
            assert connection.sock is None


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (lambda: _response({}, status=302, headers={"Location": "https://other.invalid"}), "contract_error"),
        (lambda: _response(_envelope(INFO), content_type="text/html"), "contract_error"),
        (lambda: _response(_envelope(INFO), headers={"Content-Encoding": "gzip"}), "contract_error"),
        (lambda: _response(_envelope(INFO), headers={"Content-Length": "4097"}), "contract_error"),
        (lambda: _response(raw=b" " * 4097), "contract_error"),
        (lambda: _response(raw=b'{"status":"OK","status":"OK"}'), "contract_error"),
        (lambda: _response(_envelope({**INFO, "height": True})), "contract_error"),
        (lambda: _response(_envelope({**INFO, "height": "111"})), "contract_error"),
        (lambda: _response(_envelope({**INFO, "nettype": "mainnet"})), "contract_error"),
        (lambda: _response({}, status=403), "refused"),
        (lambda: _response({"jsonrpc": "2.0", "id": "0", "error": {"message": "raw-data"}}), "refused"),
        (lambda: _response({}, status=503), "unavailable"),
    ],
)
def test_daemon_rejects_invalid_responses(adapter, response, error):
    calls = adapter(response())
    with pytest.raises(RpcError, match=f"^{error}$"):
        DaemonWitness(NODE, rpc=RpcTransport(tor_socks=SOCKS, max_bytes=4096)).chain_info()
    assert len(calls) == 1


def test_digest_secret_stays_out_of_url_and_failures(tmp_path, adapter, caplog):
    (tmp_path / "monero_node_test").write_text("rpc_user:fixture_password\n")
    challenge = {"WWW-Authenticate": 'Digest realm="monero", nonce="nonce", qop="auth"'}
    calls = adapter(_response(status=401, headers=challenge), _response({}, status=403))
    with pytest.raises(RpcError, match="^refused$") as exc:
        DaemonWitness(replace(NODE, secret="monero_node_test"),
                      rpc=RpcTransport(tor_socks=SOCKS, secrets_dir=tmp_path)).chain_info()
    assert len(calls) == 2
    assert "Authorization" not in calls[0][0].headers
    assert calls[1][0].headers["Authorization"].startswith("Digest ")
    assert "fixture_password" not in calls[1][0].headers["Authorization"]
    assert "fixture_password" not in (calls[0][0].url + calls[1][0].url + caplog.text + str(exc.value))


def test_get_block_only_sends_height(adapter):
    header = {"height": 100, "hash": BLOCK_HASH, "depth": 10, "orphan_status": False, "num_txes": 1}
    calls = adapter(_response(_envelope({"status": "OK", "untrusted": False, "block_header": header, "tx_hashes": [HASH]})))
    block = DaemonWitness(NODE, rpc=RpcTransport(tor_socks=SOCKS)).block_at(100)
    assert block.tx_hashes == {HASH}
    assert json.loads(calls[0][0].body)["params"] == {"height": 100}
    assert HASH.encode() not in calls[0][0].body


def test_txhash_lookup_is_opt_in_and_tor_only(adapter):
    transport = RpcTransport(tor_socks=SOCKS)
    tls = replace(NODE, transport="tls", url="https://node.test:443", tls_fingerprints=("sha256:" + BLOCK_HASH,))
    for node, setting in [(NODE, "never"), (tls, "tor_only")]:
        with pytest.raises(RpcError, match="^refused$"):
            DaemonWitness(node, rpc=transport, txhash_lookup=setting).lookup_txs([HASH])
    calls = adapter(_response({"status": "OK", "untrusted": False, "missed_tx": [HASH]}))
    witness = DaemonWitness(NODE, rpc=transport, txhash_lookup="tor_only")
    assert witness.lookup_txs([HASH]) == [TxView(HASH, False, False, None, None, False)]
    assert calls[0][0].url == NODE.url + "/get_transactions"
    assert json.loads(calls[0][0].body) == {"txs_hashes": [HASH], "prune": True, "decode_as_json": False}


def test_lookup_requires_explicit_accounting_for_every_hash(adapter):
    adapter(_response({"status": "OK", "untrusted": False, "txs": [], "missed_tx": []}))
    with pytest.raises(RpcError, match="^contract_error$"):
        DaemonWitness(NODE, rpc=RpcTransport(tor_socks=SOCKS), txhash_lookup="tor_only").lookup_txs([HASH])
