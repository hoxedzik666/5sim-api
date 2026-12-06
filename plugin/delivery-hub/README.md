# delivery-hub (Cowork plugin)

Helps the owner and operators of the 5sim Delivery Hub with knowledge work around the panel. It does
not connect to the panel: the panel is private and has no API tokens yet (plan stage F).

| Skill | Use it for |
|---|---|
| `hub-operations` | daily flow (stock → link → buyer), link and stock statuses, bulk import file, complaints and retention |
| `buyer-instructions` | buyer title and instructions (PL + EN) for PGP bundles and action-only products |
| `webhook-receiver` | server code that verifies the hub's signed `delivery.claimed` webhook and returns a `buyer_message` (Flask and Express examples) |

No MCP servers, agents or hooks. No credentials are needed. The skills never ask for keys,
passphrases or link addresses in the conversation.

Source of truth for behaviour: `.docs/instructions.md` in the 5sim-api repository. Update the skills
when the webhook contract or link rules change.
