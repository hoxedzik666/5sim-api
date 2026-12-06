# Handling complaints

1. Get the order number from the buyer. Find the link: Links → filter or search by note.
2. Read its status and history (link detail + Audit log entries for that link):
   `link.created`, `link.opened`, `link.claimed`, `link.delivered`, `link.viewed`,
   `link.key_downloaded`, `action.succeeded` / `action.failed`, `link.revoked`, `link.expired`.
3. Decide:

| Status | History shows | Do |
|---|---|---|
| active | opened, never claimed | ask the buyer to press Claim; extend if close to expiry |
| active, expired time | — | extend, or wait for `links.expire` and create a new link |
| expired / revoked | — | create a new link (pool stock was released back) |
| delivered | claimed + viewed/downloaded | goods were handed out; if the buyer lost them within retention, an admin may reveal the item and resend through a safe channel, or create a new link with new stock |
| delivered | claimed, no views | buyer likely claimed in another browser or blocks cookies; same as above |
| delivered | action.failed | Jobs → retry the failed job; the buyer's goods are not affected |

4. Never send the passphrase and the key through the same channel when resending by hand.
5. After retention (default 14 days) the secret is gone: only a new link with new stock helps.
