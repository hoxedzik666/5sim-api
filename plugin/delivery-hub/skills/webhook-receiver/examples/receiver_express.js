// Minimal Delivery Hub webhook receiver (Node.js 18+, Express 4). Run: HUB_WEBHOOK_SECRET=... node receiver_express.js
// Verifies X-Hub-Signature over "<timestamp>.<raw body>", rejects stale timestamps, idempotent on X-Hub-Delivery.
const crypto = require("node:crypto");
const express = require("express");

const SECRET = process.env.HUB_WEBHOOK_SECRET;
if (!SECRET) throw new Error("HUB_WEBHOOK_SECRET is required");
const MAX_SKEW_SECONDS = 300;
const replies = new Map(); // replace with a database table keyed by delivery id

function verify(rawBody, timestamp, signature, now = Date.now() / 1000) {
  if (!/^\d+$/.test(timestamp || "") || !(signature || "").startsWith("sha256=")) return false;
  if (Math.abs(now - Number(timestamp)) > MAX_SKEW_SECONDS) return false;
  const expected = crypto.createHmac("sha256", SECRET)
    .update(Buffer.concat([Buffer.from(timestamp + "."), rawBody])).digest("hex");
  const given = signature.slice("sha256=".length);
  return given.length === expected.length &&
    crypto.timingSafeEqual(Buffer.from(given), Buffer.from(expected));
}

function issueLicence(event) {
  // Replace with your own licence logic. Must not log the licence.
  return Array.from({ length: 4 }, () => crypto.randomBytes(2).toString("hex").toUpperCase()).join("-");
}

const app = express();
// Keep the raw bytes: the signature covers the body exactly as sent.
app.post("/hub/delivery", express.raw({ type: "application/json", limit: "64kb" }), (req, res) => {
  if (!verify(req.body, req.get("X-Hub-Timestamp"), req.get("X-Hub-Signature"))) return res.sendStatus(401);
  const delivery = req.get("X-Hub-Delivery");
  const event = JSON.parse(req.body.toString("utf8"));
  if (event.event !== "delivery.claimed" || !delivery) return res.sendStatus(400);
  if (!replies.has(delivery)) replies.set(delivery, { buyer_message: `Licence key: ${issueLicence(event)}` });
  res.json(replies.get(delivery));
});

app.listen(Number(process.env.PORT || 8080));
