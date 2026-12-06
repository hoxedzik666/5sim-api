"""Outbound HTTP for integrations, monitors and notifications. Never logs URLs with secrets."""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import smtplib
import socket
import time
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests
from flask import current_app

from app.common import crypto
from app.models import Integration

TELEGRAM_API = "https://api.telegram.org"
USER_AGENT = "OperationsHub/1.0"
MAX_REDIRECTS = 3


@dataclass
class CheckResult:
    ok: bool
    status_code: int | None
    latency_ms: int | None
    message: str
    data: dict[str, Any] | None = None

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


def telegram_call(token: str, method: str, payload: dict[str, Any] | None = None, timeout: int | None = None) -> CheckResult:
    timeout = timeout or current_app.config["OUTBOUND_TIMEOUT_SEC"]
    started = time.monotonic()
    try:
        resp = _session().post(f"{TELEGRAM_API}/bot{token}/{method}", json=payload or {}, timeout=timeout)
        body = resp.json()
    except (requests.RequestException, ValueError) as exc:
        return CheckResult(False, None, None, _scrub(type(exc).__name__, token))
    latency = int((time.monotonic() - started) * 1000)
    if body.get("ok"):
        return CheckResult(True, resp.status_code, latency, "ok", data=body.get("result"))
    return CheckResult(False, resp.status_code, latency, _scrub(str(body.get("description", "error")), token))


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
