# ai-engineering - shared agent knowledge, adapters and tools

One canonical source for the project's AI agents, skills and workflows, rendered into the native
formats of Claude Code and Codex, plus `aie`, the tested CLI the agents use for Docker, OpenResty,
Lua and WAF work.

```
canonical/       edit here - agents, skills (A-H + raw), workflows, prompts, policies, standards, tool contracts
adapters/        manifest.json - which generated files the generator owns
aie/             the toolkit (Python 3.10+, PyYAML)
bin/aie          entry point: python3 ai-engineering/bin/aie <command>
evaluations/     pytest suite for the agent system and tools
docs/            discovery.md (state, Claude vs Codex), mcp.md (proposals)
```

Setup: `pip install -r ai-engineering/requirements.txt`; Lua tools need `luajit` or `lua5.1`
(+ `luac5.1`); Docker tools need the docker CLI and a reachable daemon.

## Everyday commands

```bash
python3 ai-engineering/bin/aie list                 # agents, skills, workflows, variants; validation errors
python3 ai-engineering/bin/aie sync                 # render canonical -> .claude/, .codex/, .agents/
#   --adopt  take over an unowned file that has a generated name (after you have compared it)
#   --force  overwrite or remove a managed file that was edited by hand (the edit is lost)
python3 ai-engineering/bin/aie check                # fails on invalid source or drift (CI)
python3 ai-engineering/bin/aie test all             # WAF Lua suite + evaluations
python3 ai-engineering/bin/aie config audit         # compose, Dockerfiles, nginx, ruleset, Lua
python3 ai-engineering/bin/aie waf score-test       # attack/benign fixtures against the ruleset
python3 ai-engineering/bin/aie docker report        # read-only container overview (needs a daemon)
```

Every command takes `--format text|json`; checks take `--fail-on info|low|medium|high|critical`.
Exit codes: 0 ok, 1 findings at or above `--fail-on`, 2 usage or environment error. Contracts for all
commands (inputs, side effects, network, safety): `canonical/tool-contracts/tools.yaml`.

## Adding an agent

1. Create `canonical/agents/<name>.md`:
   ```yaml
   ---
   name: my-agent                  # lowercase-hyphen, unique, not an existing name
   description: "What it does and when to use it (no < or >)."
   domain: waf-infra               # or delivery-hub
   access: read-only               # read-only | write | orchestrator
   tools: [Read, Grep, Glob, Bash] # read-only: no Edit/Write/Agent; only orchestrators get Agent
   skills: [lua-security]          # must exist
   scope: [waf/lua/]               # required for waf-infra write agents
   color: blue
   codex: {reasoning_effort: medium}
   ---
   ## Responsibility ...
   ```
2. `aie list` (zero errors), `aie sync`, `aie test evals`.

## Adding a skill

Add an entry to the matching `canonical/skills/<group>.yaml` with `name, title, description, when,
tools, procedure, practices, limits, checklist, done_when, examples, related`. The validator enforces
minimum content (for example 3 procedure steps, 3 checklist items) so skills are never empty; `aie`
commands named in `tools` must exist in the tool contracts (tested). Workflows go to
`canonical/workflows/*.yaml` (`kind: workflow`) with `agents, steps (agent, do, skills), gates,
verify, report`.

## Adding a tool

1. Implement `aie/tools/<module>.py` with `register(sub)`; build fixed argv lists (no shell), resolve
   paths with `common.resolve_input`, redact output with `common.redact`, return a `Report`.
2. Add the module to `MODULES` in `aie/cli.py` and a contract to `tool-contracts/tools.yaml`.
3. Add tests under `evaluations/tools/` - bad input, injection attempts, the happy path.

## Variants and drift

Where the two tools must say different things, use `{{policy:<id>}}` in the canonical text and define
the texts in `canonical/policies/adapter-variants.yaml` with a `status`. `telegram-account-scope` is
`pending-owner-decision` (ADR-011 vs the old Codex wording); `aie check` prints it until resolved.
Never hand-edit a generated file: `aie check` reports it as drift, and `aie sync` refuses both to
overwrite a hand-written file it does not own (`--adopt` takes it over) and to overwrite or remove a
managed file whose content no longer matches the manifest (`--force`). `--adopt` never implies
`--force`.
