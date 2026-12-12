# XmrBazaar — integration feasibility assessment

**Status:** research only, no decision made, no code written. Written at the owner's request to
scan https://xmrbazaar.com/ and judge whether/how it could connect to the Delivery Hub and be
operated by an AI agent. Not an ADR — promote the relevant parts into `ADR.md` if the owner
decides to build any of this.

**Method.** The live public site was read twice with a fetch agent — first on 2026-12-06, then
re-scanned on 2026-12-12 (homepage, `/about/`, `/faq/`, `/terms/`, `/login/`, `/robots.txt`, one
`/listing/{id}/`). No crawl, no account created, no login attempted, no load beyond a handful of GET
requests. XmrBazaar publishes no API or developer docs, so this is everything a prospective
integrator can learn without registering. The 2026-12-12 re-scan found the structure below
unchanged; the public counters below are from it. Separately, a read-only `repo-architect` pass
mapped the Delivery Hub's own integration surface — §5 reflects what is **already in the codebase**,
not a proposal. Treat page counts/figures as a snapshot.

## 1. What XmrBazaar is

A peer-to-peer marketplace priced and paid in Monero (XMR): goods, services, freelance jobs,
housing, businesses, XMR↔cash exchange offers and auctions. Public counters at the 2026-12-12 scan:
14,629+ users, 19,860+ listings, 7,685+ orders; self-reported launch May 2024. It is explicitly
"still in beta"; the escrow code "may still have bugs" (its own terms). It is not affiliated with us
and has no partner/API program. Its own description: "Like Craigslist, XmrBazaar is non-custodial
and does not hold funds, process transactions or act as a middleman."

## 2. Site structure (as scanned)

| Area | URL pattern | Notes |
|---|---|---|
| Home | `/` | Featured/boosted listings; buy / sell XMR / hire / work / make-offer / auction types |
| Search / categories | `/search/`, `/search-category/{slug}/`, `/search-tag/{tag}`, `/map/` | `sell-digital-download`, `spend-xmr`, plus For Sale, Wanted, Jobs, Freelancers, Housing, Businesses, XMR↔Cash, Mediators, Auctions, Digital Goods, "proxy merchants", … |
| Listing detail | `/listing/{4-char id}/` | Price (XMR + fiat), escrow/bond badge, seller, reviews, comments |
| Seller profile | `/user/{name}/` | Ratings, badges ("Top Seller", "Mediator", "Admin", "Donor") |
| Mediators | `/search-mediators/` | Third-party dispute arbiters — ordinary users, not staff |
| New listing | `/new-listing/` | Free to post |
| Messenger (PGP) | `/messenger/{name}/`, `/messenger-nojs/` | In-browser PGP private messenger; non-JS fallback exists |
| Forum / trollbox | `/forum/`, trollbox chat widget | Public chat — **bots explicitly banned here**, see §4 |
| Accounts | `/signup/`, `/login/`, `/reset-password/` | |
| Guides / info | `/escrow-guide/`, `/bonds-guide/`, `/faq/`, `/about/`, `/terms/`, `/changelog/`, `/fundraiser/`, `/dark-mode/` | A Tor onion address is listed in the FAQ |

No `/api/`, `/developers/`, `/docs/`, JSON endpoints, RSS/Atom, or webhook mentions found anywhere.
`robots.txt` is `User-agent: *` / `Allow: /` with no `Disallow` and no `Sitemap:` line.

## 3. Mechanics that matter for any integration

- **No API.** Every interaction is server-rendered HTML through a logged-in browser session. The
  FAQ says most features work without JavaScript; JS is needed only for the multisig tool, the PGP
  messenger and the trollbox. Anything automated means driving the actual web UI (e.g. a headless
  browser), not calling an endpoint.
- **Escrow is client-side multisig, not a platform-held balance.** For escrowed orders, buyer,
  seller and a user-chosen mediator form a 2-of-3 Monero multisig wallet *generated in the browser*
  with Monero-JavaScript; the FAQ states the private key material never reaches the server. Payout
  needs two of the three parties to sign (buyer+seller on success, buyer+mediator or seller+mediator
  on a dispute). This is real wallet cryptography a server-side bot would have to reimplement
  correctly — not a form you can submit.
  - **Direct ("uninsured") payment** skips all of that: the seller just gives their own XMR
    address, money moves on-chain, XmrBazaar is not involved in the payment leg at all.
  - **Bonds** are a side market: a seller posts a bond with a bond-holder; if a mediator rules
    against the seller, the bond pays the buyer. Independent of our integration.
- **Ordering flow (FAQ):** "Buy Now" or "Make an Offer" → seller accepts → buyer sees the payment
  address/amount, pays, marks the order paid → seller marks it completed → both leave reviews.
- **Registration** needs only a username and password. Email is optional (reset/notifications);
  Signal, SimpleX or Session can be linked instead. Placing orders or publishing listings needs the
  in-browser PGP messenger set up first. No 2FA and no CAPTCHA were seen.
- **Privacy posture:** the terms state the site does not store IP addresses and uses no analytics,
  and it offers a Tor onion service. No KYC is required; throwaway accounts are permitted.
- **No listed fees** beyond Monero's own network fee; mediators presumably take a cut of disputed
  escrow orders (not quantified in the FAQ).

## 4. Terms of service — hard constraints

- *"Users may not use AI agents, bots, or automated tools to post in the forum or trollbox."*
  Explicit, scoped to the forum/trollbox. Ordering/listing automation isn't named by this clause,
  but isn't endorsed either — the absence of any API or bot program is itself the signal.
- *"Users may not probe, scan, or test the vulnerability of the Site"* — violation is a permanent
  ban. `robots.txt` `Allow: /` only covers crawling, not this clause. Plain reads of public pages
  (what this assessment did) stay well inside that line; anything that logs in and drives the UI
  programmatically, at any real frequency, starts to look like exactly what this clause is written
  to catch. **Ask the operator first if we ever want to go past read-only, low-rate, logged-in
  checks of our own account.**
- XmrBazaar can ban any account "at any time for any reason," disclaims all liability, and is
  "AS IS" and beta. There is no SLA to build a dependency on.
- The high-risk/prohibited list (illegal goods, weapons, drugs, counterfeits, stolen property) is
  enforced at the operator's sole discretion. The marketplace also visibly carries listings for
  account/identity sales and "KYC & Verification" services, which sit close to the product category
  we already sell (Telegram accounts) — see §7's reputational note.

## 5. How this maps to the Delivery Hub — and what is already in the code

Our product (ADR-009) is one-time-link delivery of digital goods (PGP key+passphrase bundles,
Telegram accounts, webhook/bot actions) with its own stock, product, job and audit model. XmrBazaar
is a listings-and-escrow *marketplace*, not a delivery mechanism — it can only ever be a **sales
channel in front of** our existing fulfillment, never a replacement for `app/services/delivery.py`,
the stock model, or the one-time link. The two systems share no data model and no auth, and (by
design, on XmrBazaar's side) no API to connect them with.

**Crucially, the current codebase already models XmrBazaar as that channel, in a deliberately
one-way design (ADR-011 / ADR-012):**

- **A dedicated `shop` process role** (`HUB_ROLE=shop`, registered in `app/modules/__init__.py`;
  service in `app/services/shop.py`, blueprint in `app/modules/shop.py`). It serves a read-only,
  GET-only catalogue of `shop_visible`+active products, exposes only an *availability boolean*
  (never stock counts) and an https-only `offer_url`, sets `X-Robots-Tag: noindex`, and has no
  cart, account, login, `/api/v1` or panel at all. Its own docstring states: *"XMRBazaar handles
  the order and its escrow… the hub never calls XMRBazaar."*
- **Product fields for the channel** (migration `0011_client_hub`, on `Product` in `app/models.py`):
  `offer_url` (the product's XmrBazaar offer page, https-only), `shop_visible`, `shop_description`.
- **The intended flow is therefore:** our shop page advertises a product and links out to its
  XmrBazaar offer → the buyer orders and pays (direct or multisig escrow) **entirely on XmrBazaar**
  → fulfillment happens on our side as a one-time link. Payment and escrow never touch our code.

**Two fulfillment seams already exist** for the "order paid → deliver" leg:

| Direction | Seam | What it is |
|---|---|---|
| Inbound ("payment confirmed → issue a one-time link") | `POST /api/v1/external/links` — `external_links_create` in `app/modules/api_tokens.py` | Bearer `ApiToken` (scope `links.create`, `dhk_` prefix, SHA-256-stored); `@csrf.exempt` + `token_auth_only`; pins the request to an anonymous actor so audit = `api_token:<id>`; supports an `Idempotency-Key` (Redis, 24h) so a retry returns the same link; body validated (`product_id` + optional `ttl_h`/`max_views`/`note`); returns the created one-time link. |
| Outbound ("link claimed → notify the seller/shop") | `delivery.action` webhook handler (`app/jobs/handlers.py`) via `outbound.post_webhook` | A `generic_rest` integration receives a signed JSON event (`X-Hub-Signature: sha256=HMAC(secret, "<ts>.<body>")`); a `buyer_message` in the reply can be shown to the buyer if `show_result`. Idempotent `@handler`, bounded retries. |

**What does not exist:** no inbound *order* object, no payment/escrow integration, no buyer account
model (buyers are anonymous holders of a link token + per-link claim cookie), and **no code path
that calls xmrbazaar.com**. The only glue missing between an XmrBazaar order and our fulfillment is
whatever decides "this order is paid" and calls `POST /api/v1/external/links` — today that is a
manual operator step or a seller-side script, not automation we own.

**Why the hub cannot simply "drive" XmrBazaar:** all our external HTTP goes through
`app/services/outbound.py`, which is SSRF-guarded and **provider-scoped** (telegram / 5sim /
coingecko / generic_rest health — see `app/services/providers.py`), with redirects re-checked and
credentials pinned to origin. It has no mechanism to call an arbitrary website. XmrBazaar has no API
*and* bans bots in the forum/trollbox, so any automation that actually operates *on* xmrbazaar.com
would have to run a headless browser **outside** `outbound.py`'s guarantees — which is both a ToS
problem (§4) and a security gap. The shop-role design sidesteps all of this by never calling
XmrBazaar at all.

## 6. Integration options, from safest to most speculative

Reconciled with the code in §5. "AI-agent-operable?" means: can an agent do it without a human and
without breaking XmrBazaar's terms?

| # | Option | What it would take | AI-agent-operable? | Risk/effort |
|---|---|---|---|---|
| A | **List manually, fulfill through our own hub** — the already-designed path. An operator posts/maintains the XmrBazaar listing (pointing at the product's `offer_url`), accepts direct or escrowed XMR on XmrBazaar, and on payment issues a Delivery Hub link (panel, or `POST /api/v1/external/links`). | Nothing new on our side — the shop role, `offer_url` and the `external/links` seam already exist. Process only: add "accept XMR on XmrBazaar, fulfil via one-time link" to the owner's manual. | No — posting/pricing judgement, and it's one-off per listing | Lowest |
| B | **Independent on-chain payment watcher** (the one piece genuinely worth automating). For *direct* (uninsured) orders, point buyers at our own `monero-wallet-rpc`-watched address with a payment ID; a new `@handler` job confirms the on-chain payment and only then calls `create_link` / `external/links`. Never touches xmrbazaar.com — it only needs a buyer to have ordered there. | A new `@handler` job + wallet-RPC client, same shape as existing jobs in `app/jobs/handlers.py`, carrying its own idempotency key. Requires accepting Monero in the hub (see §7). | Yes, safely — it watches our own wallet, not their site | Low–medium |
| C | **Low-rate, logged-in polling of our own inbox/orders page.** Detect "a buyer placed an order" without a human checking the site, by periodically reading our own seller account's order/message pages (screen-scraping, no API) and decrypting PGP messages with our own key. | Headless-browser session handling, HTML scraping that breaks on every site redesign, PGP decryption, and a judgement call against the anti-"probe/scan/test" clause at any real polling frequency. Lives outside `outbound.py`'s guarantees. | Only as a narrow, low-frequency, read-only check — not as a general agent | Medium, ToS-grey, fragile |
| D | **A full transacting agent** (logs in, places/accepts orders, signs multisig payouts, replies to buyers in the forum). | Reimplementing their client-side multisig wallet crypto server-side, holding private key material in an automated process, and forum automation the terms ban outright. | **No.** Explicit ToS violation for the forum part; the escrow part means an unattended process holding Monero key shares and making irreversible signing decisions. | High risk either way — not recommended |
| E | **AI-drafted listing / shop copy.** Generate `shop_description` and XmrBazaar listing text in our panel (reusing the i18n pattern) for a human to paste into XmrBazaar's "New Listing" form. | A small content-generation helper; no network contact with xmrbazaar.com. | Yes — it never touches their site, a human still posts it | Lowest |
| F | **Register as a "Mediator."** Dispute arbitration earns a cut but means holding one share of other people's multisig keys and making binding judgement calls on real disputes. | A human-trust role by design. | **No** — do not delegate private-key custody or dispute judgement to an agent | Not a fit regardless of effort |

**Reading of the options.** "Operating XmrBazaar with AI agents," read literally, is largely
**blocked**: no API, a bot ban in the forum/trollbox, and escrow that would force an unattended
process to custody Monero key shares. The agent work that is both automatable *and* clearly inside
the rules all lives **on our side of the boundary**:

- **B** — money arrives on our own infrastructure, independent of their UI (the only piece worth
  scoping as a real implementation task, and only if §7 Q1 is "yes").
- **E** — content assistance that never contacts their site.
- plus ordinary agent help with **our** fulfillment, monitoring and `shop_description` upkeep.

Everything that requires an agent to *act* on xmrbazaar.com itself (C, D, F) either conflicts with
the terms, requires holding cryptographic key material in an unattended process, or both.

## 6a. Constraints any deeper integration must respect (from the codebase)

Mapped by `repo-architect`; any new seam has to honour all of these:

1. **RBAC.** Every panel page and `/api/v1` route is `require("<permission>")`. Secret-decrypting
   ops (`stock.reveal`, `links.reveal`) are admin-only. Machine access is a scoped `ApiToken`
   (`links.create`), never a role.
2. **CSRF + same-origin.** Session mutations keep CSRF; `_same_origin` rejects cross-origin unsafe
   methods. The only sanctioned bypass is `token_auth_only` + `csrf.exempt` + mandatory bearer auth,
   and such a view must ignore cookies (pin anonymous), exactly as `external_links_create` does.
3. **Fernet secrets + allow-list serializers.** All secrets (`stock_items.payload_enc`,
   `delivery_links.token_enc`/`result_enc`, `mfa_secret_enc`) go through `app/common/crypto.py`;
   `product_json`/`stock_json`/`link_json` never emit tokens or payloads.
4. **No secrets in responses or logs.** Tokens, payloads, Telegram session strings, phone numbers,
   bot tokens and API keys are never serialized, logged, flashed or audited (`outbound._scrub`,
   `audit._scrub`, `logs.redact`).
5. **Audit is append-only.** `audit.record` only inserts; no path updates/deletes `audit_events`.
6. **Outbound SSRF / provider scope.** All external HTTP goes through `app/services/outbound.py`
   (SSRF guard, redirect re-checks, origin-pinned credentials, timeout). There is no mechanism to
   call an arbitrary marketplace — a headless-browser integration would sit entirely outside this.
7. **Idempotent jobs.** Background work is a `@handler` with a unique idempotency key and bounded
   backoff; a "payment confirmed → fulfil" job must carry its own key (the `external/links`
   endpoint already demonstrates the Redis idempotency pattern).
8. **Process-role isolation (ADR-012).** A `shop` process physically lacks the panel, `/api/v1` and
   login. Anything exposed to the internet should assume that reduced surface.

## 7. Open questions for the owner, before any of this is built

1. Do we actually want to accept Monero as a payment method in the Delivery Hub at all (new
   product/price dimension, wallet custody, accounting)? Option **B** only makes sense if yes.
2. **Who issues the "XmrBazaar order paid → `POST /api/v1/external/links`" trigger?** The hub side
   already exists; the glue does not. Options: a manual operator step, a seller-side script, or the
   **B** on-chain watcher for direct payments. Escrow-settled orders still need a human or a
   seller-triggered signed callback — decide this explicitly, with an idempotency key per order.
3. Selling Telegram accounts next to that marketplace's own account/KYC-adjacent listings is a
   reputational and possibly jurisdictional question, independent of any technical plan — worth a
   deliberate answer, not an implicit one via "we listed something."
4. Is a one-off e-mail to the XmrBazaar operator (asking about a bot/API exception) worth sending
   before considering option **C**, given the "probe, scan, or test" ban has no listed exceptions?
5. If the answer to #1 is yes, option **B** (on-chain watcher) is the only piece worth scoping as a
   real implementation task — everything else here stays manual or content-assist only.

## 8. Note on `/engineering:code-review`

The owner referenced `/engineering:code-review` alongside this task. It was **not run**: there is no
diff or code change to review — this is a feasibility assessment ("don't start work"), and the
options above are deliberately left unimplemented. The code-review perspective is folded into §5–§6a
instead (the existing seams and the eight constraints a future change would have to pass). Run
`/engineering:code-review` when an actual implementation branch (e.g. option B) exists.
