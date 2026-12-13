"""Bounded read-only daemon RPC. Build one transport per payments job."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from collections.abc import Callable, Mapping
from decimal import Decimal, DecimalException
from pathlib import Path
from ssl import SSLSocket
from time import monotonic
from typing import Any, Literal

import requests
from requests.auth import HTTPDigestAuth
from requests.utils import parse_dict_header
from urllib3.connection import HTTPSConnection
from urllib3.connectionpool import HTTPSConnectionPool
from urllib3.exceptions import SSLError

from app.services.payments.chain import nodes
from app.services.payments.chain.nodes import NodeConfigError
from app.services.payments.chain.types import NodeConfig

RpcFailure = Literal["unavailable", "refused", "contract_error", "budget_exhausted"]
RpcMethod = Literal["get_info", "get_block", "get_block_header_by_height", "get_transactions"]
MAX_BYTES = 4 * 1024 * 1024
TX_HASH = re.compile(r"[0-9a-f]{64}")
MAX_HEIGHT = (1 << 62) - 1
MAX_LOOKUP = 100


class RpcError(RuntimeError):
    """Only a static code crosses the transport boundary."""

    def __init__(self, code: RpcFailure) -> None:
        super().__init__(code)
        self.code = code


def _pin_adapter(pins: tuple[str, ...]) -> requests.adapters.HTTPAdapter:
    allowed = frozenset(pin.removeprefix("sha256:").lower() for pin in pins)

    class PinnedConnection(HTTPSConnection):
        def connect(self) -> None:
            super().connect()  # CA and hostname verification precede the pin check.
            certificate = self.sock.getpeercert(binary_form=True) if isinstance(self.sock, SSLSocket) else None
            if not certificate or hashlib.sha256(certificate).hexdigest() not in allowed:
                self.close()
                raise SSLError("certificate_pin_mismatch")

    class PinnedPool(HTTPSConnectionPool):
        ConnectionCls = PinnedConnection

    class PinnedAdapter(requests.adapters.HTTPAdapter):
        def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
            super().init_poolmanager(*args, **kwargs)
            self.poolmanager.pool_classes_by_scheme = {**self.poolmanager.pool_classes_by_scheme, "https": PinnedPool}

    return PinnedAdapter(max_retries=0)


def _login(directory: str | Path, name: str) -> tuple[str, str]:
    try:
        with nodes.secret_path(directory, name).open("rb") as stream:
            value = stream.read(1024)
        login = value.decode("ascii").rstrip("\r\n")
    except (OSError, NodeConfigError, UnicodeError):
        raise RpcError("refused") from None
    if len(value) >= 1024 or not re.fullmatch(r"[!-~]{1,385}", login) or "#" in login:
        raise RpcError("refused")
    username, _, password = login.partition(":")
    if not username or len(username) > 128 or len(password) > 256 or any(char in username for char in ('"', "\\")):
        raise RpcError("refused")
    return username, password


def _digest_header(challenge: str, login: tuple[str, str], url: str) -> str:
    # Requests' automatic 401 hook buffers the entire challenge response. Parse just the header.
    if len(challenge) > 2048 or not challenge.lower().startswith("digest ") or not challenge.isascii():
        raise RpcError("refused")
    fields = parse_dict_header(challenge[7:])
    if not fields.get("realm") or not fields.get("nonce"):
        raise RpcError("refused")
    if any(not isinstance(value, str) or not re.fullmatch(r"[ -!#-\[\]-~]*", value) for value in fields.values()):
        raise RpcError("refused")
    auth = HTTPDigestAuth(*login)
    auth.init_per_thread_state()
    auth._thread_local.chal = fields  # type: ignore[attr-defined]
    header = auth.build_digest_header("POST", url)
    if header is None:
        raise RpcError("refused")
    return header


def _json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _invalid_constant(_: str) -> Any:
    raise ValueError("nonfinite number")


def _payload(method: RpcMethod, params: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    if method == "get_transactions":
        hashes = params.get("txs_hashes")
        if (params.keys() != {"txs_hashes"} or not isinstance(hashes, list) or not 1 <= len(hashes) <= MAX_LOOKUP
                or any(not isinstance(value, str) or not TX_HASH.fullmatch(value) for value in hashes)):
            raise RpcError("contract_error")
        return "/get_transactions", {"txs_hashes": hashes, "prune": True, "decode_as_json": False}
    if method == "get_info":
        if params:
            raise RpcError("contract_error")
    elif method in ("get_block", "get_block_header_by_height"):
        height = params.get("height")
        if params.keys() != {"height"} or type(height) is not int or not 0 <= height <= MAX_HEIGHT:
            raise RpcError("contract_error")
    else:
        raise RpcError("refused")
    return "/json_rpc", {"jsonrpc": "2.0", "id": "0", "method": method, "params": dict(params)}


class RpcTransport:
    def __init__(
        self, *, network: str = "stagenet", tor_socks: str = "", secrets_dir: str | Path = "/run/secrets",
        timeout_s: int = 30, direct_timeout_s: int = 10, max_bytes: int = MAX_BYTES, budget_s: int = 120,
        reserve_request: Callable[[NodeConfig], bool] | None = None,
    ) -> None:
        if (network not in ("stagenet", "testnet", "mainnet")
                or type(max_bytes) is not int or not 1 <= max_bytes <= MAX_BYTES
                or any(type(value) is not int or not 1 <= value <= 180 for value in (timeout_s, direct_timeout_s, budget_s))):
            raise NodeConfigError("invalid_rpc_limits")
        self.network = network
        self._proxy = nodes.proxy_address(tor_socks) if tor_socks else None
        self._secrets_dir = secrets_dir
        self._timeout_s = timeout_s
        self._direct_timeout_s = direct_timeout_s
        self._max_bytes = max_bytes
        self._deadline = monotonic() + budget_s
        self._nonce = secrets.token_hex(16)
        self._reserve_request = reserve_request

    @classmethod
    def from_config(
        cls, config: Mapping[str, Any], *, budget_s: int = 120,
        reserve_request: Callable[[NodeConfig], bool] | None = None,
    ) -> RpcTransport:
        """The quota callback must reserve one request atomically. Budgeted nodes otherwise fail closed."""
        return cls(network=config.get("MONERO_NETWORK", "stagenet"),
                   tor_socks=config.get("MONERO_TOR_SOCKS", ""),
                   secrets_dir=config.get("MONERO_SECRETS_DIR", "/run/secrets"),
                   timeout_s=config.get("MONERO_NODE_TIMEOUT_SEC", 30),
                   direct_timeout_s=config.get("OUTBOUND_TIMEOUT_SEC", 10),
                   max_bytes=config.get("MONERO_NODE_MAX_BYTES", MAX_BYTES),
                   budget_s=budget_s, reserve_request=reserve_request)

    def _time_left(self) -> float:
        remaining = self._deadline - monotonic()
        if remaining <= 0:
            raise RpcError("unavailable")
        return remaining

    def _response_json(self, response: requests.Response) -> dict[str, Any]:
        if response.status_code in (401, 403, 404, 405):
            raise RpcError("refused")
        if response.status_code in (408, 429) or 500 <= response.status_code <= 599:
            raise RpcError("unavailable")
        if response.status_code != 200 or response.headers.get("Content-Encoding", "identity").lower() != "identity":
            raise RpcError("contract_error")
        if response.headers.get("Content-Type", "").partition(";")[0].strip().lower() != "application/json":
            raise RpcError("contract_error")
        size = response.headers.get("Content-Length")
        if size is not None and (not re.fullmatch(r"[0-9]{1,10}", size) or int(size) > self._max_bytes):
            raise RpcError("contract_error")
        body = bytearray()
        for chunk in response.iter_content(chunk_size=8192):
            self._time_left()
            if len(body) + len(chunk) > self._max_bytes:
                raise RpcError("contract_error")
            body.extend(chunk)
        try:
            result = json.loads(body, parse_float=Decimal, parse_constant=_invalid_constant, object_pairs_hook=_json_object)
        except (ValueError, RecursionError, DecimalException):
            raise RpcError("contract_error") from None
        if not isinstance(result, dict):
            raise RpcError("contract_error")
        return result

    def call(self, node: NodeConfig, method: RpcMethod, params: Mapping[str, Any]) -> dict[str, Any]:
        try:
            nodes.validate_transport(node)
        except NodeConfigError:
            raise RpcError("refused") from None
        if method == "get_transactions" and node.transport != "tor":
            raise RpcError("refused")
        path, payload = _payload(method, params)
        proxies: dict[str, str] = {}
        if node.transport == "tor":
            if self._proxy is None:
                raise RpcError("refused")
            host, port = self._proxy
            user = hashlib.sha256(f"{self._nonce}:{node.id}".encode()).hexdigest()[:32]
            proxy = f"socks5h://{user}:isolate@{host}:{port}"
            proxies = {"http": proxy, "https": proxy}
        login = _login(self._secrets_dir, node.secret) if node.secret else None
        url = node.url + path
        try:
            with requests.Session() as session:
                session.trust_env = False
                if node.transport == "tls":
                    session.mount("https://", _pin_adapter(node.tls_fingerprints))
                request = session.prepare_request(requests.Request(
                    "POST", url, json=payload, headers={"Accept": "application/json", "Accept-Encoding": "identity"},
                ))
                with self._send(session, request, node, proxies) as response:
                    if response.status_code != 401 or login is None:
                        return self._response_json(response)
                    request.headers["Authorization"] = _digest_header(response.headers.get("WWW-Authenticate", ""), login, url)
                with self._send(session, request, node, proxies) as response:
                    return self._response_json(response)
        except (requests.RequestException, OSError):
            raise RpcError("unavailable") from None

    def _send(
        self, session: requests.Session, request: requests.PreparedRequest, node: NodeConfig, proxies: dict[str, str],
    ) -> requests.Response:
        if node.monthly_request_budget is not None and (
            self._reserve_request is None or self._reserve_request(node) is not True
        ):
            raise RpcError("budget_exhausted")
        remaining = self._time_left()
        connect = 15 if node.transport == "tor" else self._direct_timeout_s
        read = self._timeout_s if node.transport == "tor" else self._direct_timeout_s
        # Use the adapter directly: Session.send may read a redirect body to prepare Response.next.
        return session.get_adapter(node.url).send(request, stream=True, proxies=proxies,
                                                  timeout=(min(connect, remaining), min(read, remaining)), verify=True)
