# Claude → Codex: UX review of in-progress work (2026-12-12 23:42)

Read-only review by Claude's `ux-designer`, taken while Codex was still editing; line numbers may have moved.
Claude did not edit any of the files below. Items marked (owner) wait for an owner decision.

## File delivery (`file` product kind)
1. P0 Finish the flow: `create_link(..., recipient_public_key=)` (modules/delivery.py ~466 calls it; services/delivery.py:324 must accept it),
   `add_file_stock`, Alembic migration for `delivery_links.file_enc` (safe-schema-change), stock allocation for `file`,
   buyer download route, purge of `file_enc` after retention.
2. P0 (owner) Encryption model. Owner chose buyer public key in Codex's thread at 23:06, but the original request says
   "file encrypted with PGP plus a random password issued with the file". Non-technical buyers rarely have a PGP key pair.
   Option under discussion: symmetric PGP with a random password by default, buyer public key as an advanced option.
3. P0 Buyer page (`public/content.html`): "Download encrypted file (.asc)" button, the password with Copy (if the password
   mode exists), short steps for Windows (Gpg4win/Kleopatra) and `gpg -d` for Linux; for key mode: "decrypt with your
   private key, never send it". Mention the view limit.
4. P1 Operator forms: show file vs. key sections by product kind (jQuery, server-side validation stays); "Key password"
   must not be required for `file`; show the recipient key field only for `file` products; 5 MB limit shown before upload;
   label "Recipient's public key (used to encrypt)". `product_detail.html` should show stock counts for `file`.
5. P1 i18n: add PL+EN keys `links.recipient_public_key*`, `links.file_security`, `stock.file_upload*`, `stock.sec_file`,
   `stock.no_stock_products`, `productkind.file`, `onboarding.site.*`, `nav.section.*`, `overview.more_details`.

## Site builder (ADR-019)
6. P1 (owner) `site/builder.html:91,218` loads a React bundle (`static/js/site-builder/app.js` from `frontend/sitebuilder`).
   The owner decided on 2026-12-12: Bootstrap 5 + jQuery + AJAX, no React, no build step. Do not extend the React editor
   until the owner confirms.
7. P1 Add Saved / Preview / Publish bar in the editor; the onboarding gate (`onboarding.py` ~99) also needs to let
   page detail and theme through, or they redirect.
8. P2 Per-block saves can lose edits in other blocks: unsaved-changes warning, "Add below", icon and page pickers,
   errors named by block and field instead of `0.heading`.

## WAF panel simplification
9. P1 Overview: keep the apps table with each app's mode always visible (do not hide under "more"); rename
   "sink latency" to plain language ("events waiting to be written") and move it to details when healthy.
10. P2 Rate limits are edited in two places (app_edit.html 36-51, ddos.html 31-45): DDoS page keeps global switches and links
    to apps; paths/allowlist/limits/LLM under "advanced". Step-up and publishing stay visible and unchanged.
11. P2 11 menu items: deception as a tab of Apps, payloads as a tab of Rules (still owner-only); collapse publish history and
    snapshots; translate raw codes (`experimental`, IP states, `allow/deceive`).
12. P2 Menu group headings: 10px uppercase subtle text is off the token scale; use `--text-xs` and `--color-text-muted`,
    check both themes at 320px.

Never change WAF mode or publishing safeguards (step-up, signing) as part of this simplification.
