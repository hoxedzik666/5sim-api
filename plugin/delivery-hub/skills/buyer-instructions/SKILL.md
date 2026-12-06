---
name: buyer-instructions
description: >
  This skill should be used when the owner asks to "write buyer instructions", "write the text the
  buyer sees", "explain to the buyer how to decrypt the files", "translate the product page to
  Polish/English", "draft a product description for the delivery page", or wants the buyer title and
  instructions for a Delivery Hub product (PGP key + passphrase or action-only).
metadata:
  version: "0.1.0"
---

# Buyer instructions for Delivery Hub products

Draft the two buyer-facing fields of a product: **buyer title** (up to 200 characters) and **buyer
instructions** (plain text, up to 8000 characters, shown with line breaks preserved, no HTML or
Markdown rendering). Produce both a Polish and an English version unless the owner asks for one.

## Gather first

- Product type: secret bundle (PGP) or action only.
- What the files are (application name, version, platforms) and where they are downloaded (the
  bundle's files URL is shown to the buyer as a separate button, so do not repeat the URL).
- Whether the key is a private key the buyer imports (typical) or a public key.
- Support contact the buyer should use (never the panel address).

## What the buyer sees around the text

Landing page: title, instructions, the note "the item is issued only after you press the button",
and a **Claim** button. After Claim: **Download PGP key** (`.asc`), the passphrase (hidden until
**Show**, with **Copy**), **Download encrypted files** if a files URL is set, action results (e.g. a
licence key), and how many views remain. Write instructions that fit this order and do not
duplicate the buttons.

## Structure for a PGP bundle

1. One sentence: what the buyer received.
2. Warning: the page can be opened only a limited number of times; download the key and save the
   passphrase now.
3. Steps per platform, short and numbered:
   - Linux/macOS: `gpg --import key.asc`, then `gpg --output app.tar --decrypt app.tar.gpg`
     (gpg asks for the passphrase).
   - Windows: Gpg4win (Kleopatra) → Import → Decrypt/Verify, or the same `gpg` commands in
     PowerShell.
4. What to do if decryption fails (check the whole file downloaded, passphrase copied without
   spaces) and the support contact with the order number.

Template and a filled example: `references/templates.md`.

## Rules

- Plain text only; use blank lines and numbered steps, no Markdown symbols that would show literally.
- Never include a real passphrase, key, or link address in the text.
- Keep it short: a buyer on a phone should see the Claim button without long scrolling (aim for
  under 1200 characters per language).
- Polish: natural and consistent. Default to direct second person ("Pobierz klucz…"); switch to a
  formal form only if the owner asks.
