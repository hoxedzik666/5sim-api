"""Gunicorn access-log redaction: buyer tokens in `/d/<token>` and `/o/<token>` never reach the log."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from gunicorn.glogging import Logger

_CONF_PATH = Path(__file__).resolve().parent.parent / "gunicorn.conf.py"


def _load_conf():
    spec = importlib.util.spec_from_file_location("gunicorn_conf_under_test", _CONF_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


conf = _load_conf()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # delivery links (existing behaviour)
        ("/d/abc123", "/d/<redacted>"),
        ("GET /d/abc123/claim HTTP/1.1", "GET /d/<redacted>/claim HTTP/1.1"),
        ("https://shop.example/d/abc123", "https://shop.example/d/<redacted>"),
        # buyer order page
        ("/o/abc123", "/o/<redacted>"),
        ("GET /o/abc123 HTTP/1.1", "GET /o/<redacted> HTTP/1.1"),
        ("/o/abc123/cancel", "/o/<redacted>/cancel"),
        ("POST /o/abc123/refund-address HTTP/1.1", "POST /o/<redacted>/refund-address HTTP/1.1"),
        ("https://shop.example/o/abc123/cancel", "https://shop.example/o/<redacted>/cancel"),
        # uppercase / mixed-case tokens and prefixes
        ("/o/AbC-xYz_09", "/o/<redacted>"),
        ("/O/AbC123", "/O/<redacted>"),
        ("/D/AbC123", "/D/<redacted>"),
        # query string and fragment stay, token goes
        ("/o/abc123?lang=en", "/o/<redacted>?lang=en"),
        ("GET /o/abc123/cancel?x=1 HTTP/1.1", "GET /o/<redacted>/cancel?x=1 HTTP/1.1"),
        ("/o/abc123#top", "/o/<redacted>#top"),
        # both kinds in one value
        ("/d/aaa -> /o/bbb", "/d/<redacted> -> /o/<redacted>"),
    ],
)
def test_buyer_tokens_are_redacted(raw: str, expected: str) -> None:
    out = conf.redact_delivery_tokens(raw)
    assert out == expected
    assert "abc123" not in out and "AbC" not in out


@pytest.mark.parametrize(
    "raw",
    [
        "/ox/abc123",
        "/orders",
        "/orders/abc123",
        "GET /orders?page=2 HTTP/1.1",
        "/o/",
        "/do/abc123",
        "/dx/abc123",
        "/admin/products/12",
        "-",
        "",
    ],
)
def test_other_paths_are_untouched(raw: str) -> None:
    assert conf.redact_delivery_tokens(raw) == raw


def test_logger_atoms_redact_request_line_path_and_referer(monkeypatch: pytest.MonkeyPatch) -> None:
    base = {
        "r": "GET /o/secrettok/cancel?x=1 HTTP/1.1",
        "U": "/o/secrettok/cancel",
        "f": "https://shop.example/d/othertok",
        "{referer}i": "https://shop.example/o/secrettok",
        "s": 200,
    }
    monkeypatch.setattr(Logger, "atoms", lambda self, resp, req, environ, request_time: dict(base))
    logger = object.__new__(conf.RedactingLogger)
    atoms = logger.atoms(None, None, {}, None)
    assert atoms["r"] == "GET /o/<redacted>/cancel?x=1 HTTP/1.1"
    assert atoms["U"] == "/o/<redacted>/cancel"
    assert atoms["f"] == "https://shop.example/d/<redacted>"
    assert atoms["{referer}i"] == "https://shop.example/o/<redacted>"
    assert atoms["s"] == 200
    assert "secrettok" not in repr(atoms) and "othertok" not in repr(atoms)
