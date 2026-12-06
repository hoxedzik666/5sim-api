# XmrBazaar — integration feasibility assessment

**Status:** research only, no decision made, no code written. Written at the owner's request to
scan https://xmrbazaar.com/ and judge whether/how it could connect to the Delivery Hub and be
operated by an AI agent. Not an ADR — promote the relevant parts into `ADR.md` if the owner
decides to build any of this.

**Method.** Two scripted reads of the live public site on 2026-12-06 (homepage, FAQ, terms,
robots.txt) via a fetch agent; no crawl, no account created, no login attempted, no load beyond a
handful of GET requests. XmrBazaar publishes no API or developer docs, so this is everything a
prospective integrator can learn without registering. Treat page counts/figures as a snapshot.

## 1. What XmrBazaar is

A peer-to-peer marketplace priced and paid in Monero (XMR): goods, services, freelance jobs,
housing, businesses, XMR↔cash exchange offers and auctions. Public counters at scan time: 14,506+
users, 19,704+ listings since launch, 7,624+ orders. It is explicitly "still in beta"; the escrow
code "may still have bugs" (its own terms). It is not affiliated with us and has no partner/API
program.

## 2. Site structure (as scanned)

| Area | URL pattern | Notes |
|---|---|---|
| Home | `/` | Featured/boosted listings |
| Search / categories | `/search/`, `/search-category/{slug}/` | `sell-product`, `buy-product`, `sell-service` (freelance), `buy-service` (jobs), `accommodation`, `list-business`, `sell-exchange`, `buy-exchange`, `sell-auction`, `sell-digital-download`, plus ~15 goods categories (electronics, art, metals, "proxy merchants", …) |
| Listing detail | `/listing/{id}/` | Price, escrow/bond badge, seller |
| Seller profile | `/user/{name}/` | Ratings, badges ("Top Seller", "Mediator", "Donor") |
| Mediators | `/search-mediators/` | Third-party dispute arbiters, are ordinary users, not staff |
| New listing | `/new-listing/` | Free to post |
| Forum / trollbox | `/forum/` | Public chat — **bots explicitly banned here**, see §4 |
| Map, fundraiser, FAQ, terms, changelog | `/map/`, `/fundraiser/`, `/faq/`, `/terms/`, `/changelog/` | |

No `/api/`, `/developers/`, `/docs/`, or webhook mentions found anywhere.

## 3. Mechanics that matter for any integration

- **No API.** Every interaction is server-rendered HTML through a logged-in browser session.
  Anything automated means driving the actual web UI (e.g. a headless browser), not calling an
  endpoint.
- **Escrow is client-side multisig, not a platform-held balance.** XmrBazaar states it "never
  handles funds and is not a counterparty or custodian." For escrowed orders, buyer, seller and
  mediator form a 2-of-3 Monero multisig wallet *generated in the browser*; the private key
  material never reaches the server. Payout needs two of the three parties to sign (buyer+seller
  on success, buyer+mediator or seller+mediator on a dispute). This is real wallet cryptography a
  server-side bot would have to reimplement correctly — not a form you can submit.
  - **Direct ("uninsured") payment** skips all of that: the seller just gives their own XMR
    address, money moves on-chain, XmrBazaar is not involved in the payment leg at all.
  - **Bonds** are a side market: a seller posts a bond with a bond-holder; if a mediator rules
    against the seller, the bond pays the buyer. Independent of our integration.
- **Registration** needs only a username and password. Placing orders or publishing listings
  needs the "automatic PGP messenger" (in-browser; a manual-PGP mode exists without JavaScript).
  No 2FA is offered.
- **No listed fees** beyond Monero's own network fee; mediators presumably take a cut of disputed
  escrow orders (not quantified in the FAQ).

## 4. Terms of service — hard constraints

- *"Users may not use AI agents, bots, or automated tools to post in the forum or trollbox."*
  Explicit, scoped to the forum/trollbox. Ordering/listing automation isn't named by this clause,
  but isn't endorsed either — the absence of any API or bot program is itself the signal.
- *"Users may not probe, scan, or test the vulnerability of the Site"* — violation is a permanent
  ban. `robots.txt` is `Allow: /` for everyone, which only covers crawling, not this clause. Plain
  reads of public pages (what this assessment did) stay well inside that line; anything that logs
  in and drives the UI programmatically, at any real frequency, starts to look like exactly what
  this clause is written to catch. **Ask the operator first if we ever want to go past read-only,
  low-rate, logged-in checks of our own account.**
- XmrBazaar can ban any account "at any time for any reason," and disclaims all liability; it is
  "AS IS" and beta. There is no SLA to build a dependency on.
- The high-risk/prohibited list (illegal goods, weapons, drugs, counterfeits, stolen property) is
  enforced at the operator's sole discretion. The marketplace also visibly carries listings for
  account/identity sales and "KYC & Verification" services, which sit close to the product
  category we already sell (Telegram accounts) — see §6's reputational note.

## 5. Fit with the Delivery Hub

Our product (ADR-009) is one-time-link delivery of digital goods (PGP key+passphrase bundles,
Telegram accounts, webhook/bot actions) with its own stock, product, job and audit model. XmrBazaar
is a listings-and-escrow *marketplace*, not a delivery mechanism — it would only ever be a sales
channel in front of our existing fulfillment, never a replacement for `app/services/delivery.py`,
the stock model, or the one-time link. The two systems share no data model, no auth, and (by
design, on XmrBazaar's side) no API to connect them with.

## 6. Integration options, from safest to most speculative

| # | Option | What it would take | AI-agent-operable? | Risk/effort |
|---|---|---|---|---|
| A | **List manually, fulfill through our own hub.** An operator posts a listing by hand, accepts direct or escrowed XMR payment, and once paid creates a Delivery Hub link as usual. | Nothing — zero code. Only process: add "accept XMR, fulfil via one-time link" to the owner's manual. | No — posting/pricing judgement, and it's a one-off per listing | Lowest |
| B | **Independent on-chain payment watcher.** For *direct* (uninsured) orders, point buyers at our own `monero-wallet-rpc`-watched address with a payment ID; a new job type confirms the on-chain payment and only then issues the link — this never touches xmrbazaar.com at all, it only needs a buyer to have placed an order there. | A new `@handler` job + wallet RPC client, same shape as existing jobs in `app/jobs/handlers.py`. | Yes, safely — it watches our own wallet, not their site | Low–medium, and the only piece genuinely worth automating |
| C | **Low-rate, logged-in polling of our own inbox/orders page.** Detect "a buyer placed an order" without a human checking the site, by periodically reading our own seller account's order/message pages (screen-scraping, since there's no API) and decrypting PGP messages with our own key. | Headless-browser session handling, HTML scraping that breaks on every site redesign, and a judgment call against the anti-"probe/scan/test" clause at any real polling frequency. | Only as a narrow, low-frequency, read-only check — not as a general agent | Medium, ToS-grey, fragile |
| D | **A full transacting agent** (logs in, places/accepts orders, signs multisig payouts, replies to buyers in the forum). | Reimplementing their client-side multisig wallet crypto server-side, holding private key material in an automated process, and forum automation that the terms ban outright. | **No.** Explicit ToS violation for the forum part; the escrow part means an unattended process holding Monero key shares and making irreversible blockchain-signing decisions. | High risk either way — not recommended at any effort level |
| E | **AI-drafted listing copy**, written in our panel (reusing the i18n pattern) for a human to paste into XmrBazaar's own "New Listing" form. | A small content-generation helper, no network contact with xmrbazaar.com. | Yes — it never touches their site, a human still posts it | Lowest |
| F | **Register as a "Mediator."** Dispute arbitration earns a cut but means holding one share of other people's multisig keys and making binding judgment calls on real disputes. | A human-trust role by design. | **No** — do not delegate private-key custody or dispute judgment to an agent | Not a fit regardless of effort |

**Reading of the options:** the only pieces that are both genuinely automatable and clearly inside
XmrBazaar's rules are B (money arrives on our own infrastructure, independent of their UI) and E
(content assistance that never touches their site). Everything that requires an agent to *act* on
xmrbazaar.com itself (C, D, F) either conflicts with the terms, requires holding cryptographic key
material in an unattended process, or both.

## 7. Open questions for the owner, before any of this is built

1. Do we actually want to accept Monero as a payment method in the Delivery Hub at all (new
   product/price dimension, wallet custody, accounting)? Option B only makes sense if yes.
2. Selling Telegram accounts next to that marketplace's own account/KYC-adjacent listings is a
   reputational and possibly jurisdictional question, independent of any technical plan — worth a
   deliberate answer, not an implicit one via "we listed something."
3. Is a one-off e-mail to the XmrBazaar operator (asking about a bot/API exception) worth sending
   before considering option C, given the "probe, scan, or test" ban has no listed exceptions?
4. If the answer to #1 is yes, option B (on-chain watcher) is the only piece worth scoping as a
   real implementation task — everything else here stays manual or content-assist only.
