"""Native adapters: render the canonical system into Claude Code and Codex locations.

Claude Code: ``.claude/agents/<name>.md`` (YAML frontmatter) and ``.claude/skills/<name>/SKILL.md``.
Codex:       ``.codex/agents/<name>.toml`` and ``.agents/skills/<name>/SKILL.md``.

``sync`` writes the files and records them in ``ai-engineering/adapters/manifest.json``. Without flags it
only overwrites or removes files the manifest owns and that were not edited by hand since the last sync;
``--adopt`` takes over unowned files, ``--force`` overrides hand edits. Hand-made skills stay untouched.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .canonical import Agent, Skill, System, load_system, resolve_placeholders
from .common import AIE_ROOT, REPO_ROOT, AieError

MANIFEST = AIE_ROOT / "adapters" / "manifest.json"
TARGETS = ("claude", "codex")
GENERATED_NOTE = "Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file."

AGENT_DIR = {"claude": Path(".claude/agents"), "codex": Path(".codex/agents")}
SKILL_DIR = {"claude": Path(".claude/skills"), "codex": Path(".agents/skills")}

_PLAIN_UNSAFE = re.compile(r"(: |\s#|^[\s\-?:,\[\]{}#&*!|>'\"%@`]|\s$)")


def yaml_scalar(value: str) -> str:
    """Plain YAML scalar only when it provably reads back as the same string; otherwise double-quoted
    (JSON is valid YAML). Guards against `on`, dates, trailing `:` and newlines breaking frontmatter."""
    import yaml

    if value and "\n" not in value and not _PLAIN_UNSAFE.search(value):
        try:
            if yaml.safe_load(f"k: {value}") == {"k": value}:
                return value
        except yaml.YAMLError:
            pass
    return json.dumps(value, ensure_ascii=False)


def toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _delegation(target: str, agent: str) -> str:
    if target == "claude":
        return f"delegate to the `{agent}` subagent (Agent tool)"
    return f"spawn the `{agent}` agent"


def agent_instructions(agent: Agent, system: System, target: str) -> str:
    parts: list[str] = []
    if agent.domain == "waf-infra" and agent.preamble:
        parts.append(system.prompts["waf-infra"])
    parts.append(agent.body)
    if agent.scope:
        parts.append("## Files you may change\n" + "\n".join(f"- `{p}`" for p in agent.scope)
                     + "\nAnything else: stop and report what you would change and why.")
    if agent.skills:
        where = ".claude/skills" if target == "claude" else ".agents/skills"
        lead = ("These skills are preloaded; follow them:" if target == "claude"
                else "Before working, read and follow these skills:")
        parts.append("## Skills\n" + lead + "\n" + "\n".join(f"- `{s}` ({where}/{s}/SKILL.md)" for s in agent.skills))
    return resolve_placeholders("\n\n".join(p.strip("\n") for p in parts), system, target)


def render_claude_agent(agent: Agent, system: System) -> str:
    lines = ["---", f"name: {agent.name}", f"description: {yaml_scalar(agent.description)}",
             f"tools: {', '.join(agent.tools)}"]
    if agent.skills:
        lines.append("skills:")
        lines.extend(f"  - {s}" for s in agent.skills)
    if agent.color:
        lines.append(f"color: {agent.color}")
    lines += ["---", f"<!-- {GENERATED_NOTE} -->", agent_instructions(agent, system, "claude")]
    return "\n".join(lines) + "\n"


def render_codex_agent(agent: Agent, system: System) -> str:
    body = agent_instructions(agent, system, "codex")
    if "'''" in body:
        raise AieError(f"agent {agent.name}: rendered instructions contain ''' and cannot be a TOML literal")
    lines = [f"# {GENERATED_NOTE}", f"name = {toml_string(agent.name)}", f"description = {toml_string(agent.description)}"]
    # read-only reviewers and the orchestrator (plans and delegates, never edits) get a read-only sandbox
    sandbox = agent.sandbox_mode or ("read-only" if agent.access in ("read-only", "orchestrator") else None)
    if sandbox:
        lines.append(f"sandbox_mode = {toml_string(sandbox)}")
    if agent.reasoning_effort:
        lines.append(f"model_reasoning_effort = {toml_string(agent.reasoning_effort)}")
    lines.append(f"developer_instructions = '''\n{body}'''")
    return "\n".join(lines) + "\n"


def _items(values: list, numbered: bool = False, check: bool = False) -> str:
    out = []
    for i, v in enumerate(values, 1):
        text = str(v).strip()
        prefix = f"{i}." if numbered else ("- [ ]" if check else "-")
        first, *rest = text.splitlines()
        out.append(f"{prefix} {first}")
        out.extend(f"   {line}" if line.strip() else "" for line in rest)
    return "\n".join(out)


SECTION_TITLES = [
    ("when", "When to use", {}), ("tools", "Required tools", {}), ("procedure", "Procedure", {"numbered": True}),
    ("practices", "Best practices", {}), ("limits", "Limits and boundaries", {}),
    ("checklist", "Checklist", {"check": True}), ("done_when", "Done when", {}),
]


def _skill_frontmatter(skill: Skill) -> str:
    return f"---\nname: {skill.name}\ndescription: {yaml_scalar(skill.description)}\n---\n<!-- {GENERATED_NOTE} -->\n"


def render_skill(skill: Skill, system: System, target: str) -> str:
    head = _skill_frontmatter(skill)
    if skill.raw_body is not None:
        return head + resolve_placeholders(skill.raw_body, system, target) + "\n"
    out = [f"# {skill.title}", "", skill.description]
    if skill.kind == "workflow":
        wf = skill.workflow
        out += ["", "## Agents", "\n".join(f"- `{a}`: {_delegation(target, a)}" for a in wf["agents"])]
        steps = []
        for i, step in enumerate(wf["steps"], 1):
            who = f"**{step['agent']}**: " if step.get("agent") else ""
            extra = f" Skills: {', '.join(f'`{s}`' for s in step['skills'])}." if step.get("skills") else ""
            steps.append(f"{i}. {who}{str(step['do']).strip()}{extra}")
        out += ["", "## Steps", "\n".join(steps)]
        out += ["", "## Gates (stop and ask the owner)", _items(wf["gates"])]
        out += ["", "## Verification", _items(wf["verify"], check=True)]
        out += ["", "## Report", _items(wf["report"])]
    else:
        for key, title, opts in SECTION_TITLES:
            out += ["", f"## {title}", _items(skill.sections[key], **opts)]
        out += ["", "## Examples"]
        for ex in skill.sections["examples"]:
            out += ["", str(ex).strip()]
    if skill.related:
        out += ["", "## Related skills", ", ".join(f"`{r}`" for r in skill.related)]
    return head + resolve_placeholders("\n".join(out), system, target) + "\n"


def render_all(system: System) -> dict[str, str]:
    """Map of repository-relative path -> file content for both targets."""
    if system.errors:
        raise AieError("canonical system is invalid:\n  " + "\n  ".join(system.errors))
    files: dict[str, str] = {}
    for agent in system.agents.values():
        files[str(AGENT_DIR["claude"] / f"{agent.name}.md")] = render_claude_agent(agent, system)
        files[str(AGENT_DIR["codex"] / f"{agent.name}.toml")] = render_codex_agent(agent, system)
    for skill in system.skills.values():
        for target in TARGETS:
            files[str(SKILL_DIR[target] / skill.name / "SKILL.md")] = render_skill(skill, system, target)
    return files


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def read_manifest(path: Path = MANIFEST) -> dict[str, str]:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return dict(data.get("files", {}))


@dataclass
class SyncResult:
    written: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    drift: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)


def sync(*, check: bool = False, adopt: bool = False, force: bool = False, root: Path | None = None,
         manifest: Path | None = None, system: System | None = None) -> SyncResult:
    """Render and write (or with ``check`` only compare) every adapter file.

    Safety rules: a file the manifest does not own is never overwritten; a managed file whose content
    no longer matches the hash recorded at the last sync (hand-edited since) is neither overwritten nor
    removed. Both are reported as ``refused``. ``adopt`` takes over files the manifest does not own yet
    (writes only, first migration); ``force`` also overwrites or removes hand-edited managed files.
    """
    root = root or REPO_ROOT
    manifest = manifest or MANIFEST
    system = system or load_system()
    files = render_all(system)
    old = read_manifest(manifest)
    res = SyncResult()
    owned: dict[str, str] = {}
    for rel, content in sorted(files.items()):
        path = root / rel
        current = path.read_bytes().decode("utf-8", "replace") if path.exists() else None
        if current == content:
            res.unchanged.append(rel)
            owned[rel] = _sha(content)
            continue
        unowned = current is not None and rel not in old
        edited = current is not None and rel in old and _sha(current) != old[rel]
        if (unowned and not adopt) or (edited and not force):
            res.refused.append(rel)
            if rel in old:
                owned[rel] = old[rel]
            continue
        if check:
            res.drift.append(rel)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        res.written.append(rel)
        owned[rel] = _sha(content)
    for rel in sorted(set(old) - set(files)):
        path = root / rel
        if not path.exists():
            continue
        if _sha(path.read_bytes().decode("utf-8", "replace")) != old[rel] and not force:
            res.refused.append(rel)
            owned[rel] = old[rel]
            continue
        if check:
            res.drift.append(rel)
            continue
        path.unlink()
        res.removed.append(rel)
        if path.parent.name != "agents" and path.parent.exists() and not any(path.parent.iterdir()):
            path.parent.rmdir()
    if not check:
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps({"note": GENERATED_NOTE, "files": dict(sorted(owned.items()))}, indent=2) + "\n",
                            encoding="utf-8")
    return res
