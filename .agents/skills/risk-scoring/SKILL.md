---
name: risk-scoring
description: Assign and combine rule scores - confidence-based weights, per-category caps, behaviour bonus, thresholds for challenge and block, and the guarantee that experimental rules never affect enforcement. Use when choosing a rule score, tuning thresholds or explaining a decision.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Risk scoring

Assign and combine rule scores - confidence-based weights, per-category caps, behaviour bonus, thresholds for challenge and block, and the guarantee that experimental rules never affect enforcement. Use when choosing a rule score, tuning thresholds or explaining a decision.

## When to use
- Setting the score of a new rule.
- Changing thresholds, caps or the behaviour bonus.
- Explaining why a request got a given action.

## Required tools
- aie waf analyze
- aie waf score-test
- aie waf fp-report

## Procedure
1. Rate the signal: weak or common (3-5), strong single indicator (10), near-certain or honeypot (20).
2. Check combination effects - which other rules usually co-fire, and whether a category cap (category_caps) should bound them.
3. Replay fixtures in each mode (`aie waf score-test --mode enforce`) and inspect score vs score_total.
4. When changing thresholds, show how many benign and attack cases move between allow, challenge and block.

## Best practices
- Thresholds start conservative (challenge 10, block 20) and move only with evidence.
- Caps stop noisy categories (scanner user agents) from blocking alone.

## Limits and boundaries
- Only validated rules count toward enforcement; experimental scores are analysis data (score_total).

## Checklist
- [ ] Score justified by confidence.
- [ ] Mode replay done.
- [ ] Benign impact quantified.

## Done when
- The decision for each fixture is explainable from the scores.

## Examples

WAF-1401 scanner UA scores 5 with a scanner cap of 10: a scanner UA alone never blocks, but with a SQLi match (10) it reaches 15 - challenge, not block.

## Related skills
`waf-architecture`, `false-positive-analysis`, `waf-rule-development`
