# Discovery (phase 1) - state of the agent environment

Snapshot taken 2026-12-07 on the `ccr-013ea81e-f6fllb` branch. Re-check before relying on it:
`python3 ai-engineering/bin/aie diag report`, `aie list`, `aie check`.

## 1. What existed before this work

| Area | Claude Code | Codex CLI |
|---|---|---|
| Project prompt | `CLAUDE.md` (imports `AGENTS.md`) | `AGENTS.md`, `CODEX_MASTER_PROMPT.md` |
| Agents | `.claude/agents/*.md` - 9 Delivery Hub roles | `.codex/agents/*.toml` - the same 9 roles, hand-copied |
| Skills | `.claude/skills/` - 5 process skills + 8 design skills | `.agents/skills/` - the same set, hand-copied |
| Plugin | - | `plugin/delivery-hub/.codex-plugin/plugin.json`, `.agents/plugins/marketplace.json` |
| Config | no `.claude/settings.json` | `.codex/config.toml` (`[agents]` limits) |
| MCP | none configured in the repository | none |
| WAF / OpenResty | nothing (no `waf/`, no nginx config, no Lua) | - |
| CI | `.github/workflows/ci.yml` (app lint/tests) | - |

Findings: the two agent sets were maintained by hand and had already drifted (stale paths, fixed in
commit bb10e86); one conflict is substantive - `backend-engineer` differs on the Telegram-account
scope (ADR-011). It is preserved as an explicit variant (`policies/adapter-variants.yaml`, status
`pending-owner-decision`) instead of being silently resolved.

## 2. Architecture chosen: shared knowledge + native adapters

```
ai-engineering/canonical/      single source (edit here)
  agents/*.md                  frontmatter (name, description, domain, access, tools, skills, scope) + body
  skills/*.yaml, skills/raw/   structured skills (A-H groups) and the 5 Delivery Hub process skills
  workflows/*.yaml             14 workflows (rendered as skills with agents, steps, gates, verification)
  prompts/, policies/, standards/, tool-contracts/
        |  aie sync  (aie check fails on drift)
        v
.claude/agents/*.md   .claude/skills/<n>/SKILL.md     (Claude Code)
.codex/agents/*.toml  .agents/skills/<n>/SKILL.md     (Codex)
ai-engineering/adapters/manifest.json                 files owned by the generator
```

Only files listed in the manifest are ever overwritten or removed; the 8 design skills are not in
the canonical source and stay hand-managed. `aie sync --adopt` was used once to take over the 9
existing agents and 5 process skills; the rendered output differs from the originals only by a
"generated" comment and `sandbox_mode = "read-only"` for read-only Codex agents.

## 3. Claude Code vs Codex - what each adapter emits

| Concern | Claude Code | Codex |
|---|---|---|
| Agent file | Markdown + YAML frontmatter: `name`, `description`, `tools` (comma list), `skills`, `color` | TOML: `name`, `description`, `developer_instructions`, `sandbox_mode` (read-only agents), `model_reasoning_effort` |
| Tool restriction | `tools` allow-list (read-only agents: Read, Grep, Glob, Bash) | `sandbox_mode = "read-only"`; no per-tool list |
| Delegation wording | "delegate to the `x` subagent (Agent tool)" | "spawn the `x` agent" |
| Preloaded skills | `skills:` frontmatter | listed in the instructions (paths under `.agents/skills/`) |
| Permissions | `.claude/settings.json` deny/ask/allow | user-level sandbox and approval policy (not set by the repository) |

## 4. Verified vs unverified facts

Verified (documentation read during this work, or behaviour observed here):
- Claude Code subagent frontmatter fields (`name`, `description`, `tools`, `skills`, `color`, `model`),
  unknown fields ignored; skills at `.claude/skills/<name>/SKILL.md`; settings `permissions`
  `allow`/`ask`/`deny` with `Bash(cmd *)` and `Read(path)` patterns, evaluated deny, then ask, then allow.
- `aie` tools, the Lua suite (LuaJIT 2.1 and Lua 5.1) and the evaluation suite run in this container.

Unverified (documentation not reachable from this environment; format follows the existing files):
- Codex agent TOML keys `sandbox_mode` and `model_reasoning_effort` inside `.codex/agents/*.toml`.
- Codex skill discovery from `.agents/skills/` (follows the repository's existing layout).
- The OpenResty base image tag in `waf/docker/Dockerfile` (`openresty/openresty:1.27.1.2-alpine`)
  and an `openresty -t` run - no Docker daemon and no OpenResty here.

## 5. Environment of this snapshot

| Dependency | State | Affects |
|---|---|---|
| Python 3.13, PyYAML 6, pytest 9 | present | everything |
| luajit, lua5.1, luac5.1 | present | `aie lua check`, `aie waf *`, `aie test lua` |
| docker CLI | present, daemon not reachable | `aie docker *` exit 2 with a clear error; `aie compose audit --validate` |
| openresty | missing | `aie nginx lint --engine-test` |
| MCP servers | none configured | see `mcp.md` (proposals only) |
