---
name: webhook-receiver
description: >
  This skill should be used when the owner asks to "build a webhook receiver for the Delivery Hub",
  "verify the X-Hub-Signature", "check the webhook signature", "return a licence key from my
  server", "handle delivery.claimed events", "why does my webhook action fail", or needs server code
  (Python, Node.js, PHP) that receives the hub's signed delivery webhook.
metadata:
  version: "0.1.0"
---

# Delivery Hub webhook receiver

Write or review the server that receives the hub's `webhook` product action.

## Contract (what the hub sends)

`POST <endpoint base URL><action path>` with `Content-Type: application/json` and headers:

| Header | Value |
|---|---|
| `X-Hub-Timestamp` | Unix time in seconds, as a string |
| `X-Hub-Signature` | `sha256=` + hex HMAC-SHA256 of `"<timestamp>.<raw body>"` with the endpoint's secret |
| `X-Hub-Delivery` | `<link id>:<action id>`, identical on every retry of the same action |

Body:

```json
{"event": "delivery.claimed", "delivery_id": 42, "action_id": 3,
 "product": {"id": 7, "name": "App v1.4"}, "note": "order 1234", "claimed_at": "2026-12-06T10:00:00+00:00"}
```

Response handling by the hub:

- `2xx` = success. If the action has *show result* on and the reply is JSON with a non-empty
  string field `buyer_message`, that text (at most 2000 characters; the hub reads the first 8 KiB
  of the reply) is shown to the buyer and stored encrypted. Example reply:
  `{"buyer_message": "Licence key: ABCD-EFGH-IJKL"}`. Plain-text replies and other fields are
  ignored, so nothing else from the receiver reaches the buyer.
- `5xx`, `408`, `429` = retried with backoff (up to 5 attempts).
- other `4xx` and any redirect = permanent failure (visible in Jobs and the audit log).
- The hub refuses link-local / cloud-metadata destinations and does not follow redirects.

## Receiver requirements

1. Read the **raw** body bytes before JSON parsing; compute the HMAC over
   `timestamp + "." + raw_body`.
2. Compare with a constant-time function (`hmac.compare_digest`, `crypto.timingSafeEqual`,
   `hash_equals`).
3. Reject timestamps more than 5 minutes from the server clock (replay protection).
4. Make it idempotent on `X-Hub-Delivery`: store the result per delivery id and return the same
   reply on retries (never issue two licences for one delivery).
5. Answer within 10 seconds; do slow work asynchronously and return the stored result.
6. Keep the secret in an environment variable; never log it, the signature, or issued licences.
7. Serve over HTTPS.

Working examples: `examples/receiver_flask.py` (Python) and `examples/receiver_express.js`
(Node.js). Adapt them; keep the verification function unchanged.

## Debugging a failing action

Ask for the job's error text from the panel (Jobs → job detail; secrets are redacted there):

| Error | Cause |
|---|---|
| `webhook returned HTTP 401/403` | signature check failed: wrong secret, body re-serialised before hashing, or timestamp not included |
| `webhook returned HTTP 3xx (redirects are not followed)` | URL changed (http→https, trailing slash): set the final URL in the endpoint |
| `blocked_destination` | the address resolves to a link-local / metadata range |
| `missing_secret` | the endpoint has no signing secret; add one |
| timeouts | receiver slower than the hub's outbound timeout |
