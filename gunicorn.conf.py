"""Gunicorn settings for the web container (loaded with `--config gunicorn.conf.py`).

The access log must never contain a buyer token: anyone who reads the container logs could otherwise
claim the goods (`/d/<token>`, delivery link) or act on an order (`/o/<token>`, order page, including
`/o/<token>/refund-address` and `/o/<token>/cancel`). `RedactingLogger` replaces the token in the
request line, path and referer before the line is written, keeping the `/d/` or `/o/` prefix.
Prefixes match case-insensitively so a mistyped `/O/<token>` does not leak either.
"""
import re

from gunicorn.glogging import Logger

bind = "0.0.0.0:5000"
workers = 3
threads = 2
timeout = 60
accesslog = "-"

# Buyer-token paths: `/d/<token>` (delivery link) and `/o/<token>` (order page). Group 1 keeps the prefix.
_DELIVERY_TOKEN = re.compile(r"(/[do]/)[^/?#\s\"]+", re.IGNORECASE)


def redact_delivery_tokens(value: str) -> str:
    return _DELIVERY_TOKEN.sub(r"\1<redacted>", value)


class RedactingLogger(Logger):
    def atoms(self, resp, req, environ, request_time):
        atoms = super().atoms(resp, req, environ, request_time)
        for key in ("r", "U", "f", "{referer}i"):  # request line, path, referer (both spellings)
            value = atoms.get(key)
            if isinstance(value, str):
                atoms[key] = redact_delivery_tokens(value)
        return atoms


logger_class = RedactingLogger
