"""Load and validate the canonical agent system in ``ai-engineering/canonical/``.

The canonical source is the only place agents, skills, workflows and shared prompts are edited.
``aie sync`` renders it into the native Claude Code and Codex locations (see ``aie.adapters``).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .common import AIE_ROOT, AieError, load_yaml, read_text

CANONICAL = AIE_ROOT / "canonical"

NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n(.*)$", re.S)
PLACEHOLDER_RE = re.compile(r"\{\{\s*(policy|prompt):([a-z0-9-]+)\s*\}\}")

DOMAINS = ("delivery-hub", "waf-infra")
ACCESS = ("read-only", "write", "orchestrator")
CLAUDE_TOOLS = {"Read", "Grep", "Glob", "Bash", "Edit", "Write", "Agent", "WebFetch", "WebSearch"}
WRITE_TOOLS = {"Edit", "Write"}
REASONING = ("low", "medium", "high", "xhigh")
COLORS = ("red", "blue", "green", "yellow", "purple", "orange", "pink", "cyan")
# Common denominator of Claude Code (1,536 chars incl. when_to_use) and the Agent Skills spec (1,024).
MAX_SKILL_DESCRIPTION = 1024
MAX_NAME = 64

SKILL_SECTIONS = ("when", "tools", "procedure", "practices", "limits", "checklist", "done_when", "examples")
WORKFLOW_KEYS = ("agents", "steps", "gates", "verify", "report")


def _parse_frontmatter(path: Path) -> tuple[dict[str, Any], str]:
    text = read_text(path)
    m = FRONTMATTER_RE.match(text)
    if not m:
        raise AieError(f"{path}: missing YAML frontmatter between '---' lines")
    import yaml

    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError as exc:
        raise AieError(f"{path}: invalid frontmatter: {exc}") from exc
    if not isinstance(meta, dict):
        raise AieError(f"{path}: frontmatter must be a mapping")
    return meta, m.group(2)


@dataclass
class Agent:
    name: str
    description: str
    domain: str
    access: str
    tools: list[str]
    body: str
    source: Path
    skills: list[str] = field(default_factory=list)
    scope: list[str] = field(default_factory=list)
    preamble: bool = True
    color: str | None = None
    reasoning_effort: str | None = None
    sandbox_mode: str | None = None


@dataclass
class Skill:
    name: str
    description: str
    group: str
    source: Path
    title: str = ""
    sections: dict[str, Any] = field(default_factory=dict)
    related: list[str] = field(default_factory=list)
    raw_body: str | None = None  # hand-written body (delivery-hub process skills)
    kind: str = "skill"  # skill | workflow
    workflow: dict[str, Any] = field(default_factory=dict)


@dataclass
class Variant:
    id: str
    status: str
    claude: str
    codex: str
    note: str = ""


@dataclass
class System:
    agents: dict[str, Agent]
    skills: dict[str, Skill]
    variants: dict[str, Variant]
    prompts: dict[str, str]
    errors: list[str] = field(default_factory=list)


def _str_list(value: Any, where: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise AieError(f"{where}: expected a list of non-empty strings")
    return [v.strip() for v in value]


def load_agent(path: Path) -> Agent:
    meta, body = _parse_frontmatter(path)
    where = str(path.relative_to(CANONICAL.parent)) if CANONICAL.parent in path.parents else str(path)
    for key in ("name", "description", "domain", "access", "tools"):
        if key not in meta:
            raise AieError(f"{where}: missing required key '{key}'")
    codex = meta.get("codex") or {}
    if not isinstance(codex, dict):
        raise AieError(f"{where}: 'codex' must be a mapping")
    return Agent(
        name=str(meta["name"]), description=" ".join(str(meta["description"]).split()), domain=str(meta["domain"]),
        access=str(meta["access"]), tools=_str_list(meta["tools"], f"{where}: tools"), body=body.strip("\n"),
        source=path, skills=_str_list(meta.get("skills"), f"{where}: skills"),
        scope=_str_list(meta.get("scope"), f"{where}: scope"), preamble=bool(meta.get("preamble", True)),
        color=meta.get("color"), reasoning_effort=codex.get("reasoning_effort"),
        sandbox_mode=codex.get("sandbox_mode"),
    )


def _load_skill_group(path: Path) -> list[Skill]:
    data = load_yaml(path)
    if not isinstance(data, dict) or not isinstance(data.get("skills"), list):
        raise AieError(f"{path}: expected a mapping with a 'skills' list")
    group = str(data.get("group") or path.stem)
    kind = str(data.get("kind") or "skill")
    out = []
    for i, entry in enumerate(data["skills"]):
        where = f"{path.name}[{i}]"
        if not isinstance(entry, dict) or "name" not in entry or "description" not in entry:
            raise AieError(f"{where}: each skill needs 'name' and 'description'")
        keys = WORKFLOW_KEYS if kind == "workflow" else ()
        sections = {k: entry.get(k) for k in SKILL_SECTIONS if k in entry}
        out.append(Skill(
            name=str(entry["name"]), description=" ".join(str(entry["description"]).split()), group=group,
            source=path, title=str(entry.get("title") or entry["name"].replace("-", " ").capitalize()),
            sections=sections, related=_str_list(entry.get("related"), f"{where}: related"), kind=kind,
            workflow={k: entry.get(k) for k in keys if k in entry},
        ))
    return out


def _load_raw_skill(path: Path) -> Skill:
    meta, body = _parse_frontmatter(path)
    if "name" not in meta or "description" not in meta:
        raise AieError(f"{path}: raw skill needs name and description")
    return Skill(name=str(meta["name"]), description=" ".join(str(meta["description"]).split()),
                 group=str(meta.get("group", "delivery-hub")), source=path, raw_body=body.strip("\n"))


def load_system(root: Path = CANONICAL) -> System:
    if not root.is_dir():
        raise AieError(f"canonical directory not found: {root}")
    agents: dict[str, Agent] = {}
    for path in sorted((root / "agents").glob("*.md")):
        agent = load_agent(path)
        if agent.name in agents:
            raise AieError(f"duplicate agent name {agent.name}")
        agents[agent.name] = agent
    skills: dict[str, Skill] = {}
    sources = [*sorted((root / "skills").glob("*.yaml")), *sorted((root / "workflows").glob("*.yaml"))]
    loaded: list[Skill] = []
    for path in sources:
        loaded.extend(_load_skill_group(path))
    loaded.extend(_load_raw_skill(p) for p in sorted((root / "skills" / "raw").glob("*.md")))
    for skill in loaded:
        if skill.name in skills:
            raise AieError(f"duplicate skill name {skill.name} ({skill.source.name} and {skills[skill.name].source.name})")
        skills[skill.name] = skill
    variants: dict[str, Variant] = {}
    vpath = root / "policies" / "adapter-variants.yaml"
    if vpath.exists():
        for vid, v in (load_yaml(vpath) or {}).items():
            variants[vid] = Variant(vid, str(v.get("status", "")), str(v.get("claude", "")).strip(),
                                    str(v.get("codex", "")).strip(), str(v.get("note", "")))
    prompts = {p.stem: read_text(p).strip("\n") for p in sorted((root / "prompts").glob("*.md"))}
    system = System(agents, skills, variants, prompts)
    system.errors = validate(system)
    return system


def validate(system: System) -> list[str]:
    """Return every consistency problem; an empty list means the system can be rendered."""
    errs: list[str] = []
    for a in system.agents.values():
        w = f"agent {a.name}"
        if not NAME_RE.match(a.name) or len(a.name) > MAX_NAME:
            errs.append(f"{w}: name must be lowercase-hyphenated, at most {MAX_NAME} chars")
        if a.source.stem != a.name:
            errs.append(f"{w}: file name {a.source.name} must match the name")
        if a.domain not in DOMAINS:
            errs.append(f"{w}: domain must be one of {DOMAINS}")
        if a.access not in ACCESS:
            errs.append(f"{w}: access must be one of {ACCESS}")
        if len(a.description) < 40:
            errs.append(f"{w}: description too short to drive delegation")
        unknown = set(a.tools) - CLAUDE_TOOLS
        if unknown:
            errs.append(f"{w}: unknown tools {sorted(unknown)}")
        if a.access == "read-only" and set(a.tools) & (WRITE_TOOLS | {"Agent"}):
            errs.append(f"{w}: read-only agents may not have Edit, Write or Agent")
        if a.access == "write" and not set(a.tools) & WRITE_TOOLS:
            errs.append(f"{w}: write agents need Edit or Write")
        if a.access == "write" and a.domain == "waf-infra" and not a.scope:
            errs.append(f"{w}: write agents must declare the paths they may change (scope)")
        if a.access != "orchestrator" and "Agent" in a.tools:
            errs.append(f"{w}: only the orchestrator may delegate (Agent tool)")
        if a.access == "read-only" and a.sandbox_mode not in (None, "read-only"):
            errs.append(f"{w}: read-only agents must use sandbox_mode read-only in Codex")
        if a.reasoning_effort is not None and a.reasoning_effort not in REASONING:
            errs.append(f"{w}: codex.reasoning_effort must be one of {REASONING}")
        if a.color is not None and a.color not in COLORS:
            errs.append(f"{w}: color must be one of {COLORS}")
        if "'''" in a.body:
            errs.append(f"{w}: body may not contain ''' (Codex TOML literal string)")
        for s in a.skills:
            if s not in system.skills:
                errs.append(f"{w}: unknown skill {s}")
        if a.domain == "waf-infra" and a.preamble and "waf-infra" not in system.prompts:
            errs.append(f"{w}: shared prompt prompts/waf-infra.md is missing")
    # Placeholders may appear in any rendered text: agent bodies, prompts, skills and workflows.
    texts = [(f"agent {a.name}", a.body) for a in system.agents.values()]
    texts += [(f"prompt {k}", v) for k, v in system.prompts.items()]
    texts += [(f"skill {s.name}", json.dumps([s.raw_body, s.sections, s.workflow, s.description], default=str))
              for s in system.skills.values()]
    for w, text in texts:
        for kind, ref in PLACEHOLDER_RE.findall(text or ""):
            if kind == "policy" and ref not in system.variants:
                errs.append(f"{w}: unknown policy variant {ref}")
            if kind == "prompt" and ref not in system.prompts:
                errs.append(f"{w}: unknown prompt {ref}")
    for s in system.skills.values():
        w = f"skill {s.name}"
        if not NAME_RE.match(s.name) or len(s.name) > MAX_NAME:
            errs.append(f"{w}: name must be lowercase-hyphenated, at most {MAX_NAME} chars")
        if not 40 <= len(s.description) <= MAX_SKILL_DESCRIPTION:
            errs.append(f"{w}: description must be 40-{MAX_SKILL_DESCRIPTION} characters")
        if "<" in s.description or ">" in s.description:
            errs.append(f"{w}: description may not contain < or >")
        for r in s.related:
            if r not in system.skills:
                errs.append(f"{w}: unknown related skill {r}")
        if s.raw_body is not None:
            continue
        if s.kind == "workflow":
            for key in WORKFLOW_KEYS:
                if not s.workflow.get(key):
                    errs.append(f"{w}: workflow needs a non-empty '{key}'")
            for ag in s.workflow.get("agents") or []:
                if ag not in system.agents:
                    errs.append(f"{w}: unknown agent {ag}")
            for step in s.workflow.get("steps") or []:
                if not isinstance(step, dict) or not step.get("do"):
                    errs.append(f"{w}: every step needs 'do'")
                elif step.get("agent") and step["agent"] not in system.agents:
                    errs.append(f"{w}: step uses unknown agent {step['agent']}")
                for sk in (step.get("skills") or []) if isinstance(step, dict) else []:
                    if sk not in system.skills:
                        errs.append(f"{w}: step uses unknown skill {sk}")
            continue
        minimum = {"when": 2, "tools": 1, "procedure": 3, "practices": 2, "limits": 1, "checklist": 3,
                   "done_when": 1, "examples": 1}
        for key, n in minimum.items():
            value = s.sections.get(key)
            if not isinstance(value, list) or len(value) < n or not all(str(v).strip() for v in value):
                errs.append(f"{w}: section '{key}' needs at least {n} non-empty item(s)")
    return errs


def resolve_placeholders(text: str, system: System, target: str) -> str:
    """Replace ``{{policy:id}}`` with the adapter's variant and ``{{prompt:id}}`` with a shared prompt."""

    def sub(m: re.Match[str]) -> str:
        kind, ref = m.group(1), m.group(2)
        if kind == "prompt":
            if ref not in system.prompts:
                raise AieError(f"unknown prompt placeholder {{{{prompt:{ref}}}}}")
            return system.prompts[ref]
        if ref not in system.variants:
            raise AieError(f"unknown policy placeholder {{{{policy:{ref}}}}}")
        variant = system.variants[ref]
        return variant.claude if target == "claude" else variant.codex

    return PLACEHOLDER_RE.sub(sub, text)
