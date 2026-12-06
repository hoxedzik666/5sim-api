"""Small declarative validator shared by HTML forms and the JSON API."""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlparse

from app.common.errors import ApiError

_TAG_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,39}$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,79}$")
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}$")
_HEADER_RE = re.compile(r"^[A-Za-z0-9-]{1,80}$")


@dataclass
class F:
    kind: str = "str"
    required: bool = False
    max_len: int = 200
    min_len: int = 0
    choices: Iterable[str] | None = None
    min_value: float | Decimal | None = None
    max_value: float | Decimal | None = None
    default: Any = None
    check: Callable[[Any], str | None] | None = field(default=None, repr=False)


def _clean(name: str, spec: F, raw: Any) -> Any:
    if spec.kind == "bool":
        if isinstance(raw, bool):
            return raw
        return str(raw).strip().lower() in {"1", "true", "on", "yes"}
    if spec.kind == "tags":
        items = raw if isinstance(raw, list) else str(raw or "").split(",")
        tags = sorted({str(t).strip().lower() for t in items if str(t).strip()})
        bad = [t for t in tags if not _TAG_RE.match(t)]
        if bad:
            raise ValueError("invalid_tags")
        if len(tags) > 20:
            raise ValueError("too_many_tags")
        return tags
    text = "" if raw is None else str(raw).strip()
    if text == "":
        if spec.required:
            raise ValueError("required")
        return spec.default
    if spec.kind in {"str", "text"}:
        if len(text) > spec.max_len:
            raise ValueError("too_long")
        if len(text) < spec.min_len:
            raise ValueError("too_short")
        if spec.choices is not None and text not in set(spec.choices):
            raise ValueError("invalid_choice")
        return text
    if spec.kind == "slug":
        if not _SLUG_RE.match(text):
            raise ValueError("invalid_slug")
        return text
    if spec.kind == "email":
        if not _EMAIL_RE.match(text):
            raise ValueError("invalid_email")
        return text.lower()
    if spec.kind == "header":
        if not _HEADER_RE.match(text):
            raise ValueError("invalid_header")
        return text
    if spec.kind == "url":
        parsed = urlparse(text)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or len(text) > 500:
            raise ValueError("invalid_url")
        if parsed.username or parsed.password:
            raise ValueError("url_credentials_not_allowed")
        return text
    if spec.kind == "path":
        if not text.startswith("/") or len(text) > 300 or "://" in text:
            raise ValueError("invalid_path")
        return text
    if spec.kind in {"int", "id"}:
        try:
            value = int(text)
        except ValueError:
            raise ValueError("invalid_number") from None
        if spec.min_value is not None and value < spec.min_value:
            raise ValueError("too_small")
        if spec.max_value is not None and value > spec.max_value:
            raise ValueError("too_large")
        return value
    if spec.kind == "decimal":
        try:
            dec = Decimal(text.replace(",", "."))
        except InvalidOperation:
            raise ValueError("invalid_number") from None
        if not dec.is_finite():
            raise ValueError("invalid_number")
        if spec.min_value is not None and dec < Decimal(str(spec.min_value)):
            raise ValueError("too_small")
        if spec.max_value is not None and dec > Decimal(str(spec.max_value)):
            raise ValueError("too_large")
        return dec
    if spec.kind == "datetime":
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            raise ValueError("invalid_datetime") from None
        return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    if spec.kind == "currency":
        if not re.fullmatch(r"[A-Z]{3}", text.upper()):
            raise ValueError("invalid_currency")
        return text.upper()
    raise ValueError("unsupported")


def validate(data: Mapping[str, Any], schema: Mapping[str, F], partial: bool = False) -> dict[str, Any]:
    """Return cleaned values for known keys; raise ApiError(422) listing field errors."""
    out: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for name, spec in schema.items():
        if partial and name not in data:
            continue
        raw = data.get(name)
        if spec.kind == "bool" and name not in data:
            raw = False if not partial else None
            if raw is None:
                continue
        try:
            value = _clean(name, spec, raw)
            if spec.check and value is not None:
                problem = spec.check(value)
                if problem:
                    raise ValueError(problem)
            out[name] = value
        except ValueError as exc:
            errors[name] = str(exc)
    if errors:
        raise ApiError("validation_error", "Validation failed", 422, fields=errors)
    return out
