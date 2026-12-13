"""``aie waf``: WAF rule validation, fixture management, scoring tests, false-positive reports, request
sample analysis and WAF event parsing/formatting.

The detection engine is the Lua code in ``waf/lua`` - this module never re-implements matching. It
runs ``waf/tools/score.lua`` and ``waf/tools/validate.lua`` under LuaJIT (or Lua 5.1) with fixed argv.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from ..common import REPO_ROOT, AieError, Report, emit, load_json, redact, resolve_input, run, which

WAF = REPO_ROOT / "waf"
DEFAULT_RULES = WAF / "rules" / "core.json"
DEFAULT_ATTACKS = WAF / "fixtures" / "attacks.json"
DEFAULT_BENIGN = WAF / "fixtures" / "benign.json"
EVENT_PREFIX = "waf_event "
RULE_ID = re.compile(r"^WAF-\d{4}$")
CASE_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}
EVENT_FIELDS: dict[str, type | tuple[type, ...]] = {
    "schema": int, "ts": (int, float), "request_id": str, "client_ip": str, "host": str, "method": str, "path": str,
    "mode": str, "action": str, "recommended": str, "score": (int, float), "score_total": (int, float),
    "ruleset_version": str, "ratelimited": bool, "skipped": list, "matches": list,
}
MATCH_FIELDS = {"id": str, "category": str, "score": (int, float), "stage": str, "target": str}
ACTIONS = {"allow", "log", "challenge", "block"}
MODES = {"monitor", "challenge", "enforce"}
# Schema 2 (INFRA_V2 6.10, contract section 8): schema 1 fields plus per-app, deception and reputation data.
EVENT_FIELDS_V2: dict[str, type | tuple[type, ...]] = {
    **EVENT_FIELDS, "app": str, "reputation": dict, "payload_ids": list, "country": str, "signals": list,
}
EVENT_OPTIONAL_V2: dict[str, type | tuple[type, ...]] = {"would": str, "deception_profile": str, "cf_ray": str, "status": int}
ACTIONS_V2 = ACTIONS | {"deceive"}
EVENT_MODES_V2 = {"monitor", "deceive", "challenge", "enforce"}
WOULD = {"allow", "deceive", "challenge"}
SIGNALS = {"honeypot", "canary", "scanner", "404-burst", "ratelimit"}
REPUTATION_STATES = {"clean", "watch", "suspicious", "confirmed"}
APP_ID = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
COUNTRY = re.compile(r"^(?:[A-Z]{2}|T1)$")
CF_RAY = re.compile(r"^[A-Za-z0-9-]{1,64}$")
PAYLOAD_ID = re.compile(r"^[0-9a-f]{8}$")
PROFILE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")


def lua_binary() -> str:
    for cand in ("luajit", "lua5.1", "resty"):
        if which(cand):
            return cand
    raise AieError("LuaJIT (or lua5.1) is required to run the WAF engine; install luajit or use the OpenResty image")


def run_engine(script: str, *args: str, timeout: float = 60) -> tuple[int, Any]:
    proc = run([lua_binary(), str(WAF / "tools" / script), *args], timeout=timeout)
    if proc.returncode == 2:
        raise AieError(f"{script}: {proc.stderr.strip()[:500]}")
    try:
        return proc.returncode, json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise AieError(f"{script} produced no JSON: {proc.stderr.strip()[:300]}") from exc


def score(rules: Path, fixtures: Path | None = None, request: Path | None = None, mode: str = "monitor") -> dict[str, Any]:
    if mode not in MODES:
        raise AieError(f"mode must be one of {sorted(MODES)}")
    args = ["--rules", str(rules), "--mode", mode]
    args += ["--fixtures", str(fixtures)] if fixtures else ["--request", str(request)]
    return run_engine("score.lua", *args)[1]


# --- rules ------------------------------------------------------------------------------------------

def rules_validate(path: Path) -> Report:
    rep = Report("waf rules-validate", str(path))
    code, result = run_engine("validate.lua", str(path))
    for err in result.get("errors", []):
        rep.add("rule-schema", "critical", err)
    if code != 0 and not result.get("errors"):
        rep.add("rule-schema", "critical", "validator failed without details")
    try:
        data = load_json(path)
    except AieError:
        return rep
    rules = data.get("rules") if isinstance(data, dict) else None
    if not isinstance(rules, list):
        return rep
    stages = Counter(r.get("stage") for r in rules if isinstance(r, dict))
    rep.data.update({"rules": len(rules), "stages": dict(stages), "version": data.get("version")})
    for r in rules:
        if not isinstance(r, dict):
            continue
        rid = str(r.get("id"))
        values = r.get("values") if isinstance(r.get("values"), list) else [r.get("value")]
        for v in values:
            if isinstance(v, str) and len(v.strip()) < 3 and r.get("operator") != "equals":
                rep.add("fp-risk-short-value", "medium", f"value {v!r} is very short: high false-positive risk", rid)
        if isinstance(r.get("values"), list) and len(set(r["values"])) != len(r["values"]):
            rep.add("duplicate-values", "low", "values contain duplicates", rid)
        if r.get("operator") == "regex":
            rep.add("regex-openresty-only", "info", "regex rules run only inside OpenResty; unit tests skip them", rid)
        if r.get("stage") == "validated" and not r.get("reviewed_by"):
            rep.add("validated-without-review", "high", "stage validated but no reviewed_by (policy §4)", rid,
                    "promotion needs fixtures, an fp-report and the owner's approval recorded in reviewed_by")
        if "lowercase" not in (r.get("transforms") or ["lowercase"]) and r.get("operator") in ("contains", "contains_any"):
            rep.add("case-sensitive", "low", "no lowercase transform: case variations bypass the rule", rid)
    if stages.get("validated", 0) == 0:
        rep.notes.append("no validated rules: the WAF can score and log but never challenge or block (monitor-safe)")
    return rep


# --- fixtures ---------------------------------------------------------------------------------------

def validate_request(req: Any, where: str) -> list[str]:
    errs = []
    if not isinstance(req, dict):
        return [f"{where}: request must be an object"]
    if req.get("method") not in METHODS:
        errs.append(f"{where}: method must be one of {sorted(METHODS)}")
    if not isinstance(req.get("uri"), str) or not req["uri"].startswith("/"):
        errs.append(f"{where}: uri must start with '/'")
    for key in ("args", "headers"):
        if key in req and not isinstance(req[key], dict):
            errs.append(f"{where}: {key} must be an object")
    for k in (req.get("headers") or {}):
        if k != k.lower():
            errs.append(f"{where}: header names must be lowercase ({k})")
    return errs


SENSITIVE_HEADERS = {"authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key", "api-key",
                     "x-auth-token"}
PLACEHOLDER = "[REDACTED]"
# Synthetic stand-ins the fixture validator accepts: delivery and order links with a fixture- token, and
# Monero-like addresses that start (at the beginning of the alphanumeric run) with the marker
# [4578]Fixture, as in waf/tests/test_payload_cache.lua. Unmarked 95/106-character runs stay rejected.
FIXTURE_LINK = re.compile(r"/([do])/fixture-[A-Za-z0-9_-]+")
FIXTURE_XMR = re.compile(r"(?<![A-Za-z0-9])[4578]Fixture[0-9A-Za-z]+")


def _looks_like_credential(req: Any) -> bool:
    """Fixtures are synthetic. Sensitive headers may only carry the exact placeholder "[REDACTED]", and no
    other value may contain anything the redactor would mask (tokens, JWTs, keys, passwords, DSNs)."""
    if not isinstance(req, dict):
        return False
    headers = req.get("headers") if isinstance(req.get("headers"), dict) else {}
    for k, v in headers.items():
        if str(k).lower() in SENSITIVE_HEADERS and v != PLACEHOLDER:
            return True
    pairs = [f"{k}: {v}" for k, v in headers.items() if str(k).lower() not in SENSITIVE_HEADERS]
    if isinstance(req.get("args"), dict):
        pairs += [f"{k}={v}" for k, v in req["args"].items()]
    pairs += [str(req.get("uri", "")), str(req.get("body", ""))]
    # Delivery and order links must use obviously synthetic tokens (/d/fixture-..., /o/fixture-...), and
    # Monero-length values must carry the fixture marker.
    pairs = [FIXTURE_XMR.sub("[REDACTED_XMR]", FIXTURE_LINK.sub(r"/\1/[REDACTED]", p)) for p in pairs]
    return any(redact(p) != p for p in pairs)


def validate_fixtures(path: Path, rules_path: Path | None = None) -> list[str]:
    data = load_json(path)
    errs: list[str] = []
    if not isinstance(data, dict) or data.get("kind") not in ("attack", "benign") or not isinstance(data.get("cases"), list):
        return [f"{path}: needs kind attack|benign and a cases array"]
    known = None
    if rules_path:
        known = {r.get("id") for r in load_json(rules_path).get("rules", []) if isinstance(r, dict)}
    names = set()
    for i, case in enumerate(data["cases"]):
        where = f"{path.name} case {i}"
        if not isinstance(case, dict):
            errs.append(f"{where}: must be an object")
            continue
        name = case.get("name")
        if not isinstance(name, str) or not CASE_NAME.match(name):
            errs.append(f"{where}: name must be lowercase-hyphenated")
        elif name in names:
            errs.append(f"{where}: duplicate name {name}")
        names.add(name)
        errs += validate_request(case.get("request"), where)
        expect = case.get("expect")
        if data["kind"] == "attack":
            if not isinstance(expect, list) or not expect or not all(isinstance(e, str) and RULE_ID.match(e) for e in expect):
                errs.append(f"{where}: attack cases need expect: [WAF-xxxx, ...]")
            elif known is not None:
                errs += [f"{where}: expects unknown rule {e}" for e in expect if e not in known]
        elif expect:
            errs.append(f"{where}: benign cases must not have expect")
        if _looks_like_credential(case.get("request")):
            errs.append(f"{where}: request contains something that looks like a real credential")
    return errs


def write_fixtures(path: Path, data: dict[str, Any]) -> None:
    """Stable layout (one case per line) written atomically, so diffs stay reviewable."""
    head = {k: v for k, v in data.items() if k != "cases"}
    lines = ["{"]
    lines += [f"  {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}," for k, v in head.items()]
    lines.append('  "cases": [')
    cases = [f"    {json.dumps(c, ensure_ascii=False)}" for c in data["cases"]]
    lines.append(",\n".join(cases))
    lines += ["  ]", "}"]
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".fixtures-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    os.replace(tmp, path)


# --- events -----------------------------------------------------------------------------------------

def extract_event(line: str) -> dict[str, Any] | None:
    """Parse a raw JSON event line or an nginx error-log line containing 'waf_event {...}'."""
    line = line.strip()
    idx = line.find(EVENT_PREFIX)
    start = line.find("{", idx + len(EVENT_PREFIX)) if idx >= 0 else (0 if line.startswith("{") else -1)
    if start < 0:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(line[start:])
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def _type_errors(e: dict[str, Any], fields: dict[str, type | tuple[type, ...]], required: bool) -> list[str]:
    errs = []
    for key, typ in fields.items():
        if key not in e:
            if required:
                errs.append(f"missing {key}")
        elif not isinstance(e[key], typ) or (typ is int and isinstance(e[key], bool)) or (
                isinstance(typ, tuple) and int in typ and isinstance(e[key], bool)):
            errs.append(f"{key} has type {type(e[key]).__name__}")
    return errs


def _schema2_errors(e: dict[str, Any]) -> list[str]:
    errs = []
    if isinstance(e.get("app"), str) and not APP_ID.match(e["app"]):
        errs.append("app is not an app id")
    rep = e.get("reputation")
    if isinstance(rep, dict):
        score = rep.get("score")
        if set(rep) != {"score", "state"} or not isinstance(score, (int, float)) or isinstance(score, bool) \
                or rep.get("state") not in REPUTATION_STATES:
            errs.append("reputation must be {score, state}")
    ids = e.get("payload_ids")
    if isinstance(ids, list) and (len(ids) > 16 or any(not isinstance(i, str) or not PAYLOAD_ID.match(i) for i in ids)):
        errs.append("payload_ids must be at most 16 fingerprints (8 hex characters)")
    if isinstance(e.get("country"), str) and not COUNTRY.match(e["country"]):
        errs.append("country must be two uppercase letters, T1 or XX")
    sig = e.get("signals")
    if isinstance(sig, list) and (any(s not in SIGNALS for s in sig if isinstance(s, str))
                                  or any(not isinstance(s, str) for s in sig) or len(set(map(str, sig))) != len(sig)):
        errs.append(f"signals must be unique values from {sorted(SIGNALS)}")
    if "would" in e:
        if e.get("mode") != "monitor":
            errs.append("would is only allowed in monitor mode")
        elif e["would"] not in WOULD:
            errs.append(f"would {e['would']!r} unknown")
    if "deception_profile" in e:
        if e.get("action") != "deceive":
            errs.append("deception_profile is only allowed with action deceive")
        elif isinstance(e["deception_profile"], str) and not PROFILE.match(e["deception_profile"]):
            errs.append("deception_profile is not a profile name")
    if isinstance(e.get("cf_ray"), str) and not CF_RAY.match(e["cf_ray"]):
        errs.append("cf_ray must be 1-64 characters of [A-Za-z0-9-]")
    return errs


def validate_event(e: dict[str, Any]) -> list[str]:
    """Schema 1 and 2 are both accepted (waf-event-schema.md compatibility rule)."""
    schema = e.get("schema")
    v2 = schema == 2 and not isinstance(schema, bool)
    if v2:
        errs = _type_errors(e, EVENT_FIELDS_V2, True) + _type_errors(e, EVENT_OPTIONAL_V2, False)
        allowed = set(EVENT_FIELDS_V2) | set(EVENT_OPTIONAL_V2)
        actions, modes = ACTIONS_V2, EVENT_MODES_V2
    else:
        errs = _type_errors(e, EVENT_FIELDS, True)
        allowed = set(EVENT_FIELDS) | {"status"}
        actions, modes = ACTIONS, MODES
        if schema != 1 or isinstance(schema, bool):
            errs.append("unsupported schema")
    if e.get("action") not in actions:
        errs.append(f"action {e.get('action')!r} unknown")
    if e.get("mode") not in modes:
        errs.append(f"mode {e.get('mode')!r} unknown")
    if "?" in str(e.get("path", "")):
        errs.append("path contains a query string (events must not carry query values)")
    for m in e.get("matches") or []:
        if not isinstance(m, dict) or any(not isinstance(m.get(k), t) for k, t in MATCH_FIELDS.items()):
            errs.append("malformed match entry")
            break
    if v2:
        errs += _schema2_errors(e)
    extra = set(e) - allowed
    if extra:
        errs.append(f"unexpected fields {sorted(extra)} (events allow no header or body data)")
    return errs


def format_event(e: dict[str, Any]) -> str:
    matches = e.get("matches") if isinstance(e.get("matches"), list) else []
    rules = ", ".join(f"{m.get('id')}({m.get('category')},{m.get('score')},{m.get('stage')})"
                      for m in matches if isinstance(m, dict))
    extra = ""
    if e.get("schema") == 2:
        rep = e.get("reputation") if isinstance(e.get("reputation"), dict) else {}
        signals = e.get("signals") if isinstance(e.get("signals"), list) else []
        extra = (f" app={e.get('app')} rep={rep.get('state')}/{rep.get('score')} country={e.get('country')}"
                 + (f" would={e.get('would')}" if "would" in e else "")
                 + (f" profile={e.get('deception_profile')}" if "deception_profile" in e else "")
                 + (f" signals={','.join(map(str, signals))}" if signals else ""))
    return redact(
        f"[{e.get('mode')}] {str(e.get('action') or '?').upper()} (recommended {e.get('recommended')}) "
        f"score {e.get('score')}/{e.get('score_total')} {e.get('method')} {e.get('host')}{e.get('path')} "
        f"from {e.get('client_ip')} req={e.get('request_id')} rules={rules or '-'} ruleset={e.get('ruleset_version')}"
        + (" RATELIMITED" if e.get("ratelimited") else "") + extra
    )


# --- commands ---------------------------------------------------------------------------------------

def cmd_rules_validate(a: argparse.Namespace) -> int:
    rep = rules_validate(resolve_input(a.rules))
    emit(rep.render(a.format))
    return 1 if rep.failed(a.fail_on) else 0


def _expect_mismatch(result: dict[str, Any], kind: str) -> str | None:
    if "error" in result:
        return f"engine error: {result['error']}"
    got = sorted(result.get("matched") or [])
    if kind == "benign":
        return f"false positive: {got}" if got else None
    want = sorted(result.get("expect") or [])
    return None if got == want else f"expected {want}, got {got}"


def cmd_score_test(a: argparse.Namespace) -> int:
    rules = resolve_input(a.rules)
    rep = Report("waf score-test", str(rules))
    total = 0
    for fx in a.fixtures or [str(DEFAULT_ATTACKS), str(DEFAULT_BENIGN)]:
        path = resolve_input(fx)
        errs = validate_fixtures(path, rules)
        for e in errs:
            rep.add("fixture-invalid", "high", e, path.name)
        if errs:
            continue
        kind = load_json(path)["kind"]
        out = score(rules, fixtures=path, mode=a.mode)
        for res in out["results"]:
            total += 1
            problem = _expect_mismatch(res, kind)
            if problem:
                rep.add("fixture-mismatch", "high", problem, f"{path.name}:{res['name']}")
            if res.get("skipped"):
                rep.notes.append(f"{res['name']}: rules skipped outside OpenResty: {res['skipped']}")
    rep.data["cases"] = total
    rep.notes.append(f"{total} cases, mode {a.mode}")
    emit(rep.render(a.format))
    return 1 if rep.failed(a.fail_on) else 0


def cmd_fp_report(a: argparse.Namespace) -> int:
    rules = resolve_input(a.rules)
    sources = [resolve_input(s, allow_outside=a.allow_outside) for s in (a.samples or [])] or [DEFAULT_BENIGN]
    per_rule: Counter[str] = Counter()
    cases: dict[str, list[str]] = {}
    flagged: set[str] = set()
    count = 0
    for src in sources:
        for e in validate_fixtures(src):
            raise AieError(e)
        if load_json(src).get("kind") != "benign":
            raise AieError(f"{src.name}: fp-report takes benign fixtures only (kind: benign)")
        for res in score(rules, fixtures=src)["results"]:
            count += 1
            if res.get("matched"):
                flagged.add(f"{src.name}:{res['name']}")
            for rid in res.get("matched") or []:
                per_rule[rid] += 1
                cases.setdefault(rid, []).append(f"{src.name}:{res['name']}")
    rep = Report("waf fp-report", ", ".join(s.name for s in sources))
    for rid, n in per_rule.most_common():
        rep.add("false-positive", "high", f"{rid} matched {n} of {count} legitimate requests", rid,
                f"cases: {', '.join(cases[rid][:10])}")
    rep.data.update({"requests": count, "per_rule": dict(per_rule),
                     "fp_rate": round(len(flagged) / count, 4) if count else 0})
    emit(rep.render(a.format))
    return 1 if rep.failed(a.fail_on) else 0


def cmd_analyze(a: argparse.Namespace) -> int:
    rules = resolve_input(a.rules)
    sample = resolve_input(a.request, allow_outside=a.allow_outside)
    data = load_json(sample)
    errs = validate_request(data.get("request", data) if isinstance(data, dict) else data, sample.name)
    if errs:
        raise AieError("; ".join(errs))
    res = score(rules, request=sample, mode=a.mode)["results"][0]
    if a.format == "json":
        emit(json.dumps(res, indent=2))
    else:
        emit(f"{res['name']}: action {res.get('action')} (recommended {res.get('recommended')}, mode {res.get('mode')})")
        emit(f"  score {res.get('score')} enforceable / {res.get('score_total')} total")
        emit(f"  matched: {', '.join(res.get('matched') or []) or 'none'}")
        if res.get("skipped"):
            emit(f"  skipped (OpenResty-only regex): {', '.join(res['skipped'])}")
    return 0


def cmd_events(a: argparse.Namespace) -> int:
    path = resolve_input(a.file, allow_outside=a.allow_outside)
    rep = Report("waf events", str(path))
    actions: Counter[str] = Counter()
    rules: Counter[str] = Counter()
    clients: Counter[str] = Counter()
    parsed = invalid = 0
    with path.open(encoding="utf-8", errors="replace") as fh:
        for no, line in enumerate(fh, 1):
            if EVENT_PREFIX not in line and not line.lstrip().startswith("{"):
                continue
            e = extract_event(line)
            if e is None:
                invalid += 1
                continue
            errs = validate_event(e)
            if errs:
                invalid += 1
                if invalid <= 20:
                    rep.add("event-invalid", "medium", "; ".join(errs), f"line {no}")
                continue
            parsed += 1
            actions[e["action"]] += 1
            clients[e["client_ip"]] += 1
            for m in e["matches"]:
                rules[m["id"]] += 1
            if a.show and parsed <= a.show:
                rep.notes.append(format_event(e))
    rep.data.update({"events": parsed, "invalid": invalid, "actions": dict(actions),
                     "top_rules": rules.most_common(10), "top_clients": clients.most_common(10)})
    rep.notes.append(f"{parsed} events, {invalid} invalid; actions {dict(actions)}")
    if rules:
        rep.notes.append("top rules: " + ", ".join(f"{r} x{n}" for r, n in rules.most_common(10)))
    emit(rep.render(a.format))
    return 1 if rep.failed(a.fail_on) else 0


def cmd_format_event(a: argparse.Namespace) -> int:
    e = extract_event(a.line) if a.line else extract_event(resolve_input(a.file, allow_outside=a.allow_outside).read_text("utf-8"))
    if e is None:
        raise AieError("no WAF event found in input")
    errs = validate_event(e)
    emit(format_event(e) + (f"\n  schema problems: {'; '.join(errs)}" if errs else ""))
    return 1 if errs else 0


def cmd_fixtures(a: argparse.Namespace) -> int:
    path = resolve_input(a.file)
    rules = resolve_input(a.rules)
    if a.fixtures_cmd == "validate":
        errs = validate_fixtures(path, rules)
        for e in errs:
            emit(f"invalid: {e}")
        emit(f"{path.name}: {'ok' if not errs else str(len(errs)) + ' problem(s)'}")
        return 1 if errs else 0
    data = load_json(path)
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list):
        raise AieError(f"{path.name}: needs kind attack|benign and a cases array")
    if a.fixtures_cmd == "list":
        for c in data["cases"]:
            if not isinstance(c, dict):
                continue
            req = c.get("request") if isinstance(c.get("request"), dict) else {}
            expect = c.get("expect") if isinstance(c.get("expect"), list) else []
            emit(f"{str(c.get('name')):40} {','.join(map(str, expect)) or '-':24} {req.get('method')} {req.get('uri')}")
        return 0
    # add
    request = load_json(resolve_input(a.request))
    if isinstance(request, dict) and isinstance(request.get("request"), dict):
        request = request["request"]
    if not isinstance(request, dict):
        raise AieError("the --request file must hold a JSON object (or {\"request\": {...}})")
    case: dict[str, Any] = {"name": a.name}
    if data.get("kind") == "attack":
        case["expect"] = [e.strip() for e in (a.expect or "").split(",") if e.strip()]
    elif a.expect:
        raise AieError("benign fixtures take no --expect")
    case["request"] = request
    candidate = dict(data, cases=[*data.get("cases", []), case])
    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / path.name
        probe.write_text(json.dumps(candidate), encoding="utf-8")
        errs = validate_fixtures(probe, rules)
    if errs:
        raise AieError("fixture rejected: " + "; ".join(errs))
    write_fixtures(path, candidate)
    emit(f"added {a.name} to {path.name}; run `aie waf score-test` next")
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    from ..cli import add_output_args

    p = sub.add_parser("waf", help="WAF rules, fixtures, scoring tests and events")
    w = p.add_subparsers(dest="waf_cmd", required=True)

    q = w.add_parser("rules-validate", help="validate a ruleset with the engine validator plus FP-risk lint")
    q.add_argument("rules", nargs="?", default=str(DEFAULT_RULES))
    add_output_args(q)
    q.set_defaults(func=cmd_rules_validate)

    q = w.add_parser("score-test", help="run attack and benign fixtures through the engine; fail on mismatches")
    q.add_argument("--rules", default=str(DEFAULT_RULES))
    q.add_argument("--fixtures", action="append", help="fixture file (repeatable; default attacks + benign)")
    q.add_argument("--mode", default="monitor", choices=sorted(MODES))
    add_output_args(q)
    q.set_defaults(func=cmd_score_test)

    q = w.add_parser("fp-report", help="false-positive report over benign fixtures or authorized samples")
    q.add_argument("--rules", default=str(DEFAULT_RULES))
    q.add_argument("--samples", action="append", help="benign fixture-format file (repeatable)")
    q.add_argument("--allow-outside", action="store_true", help="allow sample files outside the repository")
    add_output_args(q)
    q.set_defaults(func=cmd_fp_report)

    q = w.add_parser("analyze", help="run one request sample (JSON) through the engine")
    q.add_argument("request")
    q.add_argument("--rules", default=str(DEFAULT_RULES))
    q.add_argument("--mode", default="monitor", choices=sorted(MODES))
    q.add_argument("--allow-outside", action="store_true")
    q.add_argument("--format", choices=("text", "json"), default="text")
    q.set_defaults(func=cmd_analyze)

    q = w.add_parser("events", help="parse WAF events from an error log or JSON lines; summary and schema check")
    q.add_argument("file")
    q.add_argument("--show", type=int, default=0, help="print the first N events in human form")
    q.add_argument("--allow-outside", action="store_true")
    add_output_args(q)
    q.set_defaults(func=cmd_events)

    q = w.add_parser("format-event", help="human-readable form of one WAF event")
    g = q.add_mutually_exclusive_group(required=True)
    g.add_argument("--line", help="a log line or JSON event")
    g.add_argument("--file", help="file holding one event")
    q.add_argument("--allow-outside", action="store_true")
    q.set_defaults(func=cmd_format_event)

    q = w.add_parser("fixtures", help="list, validate or add payload fixtures")
    fsub = q.add_subparsers(dest="fixtures_cmd", required=True)
    for name in ("list", "validate", "add"):
        r = fsub.add_parser(name)
        r.add_argument("--file", default=str(DEFAULT_ATTACKS), help="fixture file (default attacks.json)")
        r.add_argument("--rules", default=str(DEFAULT_RULES))
        if name == "add":
            r.add_argument("--name", required=True)
            r.add_argument("--request", required=True, help="JSON file with the request object")
            r.add_argument("--expect", help="comma-separated rule ids (attack fixtures)")
        r.set_defaults(func=cmd_fixtures)
