"""Gunicorn settings for the web container (loaded with `--config gunicorn.conf.py`).

The access log must never contain a delivery-link token: anyone who reads the container logs could
otherwise claim the goods. `RedactingLogger` replaces `/d/<token>` in the request line, path and
referer before the line is written.
"""
import re

from gunicorn.glogging import Logger

bind = "0.0.0.0:5000"
workers = 3
threads = 2
timeout = 60
accesslog = "-"

_DELIVERY_TOKEN = re.compile(r"/d/[^/?#\s\"]+")


def redact_delivery_tokens(value: str) -> str:
    return _DELIVERY_TOKEN.sub("/d/<redacted>", value)


class RedactingLogger(Logger):
    def atoms(self, resp, req, environ, request_time):
        atoms = super().atoms(resp, req, environ, request_time)
        for key in ("r", "U", "f", "{referer}i"):  # request line, path, referer (both spellings)
            value = atoms.get(key)
            if isinstance(value, str):
                atoms[key] = redact_delivery_tokens(value)
        return atoms


logger_class = RedactingLogger
