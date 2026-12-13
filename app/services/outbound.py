"""Outbound HTTP for integrations, monitors and notifications. Never logs URLs with secrets."""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import re
import smtplib
import socket
import time
from dataclasses import dataclass
from decimal import Decimal
from email.message import EmailMessage
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests
from flask import current_app
from urllib3.exceptions import HTTPError as UrllibHTTPError

from app.common import crypto
from app.config import valid_http_base_url
from app.models import Integration
from app.services.payments import ProviderContractError, ProviderUnavailable
from app.services.providers import MONEROPAY_ID

TELEGRAM_API = "https://api.telegram.org"
USER_AGENT = "OperationsHub/1.0"
MAX_REDIRECTS = 3
PROVIDER_TIMEOUT_SEC = 10
PROVIDER_MAX_BODY = 256 * 1024
_PROVIDER_SUBADDRESS_PATH = re.compile(r"/receive/[1-9A-HJ-NP-Za-km-z]{95}")
_TELEGRAM_TOKEN = re.compile(r"[0-9]{6,16}:[A-Za-z0-9_-]{30,64}")
_TELEGRAM_METHODS = frozenset({
    "getMe", "getUpdates", "sendMessage", "answerCallbackQuery", "editMessageText", "deleteMessage", "sendPhoto",
})
_TELEGRAM_TIMEOUT = int | float | tuple[float, float]


@dataclass
class CheckResult:
    ok: bool
    status_code: int | None
    latency_ms: int | None
    message: str
    data: Any = None

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "status_code": self.status_code, "latency_ms": self.latency_ms,
                "message": self.message}


def _scrub(text: str, secret: str | None) -> str:
    if secret:
        text = text.replace(secret, "••••")
    return text[:300]


def integration_secret(integration: Integration) -> str | None:
    if integration.secret is None:
        return None
    return crypto.decrypt(integration.secret.ciphertext)


def _session() -> requests.Session:
    s = requests.Session()
    s.max_redirects = 3
    s.headers["User-Agent"] = USER_AGENT
    return s


class _ProviderSession(requests.Session):
    def get_redirect_target(self, resp: requests.Response) -> None:
        # requests otherwise builds Response.next, consuming the redirect body even with
        # allow_redirects=False and stream=True.
        return None


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _invalid_json_number(_value: str) -> None:
    raise ValueError("nonfinite JSON number")


def _provider_body(response: requests.Response, deadline: float) -> dict[str, Any]:
    if response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise ProviderContractError("response_content_type")
    if response.headers.get("Content-Encoding", "identity").strip().lower() != "identity":
        raise ProviderContractError("response_content_encoding")
    length = response.headers.get("Content-Length")
    if length is not None:
        if not re.fullmatch(r"[0-9]{1,20}", length):
            raise ProviderContractError("response_content_length")
        if int(length) > PROVIDER_MAX_BODY:
            raise ProviderContractError("response_too_large")
    body = bytearray()
    while True:
        chunk = response.raw.read1(min(8192, PROVIDER_MAX_BODY + 1 - len(body)), decode_content=False)
        if time.monotonic() > deadline:
            raise ProviderUnavailable("provider_timeout")
        if not chunk:
            break
        body.extend(chunk)
        if len(body) > PROVIDER_MAX_BODY:
            raise ProviderContractError("response_too_large")
    try:
        data = json.loads(body.decode("utf-8"), parse_float=Decimal, parse_constant=_invalid_json_number,
                          object_pairs_hook=_unique_json_object)
    except (ValueError, RecursionError, ArithmeticError):
        raise ProviderContractError("response_json") from None
    if not isinstance(data, dict):
        raise ProviderContractError("response_json_object")
    return data


def provider_request(method: str, path: str, *, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """MoneroPay receive-only transport, with a deployment-owned origin and bounded JSON."""
    if method == "POST" and path == "/receive":
        if payload is None or payload.keys() - {"amount", "description"}:
            raise ProviderContractError("provider_request_body")
    elif method != "GET" or payload is not None or not (path == "/health" or _PROVIDER_SUBADDRESS_PATH.fullmatch(path)):
        raise ProviderContractError("provider_endpoint")

    # This dedicated origin comes from deployment config. Integration records cannot override it.
    # The internal MoneroPay service is intentionally reachable by the payments worker.
    origin = current_app.config.get("MONEROPAY_URL", "")
    if not valid_http_base_url(origin, origin_only=True):
        raise ProviderUnavailable("provider_origin")

    deadline = time.monotonic() + PROVIDER_TIMEOUT_SEC
    try:
        with _ProviderSession() as session:
            session.trust_env = False
            with session.request(method, origin.rstrip("/") + path, json=payload, stream=True,
                                 allow_redirects=False, timeout=PROVIDER_TIMEOUT_SEC,
                                 headers={"Accept": "application/json", "Accept-Encoding": "identity",
                                          "User-Agent": USER_AGENT}) as response:
                status = response.status_code
                if 300 <= status < 400:
                    raise ProviderContractError("provider_redirect")
                if status in (408, 429) or 500 <= status < 600:
                    raise ProviderUnavailable("provider_unhealthy" if status == 503 else "provider_http_error")
                if status != 200:
                    raise ProviderContractError("provider_http_status")
                return _provider_body(response, deadline)
    except (requests.RequestException, UrllibHTTPError, OSError):
        raise ProviderUnavailable("provider_transport") from None


class BlockedDestination(requests.RequestException):
    """Target resolves to a link-local, multicast or unspecified address (e.g. cloud metadata)."""


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urlsplit(url)
    return parts.scheme, (parts.hostname or "").lower(), parts.port


def _check_destination(url: str) -> None:
    """Private LAN targets are allowed on purpose (the hub monitors your own services);
    link-local/metadata, multicast and unspecified addresses never are."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise BlockedDestination("unsupported_url")
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80),
                                   proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise requests.ConnectionError("dns_failure") from exc
    for info in infos:
        ip = ipaddress.ip_address(str(info[4][0]).split("%")[0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
            raise BlockedDestination("blocked_destination")


def _get(url: str, *, headers: dict[str, str], auth: Any, timeout: int) -> requests.Response:
    """GET with manual redirects: every hop is checked, and credentials go only to the original origin."""
    session = _session()
    origin = _origin(url)
    for _ in range(MAX_REDIRECTS + 1):
        _check_destination(url)
        same_origin = _origin(url) == origin
        resp = session.get(url, headers=headers if same_origin else {}, auth=auth if same_origin else None,
                           timeout=timeout, stream=True, allow_redirects=False)
        location = resp.headers.get("Location")
        if not resp.is_redirect or not location:
            return resp
        resp.close()
        url = urljoin(url, location)
    raise requests.TooManyRedirects("too_many_redirects")


def http_check(url: str, *, expected_status: int = 200, timeout: int | None = None,
               headers: dict[str, str] | None = None, auth: Any = None, secret: str | None = None) -> CheckResult:
    timeout = timeout or current_app.config["OUTBOUND_TIMEOUT_SEC"]
    started = time.monotonic()
    try:
        resp = _get(url, headers=headers or {}, auth=auth, timeout=timeout)
        resp.close()
    except BlockedDestination as exc:
        return CheckResult(False, None, None, str(exc))
    except requests.RequestException as exc:
        return CheckResult(False, None, None, _scrub(type(exc).__name__, secret))
    latency = int((time.monotonic() - started) * 1000)
    ok = resp.status_code == expected_status
    return CheckResult(ok, resp.status_code, latency, f"HTTP {resp.status_code}")


def valid_telegram_token(token: Any) -> bool:
    return isinstance(token, str) and _TELEGRAM_TOKEN.fullmatch(token) is not None


class _RedactOutboundPath(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        original = message
        if "/bot" in message:
            message = _TELEGRAM_TOKEN.sub("<redacted>", message)
        if "/receive/" in message:
            message = _PROVIDER_SUBADDRESS_PATH.sub("/receive/<redacted>", message)
        if message != original:
            record.msg = message
            record.args = ()
        return True


# urllib3 emits the HTTP path at DEBUG even on successful requests.
logging.getLogger("urllib3.connectionpool").addFilter(_RedactOutboundPath())


def _telegram_error(body: dict[str, Any], status: int) -> CheckResult:
    error_code = body.get("error_code")
    code = error_code if type(error_code) is int and 400 <= error_code <= 599 else status
    description = body.get("description")
    detail = description.lower() if isinstance(description, str) else ""
    message = "telegram_api_error"
    if code == 409 and "webhook is active" in detail:
        message = "webhook_active"
    if code == 400:
        if "message is not modified" in detail:
            message = "not_modified"
        elif any(fragment in detail for fragment in ("message to edit not found", "message can't be edited",
                                                      "message to delete not found")):
            message = "not_found"
    params = body.get("parameters")
    retry = params.get("retry_after") if isinstance(params, dict) else None
    return CheckResult(False, status, None, message,
                       {"error_code": code, "retry_after": retry if type(retry) is int and retry > 0 else None})


def telegram_call(token: str, method: str, payload: dict[str, Any] | None = None,
                  timeout: _TELEGRAM_TIMEOUT | None = None, *,
                  files: dict[str, tuple[str, bytes, str]] | None = None) -> CheckResult:
    if not valid_telegram_token(token) or method not in _TELEGRAM_METHODS or (files and method != "sendPhoto"):
        return CheckResult(False, None, None, "invalid_token_or_method")
    timeout = timeout or current_app.config["OUTBOUND_TIMEOUT_SEC"]
    started = time.monotonic()
    url = f"{TELEGRAM_API}/bot{token}/{method}"
    status: int | None = None
    try:
        with _ProviderSession() as session:
            session.trust_env = False
            options: dict[str, Any] = {"timeout": timeout, "allow_redirects": False, "stream": True}
            if files:
                options["data"] = {key: value if isinstance(value, str) else json.dumps(value)
                                   for key, value in (payload or {}).items()}
                options["files"] = files
            else:
                options["json"] = payload or {}
            response = session.post(url, **options)
            try:
                status = response.status_code
                if 300 <= status < 400:
                    return CheckResult(False, status, None, "telegram_redirect")
                body = response.json()
            finally:
                response.close()
    except (ValueError, RecursionError):
        return CheckResult(False, status, None, "telegram_response")
    except requests.RequestException:
        return CheckResult(False, status, None, "telegram_transport")
    latency = int((time.monotonic() - started) * 1000)
    if not isinstance(body, dict) or type(body.get("ok")) is not bool:
        return CheckResult(False, status, latency, "telegram_response")
    if body["ok"] and 200 <= status < 300 and "result" in body:
        return CheckResult(True, status, latency, "ok", data=body["result"])
    result = _telegram_error(body, status)
    result.latency_ms = latency
    return result


def json_check(url: str, *, headers: dict[str, str] | None = None, secret: str | None = None,
               timeout: int | None = None) -> CheckResult:
    """GET a small JSON document. `data` carries the parsed body so a caller can summarise it;
    the body never reaches the job result unredacted — callers pick the fields they show."""
    timeout = timeout or current_app.config["OUTBOUND_TIMEOUT_SEC"]
    started = time.monotonic()
    try:
        resp = _get(url, headers=headers or {}, auth=None, timeout=timeout)
        body = resp.json()
    except BlockedDestination as exc:
        return CheckResult(False, None, None, str(exc))
    except (requests.RequestException, ValueError) as exc:
        return CheckResult(False, None, None, _scrub(type(exc).__name__, secret))
    latency = int((time.monotonic() - started) * 1000)
    ok = 200 <= resp.status_code < 300
    return CheckResult(ok, resp.status_code, latency, f"HTTP {resp.status_code}",
                       data=body if isinstance(body, dict) else None)


#: Public XMR/USD quote. Keyless on the free CoinGecko API; see `price.refresh`.
COINGECKO_RATE_PATH = "/simple/price?ids=monero&vs_currencies=usd"


def test_integration(integration: Integration) -> CheckResult:
    if integration.provider == MONEROPAY_ID:
        # Generic integration diagnostics use the default worker, which is outside the payments network.
        return CheckResult(False, None, None, "payments_worker_required")
    secret = integration_secret(integration)
    if integration.provider == "telegram_bot":
        if not secret:
            return CheckResult(False, None, None, "missing_secret")
        return telegram_call(secret, "getMe")
    if integration.provider == "fivesim":
        # The 5SIM profile endpoint is the cheapest authenticated read; it returns the balance.
        if not secret:
            return CheckResult(False, None, None, "missing_secret")
        base = (integration.base_url or "https://5sim.net/v1").rstrip("/")
        result = json_check(f"{base}/user/profile", headers={"Authorization": f"Bearer {secret}",
                                                             "Accept": "application/json"}, secret=secret)
        if result.ok and result.data:
            return CheckResult(True, result.status_code, result.latency_ms,
                               f"balance {result.data.get('balance')}",
                               data={"balance": result.data.get("balance")})
        return result
    if integration.provider == "coingecko":
        base = (integration.base_url or "https://api.coingecko.com/api/v3").rstrip("/")
        result = json_check(base + COINGECKO_RATE_PATH)
        rate = (result.data or {}).get("monero", {}).get("usd") if result.data else None
        if result.ok and rate:
            return CheckResult(True, result.status_code, result.latency_ms, f"XMR/USD {rate}",
                               data={"usd": rate})
        return CheckResult(False, result.status_code, result.latency_ms,
                           result.message if not result.ok else "no_rate_in_response")
    if not integration.base_url:
        return CheckResult(False, None, None, "missing_base_url")
    url = integration.base_url.rstrip("/") + (integration.health_path or "")
    headers: dict[str, str] = {}
    auth = None
    if integration.auth_type != "none" and not secret:
        return CheckResult(False, None, None, "missing_secret")
    if integration.auth_type == "bearer":
        headers["Authorization"] = f"Bearer {secret}"
    elif integration.auth_type == "header":
        headers[integration.auth_header or "X-API-Key"] = secret or ""
    elif integration.auth_type == "basic" and secret:
        user, _, pwd = secret.partition(":")
        auth = (user, pwd)
    return http_check(url, headers=headers, auth=auth, secret=secret)


@dataclass
class WebhookResponse:
    status_code: int
    body: str


def post_webhook(url: str, body: bytes, secret: str, *, delivery_id: str, timeout: int | None = None) -> WebhookResponse:
    """POST a signed JSON event. Signature: HMAC-SHA256 over "<timestamp>.<body>" with the integration
    secret, sent as `X-Hub-Signature: sha256=<hex>` with `X-Hub-Timestamp`. Redirects are not followed."""
    timeout = timeout or current_app.config["OUTBOUND_TIMEOUT_SEC"]
    _check_destination(url)
    timestamp = str(int(time.time()))
    signature = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    headers = {"Content-Type": "application/json", "X-Hub-Timestamp": timestamp,
               "X-Hub-Signature": f"sha256={signature}", "X-Hub-Delivery": delivery_id}
    resp = _session().post(url, data=body, headers=headers, timeout=timeout, allow_redirects=False, stream=True)
    try:
        text = resp.raw.read(8192, decode_content=True).decode("utf-8", "replace") if resp.raw else ""
    finally:
        resp.close()
    return WebhookResponse(resp.status_code, text)


def send_email(to: str, subject: str, body: str) -> None:
    cfg = current_app.config
    if not cfg["SMTP_HOST"] or not cfg["SMTP_FROM"]:
        raise RuntimeError("smtp_not_configured")
    msg = EmailMessage()
    msg["From"] = cfg["SMTP_FROM"]
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    with smtplib.SMTP(cfg["SMTP_HOST"], cfg["SMTP_PORT"], timeout=cfg["OUTBOUND_TIMEOUT_SEC"]) as smtp:
        if cfg["SMTP_STARTTLS"]:
            smtp.starttls()
        if cfg["SMTP_USER"]:
            smtp.login(cfg["SMTP_USER"], cfg["SMTP_PASSWORD"])
        smtp.send_message(msg)
