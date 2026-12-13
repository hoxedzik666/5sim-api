from __future__ import annotations

import logging

import pytest
from flask import Flask

from app.bot.telegram import BotApi
from app.services import outbound
from tests.payments_fakes import FakeMoneroPayTransport

TOKEN = "123456789:" + "x" * 36


@pytest.fixture
def api():
    app = Flask(__name__)
    app.config.update(BOT_TELEGRAM_TOKEN=TOKEN, OUTBOUND_TIMEOUT_SEC=10)
    with app.app_context():
        yield BotApi.from_config()


def test_bot_api_uses_literal_protected_messages_and_private_poll_fields(api, monkeypatch):
    calls = []

    def fake(token, method, payload, **kwargs):
        assert token == TOKEN
        calls.append((method, payload, kwargs))
        return outbound.CheckResult(True, 200, 1, "ok", [] if method == "getUpdates" else True)

    monkeypatch.setattr(outbound, "telegram_call", fake)
    api.send_message(123, "<b>literal</b>", {"inline_keyboard": []})
    api.answer_callback_query("callback")
    api.get_updates(17, 25)
    assert calls == [
        ("sendMessage", {"chat_id": 123, "text": "<b>literal</b>", "protect_content": True,
                         "link_preview_options": {"is_disabled": True}, "reply_markup": {"inline_keyboard": []}}, {}),
        ("answerCallbackQuery", {"callback_query_id": "callback"}, {}),
        ("getUpdates", {"offset": 17, "timeout": 25, "limit": 50,
                        "allowed_updates": ["message", "callback_query"]}, {"timeout": (5, 35)}),
    ]


@pytest.fixture
def bot_http(api, monkeypatch):
    transport = FakeMoneroPayTransport()
    session = outbound._ProviderSession()
    session.mount("https://", transport)
    monkeypatch.setattr(outbound, "_ProviderSession", lambda: session)
    return transport


def test_bot_rejects_redirect_without_accessing_body(api, bot_http, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://untrusted.invalid:8080")
    bot_http.status = 302
    bot_http.headers["Location"] = "https://untrusted.invalid/"
    assert api.get_updates(None, 25).kind == "server"
    [(request, options)] = bot_http.calls
    assert request.url.endswith("/getUpdates") and not options["proxies"]
    assert bot_http.raw.tell() == 0


def test_bot_uses_only_allowed_methods(api, bot_http):
    for token, method in ((TOKEN, "deleteWebhook"), ("invalid/token", "sendMessage")):
        result = outbound.telegram_call(token, method)
        assert not result.ok and result.message == "invalid_token_or_method"
    assert not bot_http.calls


def test_bot_retry_data_is_allowlisted(api, bot_http):
    bot_http.status = 429
    bot_http.body = b'{"ok":false,"error_code":429,"parameters":{"retry_after":17},"description":"private text"}'
    result = api.get_updates(None, 25)
    assert result.kind == "retry_after" and result.retry_after == 17 and result.data is None


def test_transport_logger_redacts_token(caplog):
    with caplog.at_level(logging.DEBUG, logger="urllib3.connectionpool"):
        logging.getLogger("urllib3.connectionpool").debug("POST /bot%s/getUpdates", TOKEN)
    assert TOKEN not in caplog.text
    assert "/bot<redacted>/getUpdates" in caplog.text


def _png_header(width, height):
    return (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + width.to_bytes(4, "big") + height.to_bytes(4, "big")
            + b"\x08\x00\x00\x00\x00" + bytes(4))


def test_photo_multipart_adds_protection(api, bot_http):
    png = _png_header(128, 128)
    bot_http.body = b'{"ok":true,"result":{"message_id":1}}'
    assert api.send_photo(123, png).kind == "ok"
    [(request, _)] = bot_http.calls
    assert request.url.endswith("/sendPhoto")
    assert request.headers["Content-Type"].startswith("multipart/form-data;")
    assert b'name="photo"; filename="invoice.png"' in request.body and png in request.body
    assert b'name="protect_content"\r\n\r\ntrue' in request.body


@pytest.mark.parametrize(("chat", "png"), [
    (-123, _png_header(64, 64)), (123, _png_header(2049, 64)), (123, _png_header(0, 64)),
    (123, b"not png"), (123, _png_header(64, 64) + bytes(512 * 1024)),
])
def test_photo_rejects_invalid_input_locally(api, bot_http, chat, png):
    with pytest.raises(ValueError):
        api.send_photo(chat, png)
    assert not bot_http.calls
