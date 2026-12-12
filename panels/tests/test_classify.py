"""Weakening vs tightening classifier (pure function, INFRA_V2 7.1 / threat model M4)."""

from __future__ import annotations

import copy

import pytest

from panels.waf_panel.classify import NEUTRAL, TIGHTENING, WEAKENING, classify
from panels.waf_panel.configdoc import normalized, validate_doc


def base_doc():
    return normalized({
        "apps": {"schema": 1, "version": "t", "apps": [{
            "id": "hub", "hosts": ["shop.example.com"], "upstream": "hub_shop", "mode": "deceive",
            "public_paths": ["/d/"], "deny_paths": ["/admin"], "never_deceive": ["/d/"],
            "deception_profile": "soft-200", "ratelimit_profile": "cheap-429", "llm": False, "fake_passwd": False,
            "limits": {"rps": 20, "burst": 40, "conn": 30, "body_kb": 64}, "allowlist": [],
        }]},
        "rules": {"schema": 1, "version": "r1", "thresholds": {"challenge": 10, "block": 20}, "rules": [
            {"id": "WAF-1001", "version": 1, "stage": "validated", "category": "sqli", "description": "sql keywords here",
             "targets": ["args"], "operator": "contains_any", "values": ["union select"], "score": 10},
            {"id": "WAF-1002", "version": 1, "stage": "experimental", "category": "xss", "description": "xss vectors here",
             "targets": ["args"], "operator": "contains_any", "values": ["<script"], "score": 10},
        ]},
        "settings": {},
    })


def kinds(before, after):
    return {(c.path, c.kind) for c in classify(before, after).changes}


def edit(fn):
    before = base_doc()
    after = copy.deepcopy(before)
    fn(after)
    return before, after


def app(d):
    return d["apps"]["apps"][0]


def test_base_doc_is_valid():
    assert validate_doc(base_doc()) == []


def test_no_change():
    assert not classify(base_doc(), base_doc()).changed


def test_first_publish_is_weakening():
    assert classify(None, base_doc()).weakening


@pytest.mark.parametrize(("old", "new", "kind"), [
    ("deceive", "monitor", WEAKENING), ("enforce", "deceive", WEAKENING),
    ("monitor", "deceive", TIGHTENING), ("deceive", "enforce", TIGHTENING),
])
def test_mode(old, new, kind):
    before, after = edit(lambda d: None)
    app(before)["mode"], app(after)["mode"] = old, new
    assert kinds(before, after) == {("apps.hub.mode", kind)}


def test_mode_removed_is_weakening():
    before, after = edit(lambda d: app(d).pop("mode"))
    assert classify(before, after).weakening


@pytest.mark.parametrize(("value", "kind"), [(40, WEAKENING), (10, TIGHTENING), (None, WEAKENING)])
def test_limits(value, kind):
    def change(d):
        if value is None:
            app(d)["limits"].pop("rps")
        else:
            app(d)["limits"]["rps"] = value
    before, after = edit(change)
    assert kinds(before, after) == {("apps.hub.limits.rps", kind)}


def test_new_limit_is_tightening():
    before, after = edit(lambda d: None)
    app(before)["limits"].pop("conn")
    assert kinds(before, after) == {("apps.hub.limits.conn", TIGHTENING)}


def test_allowlist_add_weakens_remove_tightens():
    before, after = edit(lambda d: app(d)["allowlist"].append("203.0.113.0/24"))
    assert kinds(before, after) == {("apps.hub.allowlist", WEAKENING)}
    assert kinds(after, before) == {("apps.hub.allowlist", TIGHTENING)}


def test_paths():
    before, after = edit(lambda d: app(d)["deny_paths"].append("/api/v1"))
    assert classify(before, after).changes[0].kind == TIGHTENING
    assert classify(after, before).changes[0].kind == WEAKENING
    before, after = edit(lambda d: app(d)["public_paths"].append("/admin"))
    assert classify(before, after).weakening
    before, after = edit(lambda d: app(d)["never_deceive"].append("/api"))
    assert classify(before, after).weakening


def test_clearing_public_paths_is_weakening():
    # an empty public_paths list lifts the gateway allow-list completely (waf.apps.path_public)
    before, after = edit(lambda d: app(d).update(public_paths=[]))
    result = classify(before, after)
    assert result.weakening
    assert result.changes[0].reason == "app.public_paths.cleared"
    # removing one entry of several still narrows the allow-list: tightening
    before, after = edit(lambda d: app(d)["public_paths"].append("/static/"))
    assert classify(after, before).changes[0].kind == TIGHTENING


def test_unknown_app_field_change_is_weakening():
    before, after = edit(lambda d: app(d).update(upstream="other"))
    assert classify(before, after).weakening
    before, after = edit(lambda d: app(d).update(deception_profile="generic-200"))
    assert classify(before, after).weakening


def test_app_added_or_removed_is_weakening():
    before, after = edit(lambda d: d["apps"]["apps"].append({"id": "shop2", "hosts": ["s.example.net"], "upstream": "s2"}))
    assert classify(before, after).weakening
    assert classify(after, before).weakening


def test_llm_flag():
    before, after = edit(lambda d: app(d).update(llm=True))
    assert kinds(before, after) == {("apps.hub.llm", TIGHTENING)}
    assert kinds(after, before) == {("apps.hub.llm", WEAKENING)}


@pytest.mark.parametrize("key", ["under_attack", "tarpit"])
def test_switches(key):
    on, off = base_doc(), base_doc()
    on["settings"][key], off["settings"][key] = True, False
    assert kinds(off, on) == {(f"settings.{key}", TIGHTENING)}
    assert kinds(on, off) == {(f"settings.{key}", WEAKENING)}


def test_ip_allow_and_clear():
    before, after = edit(lambda d: d["settings"]["ip_allow"].append("198.51.100.7/32"))
    assert classify(before, after).weakening
    before, after = edit(lambda d: d["settings"]["ip_clear"].append({"ip": "198.51.100.7", "at": 1}))
    cls = classify(before, after)
    assert not cls.weakening and cls.changes[0].kind == NEUTRAL


def test_global_ratelimit():
    a, b = base_doc(), base_doc()
    b["settings"]["global_ratelimit"] = {"limit": 100, "window": 10}
    assert kinds(a, b) == {("settings.global_ratelimit", TIGHTENING)}
    assert kinds(b, a) == {("settings.global_ratelimit", WEAKENING)}
    c = base_doc()
    c["settings"]["global_ratelimit"] = {"limit": 100, "window": 5}  # higher rate
    assert kinds(b, c) == {("settings.global_ratelimit", WEAKENING)}
    assert kinds(c, b) == {("settings.global_ratelimit", TIGHTENING)}


def test_payload_ttl():
    a, b = base_doc(), base_doc()
    b["settings"]["payload_ttl"] = 86400
    assert kinds(a, b) == {("settings.payload_ttl", TIGHTENING)}
    assert kinds(b, a) == {("settings.payload_ttl", WEAKENING)}


def rule(d, rid):
    return next(r for r in d["rules"]["rules"] if r["id"] == rid)


def test_rule_stage_changes():
    before, after = edit(lambda d: rule(d, "WAF-1001").update(stage="disabled"))
    assert kinds(before, after) == {("rules.WAF-1001.stage", WEAKENING)}
    before, after = edit(lambda d: rule(d, "WAF-1001").update(stage="experimental"))
    assert classify(before, after).weakening
    before, after = edit(lambda d: rule(d, "WAF-1002").update(stage="validated", reviewed_by="owner"))
    assert kinds(before, after) == {("rules.WAF-1002.stage", TIGHTENING), ("rules.WAF-1002.reviewed_by", NEUTRAL)}
    before, after = edit(lambda d: rule(d, "WAF-1002").update(stage="disabled"))
    assert kinds(before, after) == {("rules.WAF-1002.stage", NEUTRAL)}  # experimental never acted


def test_rule_content_changes():
    before, after = edit(lambda d: rule(d, "WAF-1001").update(values=["union all select"]))
    assert classify(before, after).weakening
    before, after = edit(lambda d: rule(d, "WAF-1002").update(values=["<svg"]))
    assert not classify(before, after).weakening
    before, after = edit(lambda d: rule(d, "WAF-1001").update(score=5))
    assert classify(before, after).weakening
    before, after = edit(lambda d: rule(d, "WAF-1001").update(score=15))
    assert not classify(before, after).weakening
    before, after = edit(lambda d: rule(d, "WAF-1001").update(description="a better description"))
    assert not classify(before, after).weakening


def test_rule_added_removed():
    new = {"id": "WAF-1003", "version": 1, "stage": "experimental", "category": "rce", "description": "a new rce rule",
           "targets": ["args"], "operator": "contains", "value": "$(", "score": 5}
    before, after = edit(lambda d: d["rules"]["rules"].append(new))
    assert not classify(before, after).weakening
    before, after = edit(lambda d: d["rules"]["rules"].pop(0))
    assert classify(before, after).weakening


def test_thresholds_and_ruleset_replacement():
    before, after = edit(lambda d: d["rules"]["thresholds"].update(block=30))
    assert classify(before, after).weakening
    before, after = edit(lambda d: d["rules"]["thresholds"].update(challenge=5))
    assert not classify(before, after).weakening
    before, after = edit(lambda d: d.update(rules=None))
    assert classify(before, after).weakening


def test_mixed_change_is_weakening_if_any_part_weakens():
    def change(d):
        app(d)["limits"]["rps"] = 5
        d["settings"]["tarpit"] = False
    before, after = edit(change)
    assert classify(before, after).weakening


def test_validation_floors_and_d8():
    d = base_doc()
    app(d)["fake_passwd"] = True
    assert any("D8" in e for e in validate_doc(d))
    for bad in ("10.0.0.0/8", "192.168.1.5", "203.0.0.0/16", "2001:db8::/32", "10.66.0.10", "not-an-ip"):
        d = base_doc()
        d["settings"]["ip_allow"] = [bad]
        assert validate_doc(d), bad
    d = base_doc()
    d["settings"]["ip_allow"] = ["203.0.113.7/32", "2001:db8:1::/48"]
    assert validate_doc(d) == []
    d = base_doc()
    d["settings"]["surprise"] = 1
    assert validate_doc(d)


# planes (ADR-018) ------------------------------------------------------------------------------------
def test_plane_is_validated():
    _, after = edit(lambda d: app(d).update(plane="management"))
    assert validate_doc(after) == []
    _, bad = edit(lambda d: app(d).update(plane="admin"))
    assert any("plane must be public or management" in e for e in validate_doc(bad))


def test_plane_change_is_weakening_both_ways():
    # management -> public would put an admin UI on the public gateway; public -> management takes an app
    # off it. Both stay owner + step-up decisions (deny by default).
    before, after = edit(lambda d: app(d).update(plane="management"))
    assert kinds(before, after) == {("apps.hub.plane", WEAKENING)}
    assert kinds(after, before) == {("apps.hub.plane", WEAKENING)}
