import json
import logging
import re
import sys

from flask import g, has_request_context

_BOT_TOKEN = re.compile(r"(bot)?\d{6,}:[A-Za-z0-9_-]{20,}")  # Telegram bot tokens, with or without the /bot prefix
_SCHEME = re.compile(r"(?i)\b(bearer|basic|token)(\s+)[A-Za-z0-9._~+/=-]{8,}")
_KEY_VALUE = re.compile(
    r"(?i)(authorization|x-api-key|api[_-]?key|access[_-]?token|token|secret|password|passwd|pwd)"
    r"(\"?\s*[:=]\s*\"?)(?:(?:bearer|basic|token)\s+)?[^\s\",&;]+"
)


def redact(text: str) -> str:
    """Remove credentials from free text (log messages, job errors, outbound error messages)."""
    text = _BOT_TOKEN.sub(lambda m: (m.group(1) or "") + "<redacted>", text)
    text = _SCHEME.sub(r"\1\2<redacted>", text)
    return _KEY_VALUE.sub(r"\1\2<redacted>", text)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact(record.getMessage()),
        }
        if has_request_context():
            payload["request_id"] = g.get("request_id", "")
        if record.exc_info:
            payload["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


class RedactingFormatter(logging.Formatter):
    """Plain-text formatter for development that applies the same redaction as the JSON one."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def configure_logging(level: str = "INFO", json_logs: bool = True) -> None:
    root = logging.getLogger()
    if any(getattr(h, "_hub", False) for h in root.handlers):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler._hub = True  # type: ignore[attr-defined]
    handler.setFormatter(JsonFormatter() if json_logs else RedactingFormatter("%(levelname)s %(name)s: %(message)s"))
    root.addHandler(handler)
    root.setLevel(level)
    logging.getLogger("werkzeug").setLevel("WARNING")
