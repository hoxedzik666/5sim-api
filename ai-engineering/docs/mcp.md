# MCP integrations - status and proposals

**Status: proposed only. No MCP server from this document is implemented, configured or available.**
The repository has no `.mcp.json` and `.codex/config.toml` has no `[mcp_servers]`. Agents must use the
`aie` CLI (same capabilities, already tested) and must not claim an MCP tool exists.

Why CLI first: every capability below already exists as an `aie` command with input validation,
redaction and tests. An MCP server would be a thin transport over the same functions and adds a
long-running process with its own attack surface; build one only when an agent client cannot run the
CLI (for example a remote client without shell access).

Common rules for any future server:
- stdio transport, started by the client per session; no network listener.
- Read-only tools by default; each tool maps 1:1 to an `aie` contract in `tool-contracts/tools.yaml`
  and inherits its `side_effects`, `network` and `safety` fields.
- No tool runs a shell or accepts free-form commands; no Docker socket mount; the Docker server uses
  the same argv allow-list as `aie docker`.
- Output redacted with `aie.common.redact`; sizes capped.
- Tests: the evaluation suite gains a test per tool that calls the server in-process.

## infrastructure-mcp (proposed)

| Tool | Maps to | Side effects |
|---|---|---|
| `config_audit` | `aie config audit` | none (static) |
| `compose_audit(files)` | `aie compose audit` | none |
| `dockerfile_audit(files)` | `aie dockerfile audit` | none |
| `diag_report` | `aie diag report` | loopback HTTP only |

## docker-mcp (proposed)

| Tool | Maps to | Side effects |
|---|---|---|
| `status(project?)`, `health(project?)` | `aie docker status/health` | none |
| `networks`, `volumes`, `images` | `aie docker networks/volumes/images` | none |
| `logs(container, tail<=2000, since?)` | `aie docker logs` | none; redacted |

Explicitly excluded: start, stop, restart, rm, prune, exec, run, build, pull.

## openresty-mcp (proposed)

| Tool | Maps to | Side effects |
|---|---|---|
| `nginx_lint(file, maps?)` | `aie nginx lint` | none (`--engine-test` excluded) |
| `lua_check(paths)` | `aie lua check` | none |
| `logs_analyze(file, kind)` | `aie logs analyze` | none; repo paths only |

## waf-intelligence-mcp (proposed)

| Tool | Maps to | Side effects |
|---|---|---|
| `rules_validate(rules)` | `aie waf rules-validate` | local Lua process |
| `score_test(mode?)` | `aie waf score-test` | local Lua process |
| `fp_report(samples?)` | `aie waf fp-report` | local Lua process; repo paths only |
| `analyze(request)` | `aie waf analyze` | local Lua process |
| `events_summary(file)` | `aie waf events` | none; redacted |

Excluded: `fixtures add` (writes files - agents use the CLI so the change shows in the diff).

## Available today

| Integration | Status |
|---|---|
| `aie` CLI (`python3 ai-engineering/bin/aie`) | implemented and tested |
| Claude Code memory/artifact servers in this cloud session | provided by the platform, not by the repository; not used by the WAF toolkit |
| Any MCP server above | proposed, not implemented |
