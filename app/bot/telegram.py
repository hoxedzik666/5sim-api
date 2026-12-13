"""Telegram Bot API for the merchant bot. Customer messages are literal text."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from flask import current_app

from app.common import crypto
from app.extensions import db
from app.models import AppSetting, Integration
from app.services import outbound

ALLOWED_UPDATES = ("message", "callback_query")
POLL_LIMIT = 50
MAX_PHOTO_BYTES = 512 * 1024
MAX_PHOTO_DIMENSION = 2048
ResultKind = Literal["ok", "not_modified", "retry_after", "blocked", "not_found", "bad_request",
                     "unauthorized", "conflict", "webhook_active", "network", "server"]


@dataclass(frozen=True)
class TgResult:
    kind: ResultKind
    data: Any = None
    retry_after: int | None = None


class BotConfigurationError(RuntimeError):
    """The configured merchant bot credential is missing or invalid."""


def classify(result: outbound.CheckResult) -> TgResult:
    if result.ok:
        return TgResult("ok", result.data)
    if result.status_code is None:
        return TgResult("network")
    data = result.data if isinstance(result.data, dict) else {}
    code = data.get("error_code", result.status_code)
    if code == 400:
        if result.message == "not_modified":
            return TgResult("not_modified")
        if result.message == "not_found":
            return TgResult("not_found")
        return TgResult("bad_request")
    if code == 401:
        return TgResult("unauthorized")
    if code == 403:
        return TgResult("blocked")
    if code == 409:
        return TgResult("webhook_active" if result.message == "webhook_active" else "conflict")
    if code == 429:
        delay = data.get("retry_after")
        return TgResult("retry_after", retry_after=delay if type(delay) is int and delay > 0 else 5)
    return TgResult("server")


class BotApi:
    def __init__(self, token: str) -> None:
        if not outbound.valid_telegram_token(token):
            raise BotConfigurationError("invalid_bot_token")
        self._token = token

    @classmethod
    def from_config(cls) -> BotApi:
        token = current_app.config.get("BOT_TELEGRAM_TOKEN")
        if token:
            return cls(token)
        setting = db.session.get(AppSetting, "bot.integration_id")
        integration_id = setting.value if setting is not None else None
        if type(integration_id) is not int or integration_id <= 0:
            raise BotConfigurationError("bot_not_configured")
        integration = db.session.get(Integration, integration_id)
        if integration is None or integration.provider != "telegram_bot" or integration.status != "active":
            raise BotConfigurationError("bot_not_configured")
        try:
            token = outbound.integration_secret(integration)
        except (crypto.InvalidToken, ValueError):
            raise BotConfigurationError("invalid_bot_token") from None
        if not token:
            raise BotConfigurationError("bot_not_configured")
        return cls(token)

    def get_updates(self, offset: int | None, timeout: int) -> TgResult:
        if type(timeout) is not int or not 0 <= timeout <= 25:
            raise ValueError("Invalid poll timeout")
        if offset is not None and (type(offset) is not int or not 0 <= offset < 2**63):
            raise ValueError("Invalid poll offset")
        payload: dict[str, Any] = {"timeout": timeout, "limit": POLL_LIMIT, "allowed_updates": list(ALLOWED_UPDATES)}
        if offset is not None:
            payload["offset"] = offset
        result = classify(outbound.telegram_call(self._token, "getUpdates", payload, timeout=(5, timeout + 10)))
        if result.kind == "ok" and (not isinstance(result.data, list) or len(result.data) > POLL_LIMIT):
            return TgResult("server")
        return result

    def send_message(self, chat_id: int, text: str, reply_markup: dict[str, Any] | None = None) -> TgResult:
        payload = self._message_payload(chat_id, text, reply_markup)
        payload["protect_content"] = True
        return classify(outbound.telegram_call(self._token, "sendMessage", payload))

    def edit_message_text(self, chat_id: int, message_id: int, text: str,
                          reply_markup: dict[str, Any] | None = None) -> TgResult:
        payload = self._message_payload(chat_id, text, reply_markup)
        payload["message_id"] = message_id
        return classify(outbound.telegram_call(self._token, "editMessageText", payload))

    @staticmethod
    def _message_payload(chat_id: int, text: str, reply_markup: dict[str, Any] | None) -> dict[str, Any]:
        if type(chat_id) is not int or chat_id == 0:
            raise ValueError("Invalid chat ID")
        if not isinstance(text, str) or not 1 <= len(text) <= 4096:
            raise ValueError("Invalid message length")
        payload: dict[str, Any] = {"chat_id": chat_id, "text": str(text), "link_preview_options": {"is_disabled": True}}
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        return payload

    def delete_message(self, chat_id: int, message_id: int) -> TgResult:
        return classify(outbound.telegram_call(self._token, "deleteMessage", {"chat_id": chat_id, "message_id": message_id}))

    def send_photo(self, chat_id: int, png: bytes) -> TgResult:
        if type(chat_id) is not int or chat_id <= 0:
            raise ValueError("A private chat ID is required")
        if (not isinstance(png, bytes) or not 33 <= len(png) <= MAX_PHOTO_BYTES
                or not png.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")):
            raise ValueError("Invalid PNG photo")
        width = int.from_bytes(png[16:20], "big")
        height = int.from_bytes(png[20:24], "big")
        if not (1 <= width <= MAX_PHOTO_DIMENSION and 1 <= height <= MAX_PHOTO_DIMENSION):
            raise ValueError("PNG dimensions outside supported range")
        return classify(outbound.telegram_call(
            self._token, "sendPhoto", {"chat_id": chat_id, "protect_content": True},
            files={"photo": ("invoice.png", png, "image/png")},
        ))

    def answer_callback_query(self, callback_id: str) -> TgResult:
        if not isinstance(callback_id, str) or not 1 <= len(callback_id) <= 256:
            raise ValueError("Invalid callback ID")
        return classify(outbound.telegram_call(self._token, "answerCallbackQuery", {"callback_query_id": callback_id}))
