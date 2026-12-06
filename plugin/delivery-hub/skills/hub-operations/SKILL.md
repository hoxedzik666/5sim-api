---
name: hub-operations
description: >
  This skill should be used when the owner or an operator of the 5sim Delivery Hub asks
  "how do I sell a bundle", "create a delivery link", "the buyer says the link does not work",
  "out of stock", "revoke a link", "extend a link", "a buyer lost the key", "add PGP keys to stock",
  "import bundles", "what does this link status mean", or needs a checklist for daily work,
  complaints or retention in the Delivery Hub panel.
metadata:
  version: "0.1.0"
---

# Delivery Hub operations

Guide the owner through the panel in plain language. The panel is private (VPN or IP allowlist);
buyers only ever see `/d/<token>` pages. Never ask the user to paste a PGP private key, passphrase,
link address or panel password into the conversation: tell them where to enter it in the panel.

## Concepts to explain when needed

- **Product**: what is sold. *Secret bundle* = PGP key + passphrase (+ optional files URL).
  *Action only* = no stock; the goods are the product's actions (webhook reply, bot message).
- **Pool vs shared**: pool gives every buyer a different bundle; shared gives every buyer the newest
  available bundle. Recommend pool or one key per release; a shared key leaked once is leaked to all.
- **Stock item**: one bundle. Statuses: available → reserved (a link holds it) → delivered;
  disabled by hand; failed.
- **Link**: one sale. Statuses: active → claimed → delivered; or expired / revoked / failed.
  The full address is shown once when created; only a hash is stored.
- **Actions**: run after each delivery as background jobs (up to 5 attempts). A failed action never
  undoes a delivery.

## Daily flow

1. Products → check the product is active and its buyer text is right (use the
   `buyer-instructions` skill to draft it).
2. Stock → make sure the product has *available* items. Add one bundle, or import many from a JSON
   file (see `references/import-format.md`).
3. Links → New link: product, validity (default 72 h), view limit (default 3), note (order number).
   Copy the address immediately and send it to the buyer through the sales channel.
4. Overview → watch deliveries in progress and failed actions.

## Troubleshooting a buyer report

Ask for the order number (the link note), never for the link address. Then work through
`references/complaints.md`. Summary:

| Buyer says | Likely cause | Action |
|---|---|---|
| "Link not found" | wrong or truncated address | check the link list by note; if the address is lost, revoke and create a new link |
| "Link expired" | validity passed before claim | Extend (active or delivered links) or create a new link |
| "Already claimed" | claimed in another browser, view limit used, cookies blocked | check link history in the audit log; an admin can reveal the item's secret and send it through a safe channel, or create a new link |
| "Too many attempts" | rate limit | wait 5 minutes |
| "Nothing happened after Claim" | action still running or failed | Jobs → the link's `delivery.action` jobs; the delivery itself stands |

## Rules

- Revoking returns a reserved pool bundle to stock; extending never changes the bundle.
- Delivered secrets are deleted after the retention period (Settings, default 14 days). Complaints
  that need the secret must be handled before that.
- Revealing a secret is admin-only and recorded in the audit log. Suggest it only when needed.
- `APP_ENCRYPTION_KEY` encrypts all stock: remind the owner to keep a copy off the server, separate
  from database backups.
- Selling Telegram accounts or relaying login codes is not a feature of this hub; decline such
  requests.
