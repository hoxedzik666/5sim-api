"""Defensive validation of stream entries from the gateway (contract sections 4 and 8; pure).

`parse_event(raw)` and `parse_payload(raw)` return `(row, None)` or `(None, reason)`. Anything
unknown, oversize, mistyped or containing NUL/control characters in a structured field is dropped
with a short reason code (counted by the sink, never logged with its content). Events of schema 1
and 2 are accepted; schema-2 fields are optional.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from panels.waf_panel import iputil

MAX_EVENT_BYTES = 16384
MAX_PAYLOAD_BYTES = 8192
ACTIONS_V1 = {"allow", "log", "challenge", "block"}
ACTIONS_V2 = ACTIONS_V1 | {"deceive"}
MODES = {"monitor", "challenge", "deceive", "enforce"}
STAGES = {"experimental", "validated", "disabled"}
REP_STATES = {"clean", "watch", "suspicious", "confirmed"}
V1_REQUIRED: dict[str, Any] = {
    "schema": int, "ts": (int, float), "request_id": str, "client_ip": str, "host": str, "method": str, "path": str,
    "mode": str, "action": str, "recommended": str, "score": (int, float), "score_total": (int, float),
    "ruleset_version": str, "ratelimited": bool, "skipped": list, "matches": list,
}
V1_OPTIONAL = {"status"}
V2_OPTIONAL = {"app", "would", "deception_profile", "reputation", "payload_ids", "country", "cf_ray", "signals"}
PAYLOAD_FIELDS = {"id", "rule", "category", "target", "app", "stage", "first", "last", "count"}
PAYLOAD_OPTIONAL = {"excerpt_b64", "display", "ips"}
#: events whose timestamp is further off than this are stored with the time they were received
TS_PAST = timedelta(days=1)
TS_FUTURE = timedelta(minutes=5)

_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_RID = re.compile(r"^[A-Za-z0-9-]{0,64}$")
_METHOD = re.compile(r"^[A-Z]{1,16}$")
_HOST = re.compile(r"^[A-Za-z0-9.:\[\]_-]{0,253}$")
_APP = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_RULE = re.compile(r"^WAF-\d{4}$")
_TOKEN = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_PAYLOAD_ID = re.compile(r"^[0-9a-f]{8,16}$")
_COUNTRY = re.compile(r"^[A-Z]{2}$")
_RAY = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_VERSION = re.compile(r"^[\x20-\x7e]{0,64}$")


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) < 1e12


def _int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _typed(v: Any, typ: Any) -> bool:
    if typ is int:
        return _int(v)
    if typ == (int, float):
        return _num(v)
    return isinstance(v, typ)


def _load(raw: Any, limit: int) -> tuple[dict[str, Any] | None, str | None]:
    if isinstance(raw, bytes):
        if len(raw) > limit:
            return None, "oversize"
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None, "not_utf8"
    if not isinstance(raw, str):
        return None, "missing"
    if len(raw.encode("utf-8")) > limit:
        return None, "oversize"
    try:
        obj = json.loads(raw)
    except ValueError:
        return None, "not_json"
    if not isinstance(obj, dict):
        return None, "not_object"
    return obj, None


def _clamp_ts(ts: float, now: datetime) -> datetime:
    try:
        when = datetime.fromtimestamp(float(ts), tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return now
    if when < now - TS_PAST or when > now + TS_FUTURE:
        return now
    return when


# Bearer-token routes (XMR spec 05 sections 2.2/2.3). The gateway already masks them
# (waf/lua/waf/event.lua path_only, waf/lua/waf/payload_cache.lua redact); this is defence in depth so an
# unmasked event never lands in the database. Keep in sync with those two files and with
# ai-engineering/aie/common.py SECRET_PATTERNS (shared vectors in the tests).
TOKEN_ROUTES = {
    "d": {"/claim", "/status", "/start-handoff", "/session", "/key.asc"},
    "o": {"/refund-address", "/cancel"},
}
DECODE_PASSES = 3  # the WAF's maximum URL decode depth
XMR_MIN_RUN = 90  # Monero addresses are 95 or 106 base58 characters
_ROUTE = re.compile(r"/([dDoO])/[^/]+(.*)", re.S)
_PCT = re.compile(r"%([0-9A-Fa-f]{2})")
_SLASHES = re.compile(r"//+")
_ENC_LETTER = {"64": "d", "44": "d", "6f": "o", "4f": "o"}
# '/' or %2F, the route letter or %64 %44 %6F %4F, '/' or %2F, then the token; every '%' may be followed
# by "25" repeats (multi-encoding). Possessive so a "25" run belongs to exactly one '%'.
_ROUTE_ANYWHERE = re.compile(
    rb"(?:/|%(?:25)*+2[fF])(?:([dDoO])|%(?:25)*+(6[4fF]|4[4fF]))(?:/|%(?:25)*+2[fF])[^/?#\s\"'<>]+")
_XMR_RUN = re.compile(rb"(?<![A-Za-z0-9])[A-Za-z0-9]{%d,}" % XMR_MIN_RUN)
MAX_EXCERPT_BYTES = 256


def mask_token_path(path: str) -> str:
    """Mask /d/<token> and /o/<token> like the gateway's path_only: the raw path and up to DECODE_PASSES
    percent-decoded readings, repeated slashes merged; only the prefix's allowed suffix is kept."""
    candidate = path
    for _ in range(DECODE_PASSES + 1):
        m = _ROUTE.fullmatch(_SLASHES.sub("/", candidate))
        if m:
            prefix, suffix = m.group(1).lower(), m.group(2)
            return f"/{prefix}/[REDACTED]" + (suffix if suffix in TOKEN_ROUTES[prefix] else "")
        decoded = _PCT.sub(lambda h: chr(int(h.group(1), 16)), candidate)
        if decoded == candidate:
            break
        candidate = decoded
    return path


def _redact_bytes(data: bytes) -> bytes:
    def route(m: re.Match[bytes]) -> bytes:
        letter = m.group(1).decode().lower() if m.group(1) else _ENC_LETTER[m.group(2).decode().lower()]
        return f"/{letter}/[REDACTED]".encode()

    return _XMR_RUN.sub(b"[REDACTED_XMR]", _ROUTE_ANYWHERE.sub(route, data))


def redact_excerpt(text: str) -> str:
    """Token routes anywhere (also percent-encoded) and alphanumeric runs of XMR_MIN_RUN+ characters, as
    the gateway's payload cache does before an excerpt is stored."""
    return _redact_bytes(text.encode("utf-8", "surrogatepass")).decode("utf-8", "surrogatepass")


def _safe_path(path: str) -> str:
    return _CTRL.sub(lambda m: f"\\x{ord(m.group()):02x}", mask_token_path(path))[:600]


def parse_event(raw: Any, now: datetime) -> tuple[dict[str, Any] | None, str | None]:
    e, err = _load(raw, MAX_EVENT_BYTES)
    if e is None:
        return None, err
    schema = e.get("schema")
    if schema not in (1, 2) or isinstance(schema, bool):
        return None, "schema"
    allowed = set(V1_REQUIRED) | V1_OPTIONAL | (V2_OPTIONAL if schema == 2 else set())
    if set(e) - allowed:
        return None, "unknown_field"
    for key, typ in V1_REQUIRED.items():
        if key not in e or not _typed(e[key], typ):
            return None, f"field_{key}"
    if e["action"] not in (ACTIONS_V2 if schema == 2 else ACTIONS_V1) or e["recommended"] not in ACTIONS_V2:
        return None, "action"
    if e["mode"] not in MODES:
        return None, "mode"
    ip = iputil.parse_ip(e["client_ip"])
    if ip is None:
        return None, "client_ip"
    if not _RID.match(e["request_id"]) or not _METHOD.match(e["method"]) or not _HOST.match(e["host"]):
        return None, "field_format"
    if not _VERSION.match(e["ruleset_version"]):
        return None, "field_format"
    path = e["path"]
    if len(path) > 2048 or "?" in path or "\x00" in path:
        return None, "path"
    if "status" in e and (not _int(e["status"]) or not 100 <= e["status"] <= 599):
        return None, "status"
    skipped = e["skipped"]
    if len(skipped) > 32 or any(not isinstance(s, str) or len(s) > 64 or _CTRL.search(s) for s in skipped):
        return None, "skipped"
    matches, rule_ids = [], []
    if len(e["matches"]) > 64:
        return None, "matches"
    for m in e["matches"]:
        if (not isinstance(m, dict) or set(m) - {"id", "category", "score", "stage", "target"}
                or not isinstance(m.get("id"), str) or not _RULE.match(m["id"])
                or not isinstance(m.get("category"), str) or not _TOKEN.match(m["category"])
                or not _num(m.get("score")) or m.get("stage") not in STAGES
                or not isinstance(m.get("target"), str) or len(m["target"]) > 128 or _CTRL.search(m["target"])):
            return None, "matches"
        matches.append({k: m[k] for k in ("id", "category", "score", "stage", "target")})
        if m["id"] not in rule_ids:
            rule_ids.append(m["id"])

    row: dict[str, Any] = {
        "ts": _clamp_ts(e["ts"], now), "schema": schema, "request_id": e["request_id"], "client_ip": str(ip),
        "host": e["host"].lower(), "method": e["method"], "path": _safe_path(path), "mode": e["mode"],
        "action": e["action"], "recommended": e["recommended"], "score": float(e["score"]),
        "score_total": float(e["score_total"]), "ruleset_version": e["ruleset_version"],
        "ratelimited": e["ratelimited"], "status": e.get("status"), "rule_ids": rule_ids, "matches": matches,
        "skipped": list(skipped), "app": None, "would": None, "deception_profile": None, "rep_score": None,
        "rep_state": None, "payload_ids": [], "country": None, "cf_ray": None, "signals": [],
    }
    if schema == 2:
        app = e.get("app")
        if app is not None and (not isinstance(app, str) or not _APP.match(app)):
            return None, "app"
        would = e.get("would")
        if would is not None and would not in ACTIONS_V2:
            return None, "would"
        prof = e.get("deception_profile")
        if prof is not None and (not isinstance(prof, str) or not _TOKEN.match(prof)):
            return None, "deception_profile"
        rep = e.get("reputation")
        if rep is not None:
            if (not isinstance(rep, dict) or set(rep) - {"score", "state"} or not _num(rep.get("score"))
                    or rep.get("state") not in REP_STATES):
                return None, "reputation"
            row["rep_score"], row["rep_state"] = float(rep["score"]), rep["state"]
        pids = e.get("payload_ids", [])
        if not isinstance(pids, list) or len(pids) > 32 or any(not isinstance(p, str) or not _PAYLOAD_ID.match(p) for p in pids):
            return None, "payload_ids"
        country = e.get("country")
        if country is not None and (not isinstance(country, str) or not _COUNTRY.match(country)):
            return None, "country"
        ray = e.get("cf_ray")
        if ray is not None and (not isinstance(ray, str) or not _RAY.match(ray)):
            return None, "cf_ray"
        signals = e.get("signals", [])
        if not isinstance(signals, list) or len(signals) > 32 or any(not isinstance(s, str) or not _TOKEN.match(s) for s in signals):
            return None, "signals"
        row.update(app=app, would=would, deception_profile=prof, payload_ids=list(dict.fromkeys(pids)),
                   country=country, cf_ray=ray, signals=list(dict.fromkeys(signals)))
    return row, None


def parse_payload(raw: Any, now: datetime) -> tuple[dict[str, Any] | None, str | None]:
    p, err = _load(raw, MAX_PAYLOAD_BYTES)
    if p is None:
        return None, err
    if set(PAYLOAD_FIELDS) - set(p):
        return None, "missing_field"
    if set(p) - PAYLOAD_FIELDS - PAYLOAD_OPTIONAL:
        return None, "unknown_field"
    if (not isinstance(p["id"], str) or not _PAYLOAD_ID.match(p["id"])
            or not isinstance(p["rule"], str) or not _RULE.match(p["rule"])
            or not isinstance(p["category"], str) or not _TOKEN.match(p["category"])
            or not isinstance(p["target"], str) or len(p["target"]) > 128 or _CTRL.search(p["target"])
            or not isinstance(p["app"], str) or not _APP.match(p["app"])
            or p["stage"] not in STAGES or not _num(p["first"]) or not _num(p["last"])
            or not _int(p["count"]) or not 1 <= p["count"] <= 2**53):
        return None, "field_format"
    row: dict[str, Any] = {
        "id": p["id"], "rule": p["rule"], "category": p["category"], "target": p["target"], "app": p["app"],
        "stage": p["stage"], "first_seen": _clamp_ts(p["first"], now), "last_seen": _clamp_ts(p["last"], now),
        "count": p["count"], "excerpt_b64": None, "display": None, "ips": [],
    }
    # Excerpts only for validated matches (INFRA_V2 6.7, threat model L1): dropped otherwise.
    if p["stage"] == "validated":
        ex = p.get("excerpt_b64")
        if ex is not None:
            if not isinstance(ex, str) or len(ex) > 344:
                return None, "excerpt"
            try:
                decoded = base64.b64decode(ex, validate=True)
            except (binascii.Error, ValueError):
                return None, "excerpt"
            if len(decoded) > MAX_EXCERPT_BYTES or b"\x00" in decoded:
                return None, "excerpt"
            # Redact first, then cut (a mask can be longer than what it replaces), like the gateway.
            row["excerpt_b64"] = base64.b64encode(_redact_bytes(decoded)[:MAX_EXCERPT_BYTES]).decode("ascii")
        disp = p.get("display")
        if disp is not None:
            if not isinstance(disp, str) or len(disp) > 2048 or "\x00" in disp:
                return None, "display"
            row["display"] = redact_excerpt(disp)
    ips = p.get("ips", [])
    if not isinstance(ips, list) or len(ips) > 10:
        return None, "ips"
    for value in ips:
        ip = iputil.parse_ip(value)
        if ip is None:
            return None, "ips"
        row["ips"].append(str(ip))
    return row, None
