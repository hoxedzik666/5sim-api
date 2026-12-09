"""Weakening vs tightening classification of a config change (pure; INFRA_V2 7.1, threat model M4).

`classify(before, after)` compares two config documents and returns every change with a kind:

- `weakening`  protection goes down: needs the owner role and a fresh step-up;
- `tightening` protection goes up: an operator may make it;
- `neutral`    no protection effect (descriptions, experimental-only rule edits, clearing an IP's
               reputation, which INFRA_V2 7.1 lets an operator do).

Deny by default: a change the classifier does not recognise is `weakening`. `before=None` (nothing
published yet: the gateway runs on its image files) makes the whole document one weakening change.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from panels.waf_panel.configdoc import MODE_RANK, SETTINGS_DEFAULTS

WEAKENING, TIGHTENING, NEUTRAL = "weakening", "tightening", "neutral"
STAGE_RANK = {"disabled": 0, "experimental": 1, "validated": 2}
_RULE_NEUTRAL_FIELDS = {"description", "tags", "reviewed_by", "version"}


@dataclass(frozen=True)
class Change:
    path: str
    kind: str
    old: Any
    new: Any
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Classification:
    changes: tuple[Change, ...]

    @property
    def weakening(self) -> bool:
        return any(c.kind == WEAKENING for c in self.changes)

    @property
    def changed(self) -> bool:
        return bool(self.changes)

    def as_list(self) -> list[dict[str, Any]]:
        return [c.as_dict() for c in self.changes]


def _list_diff(out: list[Change], path: str, old: Any, new: Any, added_kind: str, removed_kind: str, reason: str) -> None:
    old_l, new_l = list(old or []), list(new or [])
    added = [x for x in new_l if x not in old_l]
    removed = [x for x in old_l if x not in new_l]
    if added:
        out.append(Change(path, added_kind, None, added, f"{reason}.added"))
    if removed:
        out.append(Change(path, removed_kind, removed, None, f"{reason}.removed"))


def _number_diff(out: list[Change], path: str, old: Any, new: Any, higher_is_weaker: bool, reason: str) -> None:
    if old == new:
        return
    if old is None or new is None:
        # A limit that disappears is unlimited (weaker); one that appears is a new bound (tighter).
        kind = TIGHTENING if old is None else WEAKENING
        if not higher_is_weaker:
            kind = WEAKENING
    elif not isinstance(old, (int, float)) or not isinstance(new, (int, float)):
        kind = WEAKENING
    else:
        weaker = new > old if higher_is_weaker else new < old
        kind = WEAKENING if weaker else TIGHTENING
    out.append(Change(path, kind, old, new, reason))


def _apps(out: list[Change], before: dict[str, Any], after: dict[str, Any]) -> None:
    def by_id(reg: Any) -> dict[str, dict[str, Any]]:
        return {a["id"]: a for a in (reg or {}).get("apps", []) if isinstance(a, dict) and "id" in a}

    old_apps, new_apps = by_id(before.get("apps")), by_id(after.get("apps"))
    for app_id in sorted(set(old_apps) | set(new_apps)):
        p = f"apps.{app_id}"
        if app_id not in old_apps:
            out.append(Change(p, WEAKENING, None, new_apps[app_id], "app.added"))  # new routed surface
            continue
        if app_id not in new_apps:
            out.append(Change(p, WEAKENING, old_apps[app_id], None, "app.removed"))
            continue
        a, b = old_apps[app_id], new_apps[app_id]
        for key in sorted(set(a) | set(b)):
            va, vb = a.get(key), b.get(key)
            if va == vb:
                continue
            kp = f"{p}.{key}"
            if key == "mode":
                if va in MODE_RANK and vb in MODE_RANK:
                    kind = WEAKENING if MODE_RANK[vb] < MODE_RANK[va] else TIGHTENING
                else:
                    kind = WEAKENING  # absent mode = global WAF_MODE: unknown strength
                out.append(Change(kp, kind, va, vb, "app.mode"))
            elif key == "hosts":
                _list_diff(out, kp, va, vb, WEAKENING, TIGHTENING, "app.hosts")
            elif key == "public_paths":
                if va and not vb:
                    # An empty list lifts the allow-list completely (waf.apps.path_public): weakening.
                    out.append(Change(kp, WEAKENING, va, vb, "app.public_paths.cleared"))
                else:
                    _list_diff(out, kp, va, vb, WEAKENING, TIGHTENING, "app.public_paths")
            elif key == "deny_paths":
                _list_diff(out, kp, va, vb, TIGHTENING, WEAKENING, "app.deny_paths")
            elif key == "never_deceive":
                _list_diff(out, kp, va, vb, WEAKENING, TIGHTENING, "app.never_deceive")
            elif key == "allowlist":
                _list_diff(out, kp, va, vb, WEAKENING, TIGHTENING, "app.allowlist")
            elif key == "llm":
                out.append(Change(kp, TIGHTENING if vb is True else WEAKENING, va, vb, "app.llm"))
            elif key == "limits":
                la, lb = va or {}, vb or {}
                for lk in sorted(set(la) | set(lb)):
                    _number_diff(out, f"{kp}.{lk}", la.get(lk), lb.get(lk), True, "app.limit")
            else:  # upstream, profiles, fake_passwd, anything new
                out.append(Change(kp, WEAKENING, va, vb, f"app.{key}"))


def _settings(out: list[Change], before: dict[str, Any], after: dict[str, Any]) -> None:
    sa_ = {**SETTINGS_DEFAULTS, **(before.get("settings") or {})}
    sb = {**SETTINGS_DEFAULTS, **(after.get("settings") or {})}
    for key in sorted(set(sa_) | set(sb)):
        va, vb = sa_.get(key), sb.get(key)
        if va == vb:
            continue
        p = f"settings.{key}"
        if key in ("under_attack", "tarpit"):
            out.append(Change(p, TIGHTENING if vb is True else WEAKENING, va, vb, f"settings.{key}"))
        elif key == "ip_allow":
            _list_diff(out, p, va, vb, WEAKENING, TIGHTENING, "settings.ip_allow")
        elif key == "ip_clear":
            _list_diff(out, p, va, vb, NEUTRAL, NEUTRAL, "settings.ip_clear")
        elif key == "payload_ttl":
            _number_diff(out, p, va, vb, True, "settings.payload_ttl")
        elif key == "global_ratelimit":
            if va is None:
                out.append(Change(p, TIGHTENING, va, vb, "settings.global_ratelimit"))
            elif vb is None:
                out.append(Change(p, WEAKENING, va, vb, "settings.global_ratelimit"))
            else:
                try:
                    ra, rb = va["limit"] / va["window"], vb["limit"] / vb["window"]
                except (KeyError, TypeError, ZeroDivisionError):
                    ra, rb = 0.0, 1.0
                out.append(Change(p, TIGHTENING if rb < ra else WEAKENING, va, vb, "settings.global_ratelimit"))
        else:
            out.append(Change(p, WEAKENING, va, vb, f"settings.{key}"))


def _rules(out: list[Change], before: dict[str, Any], after: dict[str, Any]) -> None:
    ra, rb = before.get("rules"), after.get("rules")
    if ra == rb:
        return
    if ra is None or rb is None:
        out.append(Change("rules", WEAKENING, "image" if ra is None else "panel",
                          "image" if rb is None else "panel", "ruleset.replaced"))
        return
    tha, thb = ra.get("thresholds") or {}, rb.get("thresholds") or {}
    for key in sorted(set(tha) | set(thb)):
        _number_diff(out, f"rules.thresholds.{key}", tha.get(key), thb.get(key), True, "ruleset.threshold")
    ca, cb = ra.get("category_caps") or {}, rb.get("category_caps") or {}
    for key in sorted(set(ca) | set(cb)):
        _number_diff(out, f"rules.category_caps.{key}", ca.get(key), cb.get(key), False, "ruleset.category_cap")
    if ra.get("behavior") != rb.get("behavior"):
        out.append(Change("rules.behavior", WEAKENING, ra.get("behavior"), rb.get("behavior"), "ruleset.behavior"))
    for key in sorted((set(ra) | set(rb)) - {"thresholds", "category_caps", "behavior", "rules", "version", "schema"}):
        if ra.get(key) != rb.get(key):
            out.append(Change(f"rules.{key}", WEAKENING, ra.get(key), rb.get(key), "ruleset.field"))

    def by_id(rs: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return {r["id"]: r for r in rs.get("rules", []) if isinstance(r, dict) and "id" in r}

    old_r, new_r = by_id(ra), by_id(rb)
    for rid in sorted(set(old_r) | set(new_r)):
        p = f"rules.{rid}"
        if rid not in old_r:
            kind = TIGHTENING if new_r[rid].get("stage") == "validated" else NEUTRAL
            out.append(Change(p, kind, None, new_r[rid].get("stage"), "rule.added"))
            continue
        if rid not in new_r:
            kind = WEAKENING if old_r[rid].get("stage") == "validated" else NEUTRAL
            out.append(Change(p, kind, old_r[rid].get("stage"), None, "rule.removed"))
            continue
        a, b = old_r[rid], new_r[rid]
        sa_, sb = a.get("stage"), b.get("stage")
        effective = "validated" in (sa_, sb)  # experimental/disabled rules never change an action
        if sa_ != sb:
            ka, kb = STAGE_RANK.get(str(sa_), -1), STAGE_RANK.get(str(sb), -1)
            if not effective:
                kind = NEUTRAL
            elif ka < 0 or kb < 0:
                kind = WEAKENING
            else:
                kind = TIGHTENING if kb > ka else WEAKENING
            out.append(Change(f"{p}.stage", kind, sa_, sb, "rule.stage"))
        for key in sorted((set(a) | set(b)) - {"stage", "id"}):
            va, vb = a.get(key), b.get(key)
            if va == vb:
                continue
            if key in _RULE_NEUTRAL_FIELDS or not effective:
                kind = NEUTRAL
            elif key == "score" and isinstance(va, (int, float)) and isinstance(vb, (int, float)):
                kind = TIGHTENING if vb > va else WEAKENING
            else:
                kind = WEAKENING  # values, operator, targets, transforms of an effective rule
            out.append(Change(f"{p}.{key}", kind, va, vb, f"rule.{key}"))


def classify(before: dict[str, Any] | None, after: dict[str, Any]) -> Classification:
    if before is None:
        return Classification((Change("config", WEAKENING, None, "panel", "config.first_publish"),))
    out: list[Change] = []
    _apps(out, before, after)
    _settings(out, before, after)
    _rules(out, before, after)
    return Classification(tuple(out))
