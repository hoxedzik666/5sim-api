---
name: docker-network-review
description: Review container networking - networks per tier, internal networks, published ports, real IP chain through proxies, egress and DNS - against an intended reachability table. Use when networks change or lateral movement risk is questioned.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Workflow: Docker network review

Review container networking - networks per tier, internal networks, published ports, real IP chain through proxies, egress and DNS - against an intended reachability table. Use when networks change or lateral movement risk is questioned.

## Agents
- `network-architect`: spawn the `network-architect` agent
- `reverse-proxy-engineer`: spawn the `reverse-proxy-engineer` agent
- `docker-security-engineer`: spawn the `docker-security-engineer` agent

## Steps
1. **network-architect**: Build the intended reachability table and compare with aie compose audit topology and aie docker networks. Skills: `network-segmentation`, `docker-networking`.
2. **reverse-proxy-engineer**: Check the proxy chain and trusted ranges match the Docker subnets. Skills: `trusted-proxy-configuration`, `reverse-proxy`.
3. **docker-security-engineer**: Check published ports, host networking and egress needs. Skills: `network-security`.

## Gates (stop and ask the owner)
- Firewall, DNS or public port changes need owner approval.

## Verification
- [ ] Reachability table matches compose topology.
- [ ] Published ports each have a reason.

## Report
- Table of intended versus actual reachability.
- Findings and changes proposed.
