from __future__ import annotations

import logging

import pytest
from flask import Flask

from app.config import TestConfig
from app.services import outbound
from app.services.payments import ProviderContractError, ProviderUnavailable
from app.services.providers import MONEROPAY_ID, get
from tests.payments_fakes import FakeMoneroPayTransport


@pytest.fixture
def transport(monkeypatch):
    fake = FakeMoneroPayTransport()
    session = outbound._ProviderSession()
    session.mount("http://", fake)
    session.mount("https://", fake)
    monkeypatch.setattr(outbound, "_ProviderSession", lambda: session)
    app = Flask(__name__)
    app.config["MONEROPAY_URL"] = "http://moneropay:5000/"
    with app.app_context():
        yield fake


def test_provider_url_only_from_env_and_no_proxy(transport, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://untrusted.invalid:8080")
    monkeypatch.setenv("ALL_PROXY", "http://untrusted.invalid:8080")
    assert outbound.provider_request("GET", "/health") == {"ok": True}
    [(request, options)] = transport.calls
    assert request.url == "http://moneropay:5000/health"
    assert not options["proxies"]
    assert options["timeout"] == 10 and options["stream"] is True
    assert request.headers["Accept-Encoding"] == "identity"
    assert "Authorization" not in request.headers


def test_provider_client_refuses_redirect_without_reading_body(transport):
    transport.status = 302
    transport.headers["Location"] = "https://redirect.invalid/receive"
    transport.body = b"x" * (outbound.PROVIDER_MAX_BODY + 1)
    with pytest.raises(ProviderContractError, match="provider_redirect"):
        outbound.provider_request("GET", "/health")
    assert len(transport.calls) == 1
    assert transport.raw.tell() == 0
    assert transport.raw.closed


@pytest.mark.parametrize("with_length", [True, False])
def test_provider_client_caps_body_256k(transport, with_length):
    transport.body = b" " * (outbound.PROVIDER_MAX_BODY + 10_000)
    if with_length:
        transport.headers["Content-Length"] = str(len(transport.body))
    with pytest.raises(ProviderContractError, match="response_too_large"):
        outbound.provider_request("GET", "/health")
    assert transport.raw.tell() == (0 if with_length else outbound.PROVIDER_MAX_BODY + 1)
    assert transport.raw.closed


def test_provider_client_accepts_exact_limit(transport):
    transport.body = transport.body.ljust(outbound.PROVIDER_MAX_BODY)
    assert outbound.provider_request("GET", "/health") == {"ok": True}


def test_provider_debug_log_redacts_receive_address(caplog):
    address = "8" * 95
    with caplog.at_level(logging.DEBUG, logger="urllib3.connectionpool"):
        logging.getLogger("urllib3.connectionpool").debug("GET /receive/%s", address)
    assert address not in caplog.text and "/receive/<redacted>" in caplog.text


@pytest.mark.parametrize(("header", "value", "code"), [
    ("Content-Type", "text/html", "response_content_type"),
    ("Content-Encoding", "gzip", "response_content_encoding"),
    ("Content-Length", "-1", "response_content_length"),
])
def test_provider_refuses_unsafe_headers_without_reading_body(transport, header, value, code):
    transport.headers[header] = value
    with pytest.raises(ProviderContractError, match=code):
        outbound.provider_request("GET", "/health")
    assert transport.raw.tell() == 0


@pytest.mark.parametrize("body", [b'{"locked": false, "locked": true}', b'{"amount": NaN}', b"[]", b"\xff", b""])
def test_provider_rejects_malformed_or_ambiguous_json(transport, body):
    transport.body = body
    with pytest.raises(ProviderContractError, match="response_json"):
        outbound.provider_request("GET", "/health")


@pytest.mark.parametrize(("method", "path", "payload"), [
    ("POST", "/transfer", {"amount": 1}),
    ("DELETE", "/receive/" + "8" * 95, None),
    ("POST", "/receive", {"amount": 1, "callback_url": "https://callback.invalid"}),
    ("GET", "//another-host.invalid/health", None),
    ("GET", "/health?foo=bar", None),
])
def test_provider_transport_exposes_only_intake_routes(transport, method, path, payload):
    with pytest.raises(ProviderContractError):
        outbound.provider_request(method, path, payload=payload)
    assert not transport.calls


@pytest.mark.parametrize(("status", "code"), [(408, "provider_http_error"), (429, "provider_http_error"), (503, "provider_unhealthy")])
def test_provider_http_failures_are_redacted(transport, status, code):
    transport.status = status
    transport.body = b'{"error": "raw private provider data"}'
    with pytest.raises(ProviderUnavailable, match=code):
        outbound.provider_request("GET", "/health")
    assert transport.raw.tell() == 0


@pytest.mark.parametrize("origin", [
    "", "file:///tmp/localhost", "http://person:secret@moneropay", "http://moneropay/bad",
    "http://moneropay#fragment", "http://moneropay?query", "http://moneropay:65536",
    "http://moneropay\\@other.invalid", "http://[::1]other.invalid",
])
def test_provider_rejects_incorrect_origin_before_http(transport, origin):
    from flask import current_app

    current_app.config["MONEROPAY_URL"] = origin
    with pytest.raises(ProviderUnavailable, match="provider_origin"):
        outbound.provider_request("GET", "/health")
    assert not transport.calls


@pytest.mark.parametrize(("public_url", "env"), [("", "testing"), ("http://shop.invalid", "production"),
                                                ("https://user@shop.invalid", "testing")])
def test_payments_enabled_requires_public_base_url(public_url, env):
    config = TestConfig()
    config.PAYMENTS_ENABLED = True
    config.PUBLIC_BASE_URL = public_url
    config.APP_ENV = env
    with pytest.raises(RuntimeError, match="PUBLIC_BASE_URL"):
        config.validate()


def test_payments_worker_origin_can_be_internal_http():
    config = TestConfig()
    config.PAYMENTS_ENABLED = True
    config.APP_ENV = "production"
    config.PUBLIC_BASE_URL = "https://shop.invalid"
    config.MONEROPAY_URL = "http://moneropay:5000"
    config.validate()


def test_moneropay_catalogue_locks_base_url_and_credentials():
    provider = get(MONEROPAY_ID)
    assert provider is not None
    assert provider.defaults["base_url"] == provider.defaults["health_path"] == ""
    assert provider.defaults["auth_type"] == "none"
    assert "base_url" not in provider.fields and not provider.can_send_test
