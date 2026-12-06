"""Minimal Delivery Hub webhook receiver (Flask). Run: HUB_WEBHOOK_SECRET=... flask --app receiver_flask run

Verifies X-Hub-Signature over "<timestamp>.<raw body>", rejects stale timestamps, and is idempotent on
X-Hub-Delivery so a retried action never issues a second licence.
"""
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time

from flask import Flask, abort, jsonify, request

SECRET = os.environ["HUB_WEBHOOK_SECRET"].encode()
MAX_SKEW_SECONDS = 300
DB_PATH = os.environ.get("RECEIVER_DB", "deliveries.sqlite3")

app = Flask(__name__)


def verify(raw_body: bytes, timestamp: str, signature: str, now: float | None = None) -> bool:
    if not timestamp.isdigit() or not signature.startswith("sha256="):
        return False
    if abs((now or time.time()) - int(timestamp)) > MAX_SKEW_SECONDS:
        return False
    expected = hmac.new(SECRET, timestamp.encode() + b"." + raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.removeprefix("sha256="))


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.execute("CREATE TABLE IF NOT EXISTS deliveries (delivery TEXT PRIMARY KEY, reply TEXT NOT NULL)")
    return conn


def issue_licence(event: dict) -> str:
    """Replace with your own licence logic. Must not log the licence."""
    return "-".join(secrets.token_hex(2).upper() for _ in range(4))


@app.post("/hub/delivery")
def hub_delivery():
    raw = request.get_data(cache=False)  # raw bytes, before any JSON parsing
    if not verify(raw, request.headers.get("X-Hub-Timestamp", ""), request.headers.get("X-Hub-Signature", "")):
        abort(401)
    delivery = request.headers.get("X-Hub-Delivery", "")
    event = json.loads(raw)
    if event.get("event") != "delivery.claimed" or not delivery:
        abort(400)
    with _db() as conn:
        row = conn.execute("SELECT reply FROM deliveries WHERE delivery = ?", (delivery,)).fetchone()
        if row is None:
            reply = json.dumps({"buyer_message": f"Licence key: {issue_licence(event)}"})
            # INSERT OR IGNORE + re-read: two concurrent retries still return one licence.
            conn.execute("INSERT OR IGNORE INTO deliveries (delivery, reply) VALUES (?, ?)", (delivery, reply))
            row = conn.execute("SELECT reply FROM deliveries WHERE delivery = ?", (delivery,)).fetchone()
    return jsonify(json.loads(row[0]))
