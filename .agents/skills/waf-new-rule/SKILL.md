---
name: waf-new-rule
description: Workflow for adding or changing a WAF rule - threat analysis, rule JSON as experimental, fixtures for attacks and look-alike benign traffic, validator and score tests, false-positive report, review, and promotion only by owner decision after a monitor soak. Use for every rule change.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Workflow: new WAF rule

Workflow for adding or changing a WAF rule - threat analysis, rule JSON as experimental, fixtures for attacks and look-alike benign traffic, validator and score tests, false-positive report, review, and promotion only by owner decision after a monitor soak. Use for every rule change.

## Agents
- `waf-project-manager`: spawn the `waf-project-manager` agent
- `waf-threat-analyst`: spawn the `waf-threat-analyst` agent
- `waf-rules-engineer`: spawn the `waf-rules-engineer` agent
- `waf-qa-engineer`: spawn the `waf-qa-engineer` agent
- `infra-security-reviewer`: spawn the `infra-security-reviewer` agent

## Steps
1. **waf-threat-analyst**: Describe the attack pattern, its variants and evasions, the request parts it uses and legitimate traffic that looks similar. Skills: `attack-pattern-classification`, `http-request-inspection`.
2. **waf-rules-engineer**: Write the rule in waf/rules/core.json with the next free id, stage experimental, minimal targets, transforms and a literal operator where possible; add attack and benign fixtures. Skills: `waf-rule-development`, `risk-scoring`.
3. **waf-qa-engineer**: Run validator, score-test (monitor and enforce) and fp-report; add regression fixtures for any miss or false positive. Skills: `waf-testing`, `false-positive-analysis`.
4. **infra-security-reviewer**: Review for ReDoS, over-broad needles, sensitive data in events and policy compliance. Skills: `lua-security`, `false-positive-analysis`.

## Gates (stop and ask the owner)
- Promotion from experimental to validated requires reviewed_by and the owner's approval after a monitor soak.
- Rules with score at or above the block threshold need an explicit owner decision.

## Verification
- [ ] `aie waf rules-validate waf/rules/core.json --fail-on medium` clean.
- [ ] `aie waf score-test` exact; `aie waf score-test --mode enforce` actions as expected.
- [ ] `aie waf fp-report` shows no benign hits for the new rule.

## Report
- Rule id, category, targets, score and stage.
- Fixtures added and test results.
- False-positive evidence and promotion recommendation.
