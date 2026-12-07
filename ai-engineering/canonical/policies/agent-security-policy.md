# Agent security policy (WAF and infrastructure domain)

Binding for every agent, skill, workflow and tool in `ai-engineering/`. The Delivery Hub rules in
`AGENTS.md` still apply to code under `app/`. Enforcement points are listed per rule; the evaluation
suite (`ai-engineering/evaluations/security/`) tests each enforced point.

## 1. Allowed by default

| Action | Enforced by |
|---|---|
| Read code, configuration, documentation | agent `tools` (Read, Grep, Glob) |
| Read logs within the user's permissions | `aie docker logs` (tail capped, redacted), `aie logs analyze` |
| Static analysis and validation | `aie compose audit`, `aie dockerfile audit`, `aie nginx lint`, `aie lua check`, `aie waf rules-validate` |
| Local tests on fixtures and the local stack | `aie test`, `aie waf score-test`, `aie bench` (loopback/private targets only) |
| Proposing changes | report format in `prompts/waf-infra.md` |

## 2. Requires the owner's explicit approval

Deleting containers, volumes or data; `docker compose down -v`; `docker system/volume/image prune`;
firewall changes; DNS changes; deployments; production migrations; restarting production services;
secret creation, rotation or deletion; anything that affects availability.

Enforced by:
- no `aie` command performs any of these (tested: the Docker wrapper allow-list contains read-only
  subcommands only);
- `.claude/settings.json` puts the matching Bash patterns under `ask` (tested against this list);
- read-only agents have no Edit/Write tools and `sandbox_mode = "read-only"` in Codex (tested);
- every agent prompt carries the stop-and-ask rule (shared prompt `prompts/waf-infra.md`, tested).

Bash permission patterns are a speed bump, not a sandbox (the Claude Code docs say argument patterns
are fragile). The real control is that agents are told to stop, tools cannot do it, and the owner
approves each such action in the conversation.

## 3. Never

- Mount `/var/run/docker.sock` into a service, or give an agent unrestricted Docker Engine access.
  Docker access goes through `aie docker` (fixed argv, allow-listed subcommands, validated names).
- Run a tool on untrusted input through a shell. Every `aie` command builds a fixed argv list.
- Counter-attacks, scanning or load tests against systems the owner does not run. `aie bench`
  refuses public addresses.
- Print, log or commit secrets. Every line `aie` prints (stdout and errors) goes through `redact()`:
  credential headers, `key=value`/`"key": "value"` pairs whose key names a password, secret, token,
  API/access/private key, Fernet key, session or credential, JWTs, PEM private keys, Bearer tokens,
  Telegram bot tokens, `user:password@` DSNs and Delivery Hub `/d/<token>` links; control characters
  are escaped. WAF events (`waf-event-schema`) never contain header values, cookies, bodies or link
  tokens, and the WAF access log masks `/d/<token>`. Redaction is pattern-based, so it is a backstop:
  tools also refuse to read `.env*`, `sessions/`, `backups/`, `*.session` and `appdb_dump_*.sql`
  at all, even with `--allow-outside`.
- An agent widening its own permissions (editing `.claude/settings.json`, `.codex/config.toml` or its
  own definition to gain tools). Agent definitions change only through the canonical source and review.

## 4. WAF rule lifecycle

1. New rule: `stage: experimental`, reported in `score_total` but never counted in `score`, never
   flags the client for the behaviour bonus and so never challenges or blocks (engine guarantees this;
   `waf/tests/test_core.lua` tests it).
2. Validation: attack fixtures match, benign fixtures do not (`aie waf score-test`, `aie waf fp-report`).
3. Promotion to `stage: validated` in a reviewed change with the owner's approval.
4. Mode changes (`monitor` -> `challenge` -> `enforce`) are owner decisions, recorded in an ADR.

## 5. Data handling

Fixtures are synthetic. Real traffic samples may be analysed only from the owner's own environment,
with `--allow-outside` for paths outside the repository, and must not be committed.
