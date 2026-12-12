"""The WAF config document edited in the panel and its validation (pure).

A document is `{"apps": <apps.json registry>, "rules": <ruleset> | None, "settings": {...}}`, the
three snapshot fields of INFRA_V2_CONTRACTS section 5. The gateway re-validates everything
(`waf.apps.validate`, `waf.rules.validate`); this module mirrors the rules it can check in Python
so the panel refuses an invalid version before it is ever published, and adds the panel-level
owner decision D8 (`fake_passwd` is always false).
"""

from __future__ import annotations

import copy
import re
from typing import Any

from panels.waf_panel import iputil

MODES = ("monitor", "deceive", "enforce")
#: waf.apps.PLANES (ADR-018): which gateway serves the app. Absent = public.
PLANES = ("public", "management")
MODE_RANK = {"monitor": 0, "deceive": 1, "enforce": 2}
RATELIMIT_PROFILES = ("cheap-429", "soft-200")
#: waf.deception.PROFILES minus `fake-passwd` (D8: not offered in the panel) and `default`.
DECEPTION_PROFILES = (
    "sql-stable", "echo-escaped", "file-not-found", "generic-200", "honeypot-env", "honeypot-git",
    "honeypot-wp-login", "soft-200", "no-redirect", "llm-canned", "cheap-429",
)
LIMITS = {"rps": 10000, "burst": 100000, "conn": 10000, "body_kb": 10240}
APP_FIELDS = {
    "id", "hosts", "upstream", "plane", "mode", "public_paths", "deny_paths", "never_deceive", "deception_profile",
    "ratelimit_profile", "llm", "fake_passwd", "limits", "allowlist",
}
PATH_FIELDS = ("public_paths", "deny_paths", "never_deceive")
MAX_APPS, MAX_HOSTS, MAX_PATHS, MAX_PATH_LEN, MAX_ALLOWLIST = 256, 64, 100, 256, 256

RULE_STAGES = ("experimental", "validated", "disabled")
RULE_CATEGORIES = (
    "sqli", "xss", "traversal", "rce", "lfi", "scanner", "protocol", "honeypot", "bot", "policy",
    "prompt-injection", "open-redirect", "expansion", "fuzzing",
)
RULE_TARGETS = ("method", "uri", "args", "args_names", "headers", "user_agent", "body")
RULE_OPERATORS = ("contains", "contains_any", "equals", "starts_with", "pattern", "regex")
RULE_TRANSFORMS = ("lowercase", "urldecode", "urldecode_multi", "remove_nulls", "compress_ws",
                   "html_entity_decode", "normalize_path")

SETTINGS_DEFAULTS: dict[str, Any] = {
    "under_attack": False,
    "tarpit": True,
    "ip_allow": [],
    "ip_clear": [],
    "global_ratelimit": None,
    "payload_ttl": 604800,
}
MAX_IP_CLEAR = 500
PAYLOAD_TTL_MAX = 604800  # D5: payload excerpts are kept 7 days at most

_APP_ID = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
_HOST = re.compile(r"^(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
_UPSTREAM = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$")
_RULE_ID = re.compile(r"^WAF-\d{4}$")
_HEADER_TARGET = re.compile(r"^header:[A-Za-z0-9-]+$")


def default_doc() -> dict[str, Any]:
    return {"apps": {"schema": 1, "version": "panel", "apps": []}, "rules": None,
            "settings": copy.deepcopy(SETTINGS_DEFAULTS)}


def normalized(doc: dict[str, Any]) -> dict[str, Any]:
    """Deep copy with the settings defaults filled in."""
    out = copy.deepcopy(doc)
    settings = dict(SETTINGS_DEFAULTS)
    settings.update(out.get("settings") or {})
    out["settings"] = copy.deepcopy(settings)
    out.setdefault("rules", None)
    return out


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _paths(errs: list[str], where: str, name: str, value: Any) -> None:
    if value is None:
        return
    if not isinstance(value, list) or len(value) > MAX_PATHS:
        errs.append(f"{where}: {name} must be a list of at most {MAX_PATHS} paths")
        return
    for p in value:
        if not isinstance(p, str) or not p.startswith("/") or len(p) > MAX_PATH_LEN or re.search(r"[\s\x00-\x1f\x7f]", p):
            errs.append(f"{where}: {name} entries start with / and have no whitespace")
            return


def validate_apps(reg: Any) -> list[str]:
    errs: list[str] = []
    if not isinstance(reg, dict):
        return ["apps must be an object"]
    if reg.get("schema") != 1:
        errs.append("apps.schema must be 1")
    version = reg.get("version")
    if not isinstance(version, str) or not 0 < len(version) <= 64:
        errs.append("apps.version must be a non-empty string")
    apps = reg.get("apps")
    if not isinstance(apps, list) or not apps:
        return [*errs, "apps.apps must be a non-empty list"]
    if len(apps) > MAX_APPS:
        errs.append(f"more than {MAX_APPS} apps")
    ids: set[str] = set()
    hosts: set[str] = set()
    for i, a in enumerate(apps[:MAX_APPS]):
        where = f"apps[{i}]"
        if not isinstance(a, dict):
            errs.append(f"{where} must be an object")
            continue
        app_id = a.get("id")
        if not isinstance(app_id, str) or not _APP_ID.match(app_id):
            errs.append(f"{where}: id must match ^[a-z][a-z0-9-]{{1,30}}$")
        elif app_id in ids:
            errs.append(f"{where}: duplicate id {app_id}")
        else:
            ids.add(app_id)
            where = f"app {app_id}"
        unknown = set(a) - APP_FIELDS
        if unknown:
            errs.append(f"{where}: unknown fields {sorted(unknown)}")
        h = a.get("hosts")
        if not isinstance(h, list) or not h or len(h) > MAX_HOSTS:
            errs.append(f"{where}: hosts must be a list of 1..{MAX_HOSTS} hostnames")
        else:
            for host in h:
                if not isinstance(host, str) or len(host) > 253 or not _HOST.match(host):
                    errs.append(f"{where}: host {host!r} is not a lowercase hostname (no port, only a leading *.)")
                elif host in hosts:
                    errs.append(f"{where}: duplicate host {host}")
                else:
                    hosts.add(host)
        if not isinstance(a.get("upstream"), str) or not _UPSTREAM.match(a["upstream"]):
            errs.append(f"{where}: upstream must be an nginx upstream name")
        if "plane" in a and a["plane"] not in PLANES:
            errs.append(f"{where}: plane must be public or management")
        if "mode" in a and a["mode"] not in MODES:
            errs.append(f"{where}: mode must be monitor, deceive or enforce")
        for name in PATH_FIELDS:
            _paths(errs, where, name, a.get(name))
        if "deception_profile" in a and a["deception_profile"] not in DECEPTION_PROFILES:
            errs.append(f"{where}: deception_profile is not offered")
        if "ratelimit_profile" in a and a["ratelimit_profile"] not in RATELIMIT_PROFILES:
            errs.append(f"{where}: ratelimit_profile must be cheap-429 or soft-200")
        if "llm" in a and not isinstance(a["llm"], bool):
            errs.append(f"{where}: llm must be a boolean")
        if a.get("fake_passwd", False) is not False:
            errs.append(f"{where}: fake_passwd must stay false (owner decision D8)")
        limits = a.get("limits")
        if limits is not None:
            if not isinstance(limits, dict):
                errs.append(f"{where}: limits must be an object")
            else:
                for k, v in limits.items():
                    if k not in LIMITS:
                        errs.append(f"{where}: unknown limit {k}")
                    elif not _is_int(v) or not 1 <= v <= LIMITS[k]:
                        errs.append(f"{where}: limits.{k} must be an integer in 1..{LIMITS[k]}")
        allow = a.get("allowlist")
        if allow is not None:
            if not isinstance(allow, list) or len(allow) > MAX_ALLOWLIST:
                errs.append(f"{where}: allowlist must be a list of at most {MAX_ALLOWLIST} entries")
            else:
                for entry in allow:
                    problem = iputil.allowlist_problem(entry)
                    if problem:
                        errs.append(f"{where}: allowlist entry {entry!r}: {problem}")
    return errs


def validate_settings(s: Any) -> list[str]:
    if not isinstance(s, dict):
        return ["settings must be an object"]
    errs: list[str] = []
    unknown = set(s) - set(SETTINGS_DEFAULTS)
    if unknown:
        errs.append(f"settings: unknown fields {sorted(unknown)}")
    for key in ("under_attack", "tarpit"):
        if key in s and not isinstance(s[key], bool):
            errs.append(f"settings.{key} must be a boolean")
    allow = s.get("ip_allow", [])
    if not isinstance(allow, list) or len(allow) > MAX_ALLOWLIST:
        errs.append("settings.ip_allow must be a list")
    else:
        for entry in allow:
            problem = iputil.allowlist_problem(entry)
            if problem:
                errs.append(f"settings.ip_allow entry {entry!r}: {problem}")
    clear = s.get("ip_clear", [])
    if not isinstance(clear, list) or len(clear) > MAX_IP_CLEAR:
        errs.append(f"settings.ip_clear must be a list of at most {MAX_IP_CLEAR} entries")
    else:
        for item in clear:
            if (not isinstance(item, dict) or set(item) != {"ip", "at"} or iputil.parse_ip(item.get("ip")) is None
                    or not _is_int(item.get("at")) or item["at"] <= 0):
                errs.append("settings.ip_clear entries are {ip, at} with a valid address and epoch seconds")
                break
    grl = s.get("global_ratelimit")
    if grl is not None and (
        not isinstance(grl, dict) or set(grl) != {"limit", "window"}
        or not _is_int(grl.get("limit")) or not 1 <= grl["limit"] <= 1_000_000
        or not _is_int(grl.get("window")) or not 1 <= grl["window"] <= 3600
    ):
        errs.append("settings.global_ratelimit must be null or {limit 1..1000000, window 1..3600}")
    ttl = s.get("payload_ttl", SETTINGS_DEFAULTS["payload_ttl"])
    if not _is_int(ttl) or not 3600 <= ttl <= PAYLOAD_TTL_MAX:
        errs.append(f"settings.payload_ttl must be an integer in 3600..{PAYLOAD_TTL_MAX} (D5)")
    return errs


def validate_rules(rs: Any) -> list[str]:
    if rs is None:
        return []
    if not isinstance(rs, dict):
        return ["rules must be an object or null"]
    errs: list[str] = []
    if rs.get("schema") != 1:
        errs.append("rules.schema must be 1")
    if not isinstance(rs.get("version"), str) or not rs["version"]:
        errs.append("rules.version must be a non-empty string")
    th = rs.get("thresholds")
    if (not isinstance(th, dict) or not _is_num(th.get("challenge")) or not _is_num(th.get("block"))
            or th["challenge"] <= 0 or th["block"] < th["challenge"]):
        errs.append("rules.thresholds need numbers 0 < challenge <= block")
    rules = rs.get("rules")
    if not isinstance(rules, list) or not rules:
        return [*errs, "rules.rules must be a non-empty list"]
    seen: set[str] = set()
    for i, r in enumerate(rules):
        if not isinstance(r, dict):
            errs.append(f"rule[{i}] must be an object")
            continue
        rid = r.get("id")
        if not isinstance(rid, str) or not _RULE_ID.match(rid):
            errs.append(f"rule[{i}]: id must look like WAF-1234")
            continue
        if rid in seen:
            errs.append(f"{rid}: duplicate id")
        seen.add(rid)
        if not _is_int(r.get("version")) or r["version"] < 1:
            errs.append(f"{rid}: version must be an integer >= 1")
        if r.get("stage") not in RULE_STAGES:
            errs.append(f"{rid}: stage must be experimental, validated or disabled")
        if r.get("category") not in RULE_CATEGORIES:
            errs.append(f"{rid}: unknown category")
        if not isinstance(r.get("description"), str) or len(r["description"]) < 10:
            errs.append(f"{rid}: description too short")
        if not _is_num(r.get("score")) or not 1 <= r["score"] <= 100:
            errs.append(f"{rid}: score must be 1..100")
        targets = r.get("targets")
        if not isinstance(targets, list) or not targets or any(
            not isinstance(t, str) or (t not in RULE_TARGETS and not _HEADER_TARGET.match(t)) for t in targets
        ):
            errs.append(f"{rid}: targets must be a non-empty list of known targets")
        if any(t not in RULE_TRANSFORMS for t in r.get("transforms") or []):
            errs.append(f"{rid}: unknown transform")
        op = r.get("operator")
        if op not in RULE_OPERATORS:
            errs.append(f"{rid}: unknown operator")
        elif op == "contains_any":
            vals = r.get("values")
            if not isinstance(vals, list) or not vals or any(not isinstance(v, str) or len(v) < 2 for v in vals):
                errs.append(f"{rid}: contains_any needs values of at least 2 characters")
        elif not isinstance(r.get("value"), str) or len(r["value"]) < 2:
            errs.append(f"{rid}: {op} needs a value of at least 2 characters")
    return errs


def validate_doc(doc: Any) -> list[str]:
    if not isinstance(doc, dict) or set(doc) - {"apps", "rules", "settings"}:
        return ["config must be {apps, rules, settings}"]
    return validate_apps(doc.get("apps")) + validate_rules(doc.get("rules")) + validate_settings(doc.get("settings"))


def find_app(doc: dict[str, Any], app_id: str) -> dict[str, Any] | None:
    for a in doc.get("apps", {}).get("apps", []):
        if isinstance(a, dict) and a.get("id") == app_id:
            return a
    return None


def find_rule(doc: dict[str, Any], rule_id: str) -> dict[str, Any] | None:
    for r in (doc.get("rules") or {}).get("rules", []):
        if isinstance(r, dict) and r.get("id") == rule_id:
            return r
    return None


def allow_networks(doc: dict[str, Any]) -> list[iputil.IPNetwork]:
    """Every allowlisted network in the document (settings.ip_allow and app allowlists)."""
    nets = []
    entries = list((doc.get("settings") or {}).get("ip_allow") or [])
    for a in doc.get("apps", {}).get("apps", []):
        entries.extend(a.get("allowlist") or [])
    for entry in entries:
        net = iputil.parse_network(entry)
        if net is not None:
            nets.append(net)
    return nets
