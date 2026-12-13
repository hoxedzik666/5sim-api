"""Defence in depth (XMR spec 05 sections 2.2/2.3): bearer tokens of /d/<token> and /o/<token> and
Monero-length runs never reach the panel database, even when the gateway sent them unmasked.

Path vectors mirror waf/tests/test_event.lua (path_only); excerpt vectors mirror
waf/tests/test_payload_cache.lua and ai-engineering/evaluations/tools/test_tools.py. Pure: no database.
"""

from __future__ import annotations

import base64
import json

import pytest

from panels.tests.test_event_sink import event, now, payload
from panels.waf_panel.eventschema import mask_token_path, parse_event, parse_payload, redact_excerpt

XMR95 = ("4Fixture" + "XmrAddr0" * 12)[:95]
XMR106 = ("4Fixture" + "XmrIntg0" * 13)[:106]

PATHS = [
    # delivery links, allowed suffixes per prefix
    ("/d/AbC123secretTok/claim", "/d/[REDACTED]/claim", "AbC123secretTok"),
    ("/%64/fixture-token-A/claim", "/d/[REDACTED]/claim", "fixture-token-A"),
    ("/d%2Ffixture-token-B/claim", "/d/[REDACTED]/claim", "fixture-token-B"),
    ("/%64%2Ffixture-token-C/claim", "/d/[REDACTED]/claim", "fixture-token-C"),
    ("/d%2Ffixture-token-D/fixture-token-D", "/d/[REDACTED]", "fixture-token-D"),
    # order pages
    ("/o/fixture-order-A", "/o/[REDACTED]", "fixture-order-A"),
    ("/o/fixture-order-B/refund-address", "/o/[REDACTED]/refund-address", "fixture-order-B"),
    ("/o/fixture-order-C/cancel", "/o/[REDACTED]/cancel", "fixture-order-C"),
    ("/o/fixture-order-D/fixture-order-D", "/o/[REDACTED]", "fixture-order-D"),
    ("/o/fixture-order-E/claim", "/o/[REDACTED]", "fixture-order-E"),
    ("/o/fixture-order-F/", "/o/[REDACTED]", "fixture-order-F"),
    ("/o/fixture-order-G/cancel/x", "/o/[REDACTED]", "fixture-order-G"),
    ("/o/fixture-order-H/CANCEL", "/o/[REDACTED]", "fixture-order-H"),
    ("/d/fixture-order-I/cancel", "/d/[REDACTED]", "fixture-order-I"),
    ("/o%2Ffixture-order-J/cancel", "/o/[REDACTED]/cancel", "fixture-order-J"),
    ("/o%2ffixture-order-K", "/o/[REDACTED]", "fixture-order-K"),
    ("/%6F/fixture-order-L/refund-address", "/o/[REDACTED]/refund-address", "fixture-order-L"),
    ("/%4f/fixture-order-M", "/o/[REDACTED]", "fixture-order-M"),
    ("/%6F%2Ffixture-order-N/cancel", "/o/[REDACTED]/cancel", "fixture-order-N"),
    ("/%256F%252Ffixture-order-O/cancel", "/o/[REDACTED]/cancel", "fixture-order-O"),
    ("/%25256F/fixture-order-P", "/o/[REDACTED]", "fixture-order-P"),
    ("/o/fixture-order-Q/%63ancel", "/o/[REDACTED]", "fixture-order-Q"),
    ("/O/fixture-order-R/cancel", "/o/[REDACTED]/cancel", "fixture-order-R"),
    ("/D/fixture-order-S/claim", "/d/[REDACTED]/claim", "fixture-order-S"),
    ("//o/fixture-order-T", "/o/[REDACTED]", "fixture-order-T"),
    ("/o//fixture-order-U/cancel", "/o/[REDACTED]/cancel", "fixture-order-U"),
    ("/%2F%2Fd%2Ffixture-order-V", "/d/[REDACTED]", "fixture-order-V"),
    # already masked by the gateway: unchanged
    ("/d/[REDACTED]/claim", "/d/[REDACTED]/claim", None),
    ("/o/[REDACTED]/refund-address", "/o/[REDACTED]/refund-address", None),
]


@pytest.mark.parametrize(("raw", "want", "token"), PATHS)
def test_mask_token_path_matches_the_gateway(raw, want, token):
    assert mask_token_path(raw) == want


@pytest.mark.parametrize(("raw", "want", "token"), PATHS)
def test_unmasked_token_paths_never_reach_the_event_row(raw, want, token):
    row, err = parse_event(json.dumps(event(path=raw)), now())
    assert err is None, err
    assert row["path"] == want
    if token:
        assert token not in json.dumps(row, default=str)


@pytest.mark.parametrize("path", ["/o", "/o/", "/o//", "/ox/abc", "/oo/abc", "/order/abc", "/x/o/abc", "/shop",
                                  "/%6F", "/d", "/dx/abc", "/", "/.env", "/download/x"])
def test_non_token_paths_are_untouched(path):
    assert mask_token_path(path) == path
    row, err = parse_event(json.dumps(event(path=path)), now())
    assert err is None and row["path"] == path


def test_hostile_paths_are_bounded():
    assert mask_token_path("/o/" + "A" * 2000 + "/cancel") == "/o/[REDACTED]/cancel"
    row, err = parse_event(json.dumps(event(path="/" + "%25" * 600)), now())
    assert err is None and len(row["path"]) <= 600


EXCERPTS = [
    ("GET /o/AbC123_-xyz/cancel", "GET /o/[REDACTED]/cancel", "AbC123_-xyz"),
    ("../o/tok3n", "../o/[REDACTED]", "tok3n"),
    ("a /d/x1 b /o/y2/cancel c", "a /d/[REDACTED] b /o/[REDACTED]/cancel c", None),
    ("%2F%6f%2Fz3", "/o/[REDACTED]", "z3"),
    ("/%6F/encTokL/cancel", "/o/[REDACTED]/cancel", "encTokL"),
    (XMR95, "[REDACTED_XMR]", XMR95),
    (XMR106, "[REDACTED_XMR]", XMR106),
    (XMR95.lower(), "[REDACTED_XMR]", XMR95.lower()),
    ("address=" + XMR95 + "&x=<script>", "address=[REDACTED_XMR]&x=<script>", XMR95),
    ("monero:" + XMR106 + "?tx_amount=1", "monero:[REDACTED_XMR]?tx_amount=1", XMR106),
    ("a" * 90, "[REDACTED_XMR]", None),
    ("1' UNION SELECT 1-- -", "1' UNION SELECT 1-- -", None),
    ("a" * 89, "a" * 89, None),
    ("f" * 64, "f" * 64, None),
    ("and/or /order/abc /o/", "and/or /order/abc /o/", None),
]


@pytest.mark.parametrize(("raw", "want", "secret"), EXCERPTS)
def test_redact_excerpt(raw, want, secret):
    assert redact_excerpt(raw) == want


@pytest.mark.parametrize(("raw", "want", "secret"), EXCERPTS)
def test_payload_display_and_excerpt_are_redacted_before_storage(raw, want, secret):
    data = raw.encode()[:256]
    row, err = parse_payload(json.dumps(payload(excerpt_b64=base64.b64encode(data).decode(), display=raw)), now())
    assert err is None, err
    assert row["display"] == want
    stored = base64.b64decode(row["excerpt_b64"])
    assert len(stored) <= 256
    if secret:
        assert secret not in row["display"] and secret.encode() not in stored
    else:
        assert stored == want.encode()[:256]


def test_excerpt_bytes_outside_the_masks_are_preserved():
    data = b"\xff\xfe binary /o/tokX/cancel \xc3\xa9"
    row, err = parse_payload(json.dumps(payload(excerpt_b64=base64.b64encode(data).decode())), now())
    assert err is None
    assert base64.b64decode(row["excerpt_b64"]) == b"\xff\xfe binary /o/[REDACTED]/cancel \xc3\xa9"


def test_redacted_excerpt_stays_within_the_excerpt_limit():
    data = b"/o/x" * 64  # 256 bytes; each mask is longer than the token it replaces
    row, err = parse_payload(json.dumps(payload(excerpt_b64=base64.b64encode(data).decode())), now())
    assert err is None
    stored = base64.b64decode(row["excerpt_b64"])
    assert len(stored) <= 256 and b"/o/x/" not in stored
