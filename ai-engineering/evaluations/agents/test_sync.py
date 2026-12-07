"""Update scenario on a temporary copy: drift detection, regeneration, stale removal, protection of
hand-written and hand-edited files."""

from __future__ import annotations

import json
import shutil

import pytest
from aie.adapters import sync
from aie.canonical import load_system
from conftest import AIE_ROOT


@pytest.fixture()
def sandbox(tmp_path):
    canonical = tmp_path / "canonical"
    shutil.copytree(AIE_ROOT / "canonical", canonical)
    root = tmp_path / "repo"
    root.mkdir()
    manifest = tmp_path / "manifest.json"
    unmanaged = root / ".claude/skills/design/SKILL.md"
    unmanaged.parent.mkdir(parents=True)
    unmanaged.write_text("hand-written design skill\n", encoding="utf-8")

    def run(**kw):
        return sync(root=root, manifest=manifest, system=load_system(canonical), **kw)

    return canonical, root, manifest, unmanaged, run


def test_repository_has_no_drift():
    res = sync(check=True)
    assert not res.drift and not res.refused, (res.drift, res.refused)


def test_full_update_cycle(sandbox):
    canonical, root, manifest, unmanaged, run = sandbox

    first = run()
    assert first.written and not first.refused and not first.removed
    assert not run(check=True).drift

    # 1. A canonical change shows up as drift on exactly the two adapter files, then regenerates.
    agent_file = canonical / "agents/lua-engineer.md"
    agent_file.write_text(agent_file.read_text(encoding="utf-8").replace(
        "## Responsibility", "## Responsibility\nEVAL-MARKER line.", 1), encoding="utf-8")
    check = run(check=True)
    assert sorted(check.drift) == [".claude/agents/lua-engineer.md", ".codex/agents/lua-engineer.toml"]
    upd = run()
    assert sorted(upd.written) == sorted(check.drift)
    assert "EVAL-MARKER" in (root / ".codex/agents/lua-engineer.toml").read_text(encoding="utf-8")

    # 2. Removing a canonical skill removes its generated files (stale cleanup) and nothing else.
    group = canonical / "skills/g-qa.yaml"
    text = group.read_text(encoding="utf-8")
    start = text.index("  - name: load-testing")
    end = text.index("  - name: latency-analysis")
    group.write_text(text[:start] + text[end:], encoding="utf-8")
    for ref in [*canonical.glob("skills/*.yaml"), *canonical.glob("workflows/*.yaml"), *canonical.glob("agents/*.md")]:
        ref.write_text(ref.read_text(encoding="utf-8").replace("[load-testing, ", "[").replace(", load-testing", ""),
                       encoding="utf-8")
    assert not load_system(canonical).errors
    rem = run()
    assert sorted(rem.removed) == [".agents/skills/load-testing/SKILL.md", ".claude/skills/load-testing/SKILL.md"]
    assert not (root / ".claude/skills/load-testing").exists()

    # 3. The unmanaged skill was never touched and is not in the manifest.
    assert unmanaged.read_text(encoding="utf-8") == "hand-written design skill\n"
    assert ".claude/skills/design/SKILL.md" not in json.loads(manifest.read_text())["files"]


def test_hand_written_file_with_generated_name_is_refused(sandbox):
    _, root, manifest, _, run = sandbox
    target = root / ".claude/agents/lua-engineer.md"
    target.parent.mkdir(parents=True)
    target.write_text("my own agent\n", encoding="utf-8")
    res = run()
    assert ".claude/agents/lua-engineer.md" in res.refused
    assert target.read_text(encoding="utf-8") == "my own agent\n"
    assert ".claude/agents/lua-engineer.md" not in json.loads(manifest.read_text())["files"]
    adopted = run(adopt=True)
    assert ".claude/agents/lua-engineer.md" in adopted.written


def test_hand_edited_managed_file_is_not_overwritten(sandbox):
    _, root, manifest, _, run = sandbox
    run()
    target = root / ".codex/agents/waf-architect.toml"
    target.write_text(target.read_text(encoding="utf-8") + "# local edit\n", encoding="utf-8")
    assert ".codex/agents/waf-architect.toml" in run(check=True).refused
    res = run()
    assert ".codex/agents/waf-architect.toml" in res.refused
    assert target.read_text(encoding="utf-8").endswith("# local edit\n")
    assert ".codex/agents/waf-architect.toml" in json.loads(manifest.read_text())["files"]


def test_invalid_canonical_source_is_rejected(sandbox):
    canonical, _, _, _, _ = sandbox
    bad = canonical / "agents/waf-architect.md"
    bad.write_text(bad.read_text(encoding="utf-8").replace("skills: [", "skills: [no-such-skill, "), encoding="utf-8")
    errors = load_system(canonical).errors
    assert any("no-such-skill" in e for e in errors)


def test_adopt_does_not_override_hand_edits_but_force_does(sandbox):
    _, root, manifest, _, run = sandbox
    run()
    target = root / ".codex/agents/waf-architect.toml"
    target.write_text(target.read_text(encoding="utf-8") + "# local edit\n", encoding="utf-8")
    assert ".codex/agents/waf-architect.toml" in run(adopt=True).refused
    assert target.read_text(encoding="utf-8").endswith("# local edit\n")
    forced = run(force=True)
    assert ".codex/agents/waf-architect.toml" in forced.written
    assert not target.read_text(encoding="utf-8").endswith("# local edit\n")
    assert not run(check=True).drift


def test_stale_hand_edited_file_is_kept_unless_forced(sandbox):
    canonical, root, _, _, run = sandbox
    run()
    stale = root / ".claude/skills/load-testing/SKILL.md"
    stale.write_text(stale.read_text(encoding="utf-8") + "local note\n", encoding="utf-8")
    group = canonical / "skills/g-qa.yaml"
    text = group.read_text(encoding="utf-8")
    group.write_text(text[:text.index("  - name: load-testing")] + text[text.index("  - name: latency-analysis"):],
                     encoding="utf-8")
    for ref in [*canonical.glob("skills/*.yaml"), *canonical.glob("workflows/*.yaml"), *canonical.glob("agents/*.md")]:
        ref.write_text(ref.read_text(encoding="utf-8").replace("[load-testing, ", "[").replace(", load-testing", ""),
                       encoding="utf-8")
    assert not load_system(canonical).errors
    res = run()
    assert ".claude/skills/load-testing/SKILL.md" in res.refused and stale.exists()
    assert ".agents/skills/load-testing/SKILL.md" in res.removed
    assert ".claude/skills/load-testing/SKILL.md" in run(force=True).removed and not stale.exists()


@pytest.mark.parametrize("value", ["yes", "no", "on", "null", "~", "1.0", "0x10", "2026-01-01", "a: b", "#x",
                                   "- item", "[x]", "{x}", "*ref", "&a", "!tag", "@x", "`x`", "%x", "plain text",
                                   "trailing ", "multi\nline", "quote's \"both\"", ""])
def test_yaml_scalar_round_trips(value):
    import yaml
    from aie.adapters import yaml_scalar
    assert yaml.safe_load(f"k: {yaml_scalar(value)}\n")["k"] == value
