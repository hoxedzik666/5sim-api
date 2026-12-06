"""5SIM API client for buying virtual phone numbers (Stage D)."""
import logging

import requests as _requests

log = logging.getLogger(__name__)
_BASE = "https://5sim.net/v1"


class FiveSimClient:
    def __init__(self, api_key: str) -> None:
        self._s = _requests.Session()
        self._s.headers.update({"Authorization": f"Bearer {api_key}", "Accept": "application/json"})

    def buy_number(self, country: str, operator: str, product: str = "telegram") -> dict:
        r = self._s.get(f"{_BASE}/user/buy/activation/{country}/{operator}/{product}", timeout=15)
        r.raise_for_status()
        return r.json()

    def check_order(self, order_id: int) -> dict:
        r = self._s.get(f"{_BASE}/user/check/{order_id}", timeout=15)
        r.raise_for_status()
        return r.json()

    def finish_order(self, order_id: int) -> None:
        try:
            self._s.get(f"{_BASE}/user/finish/{order_id}", timeout=10)
        except Exception:
            log.warning("finish_order %s failed (non-fatal)", order_id)

    def cancel_order(self, order_id: int) -> None:
        try:
            self._s.get(f"{_BASE}/user/cancel/{order_id}", timeout=10)
        except Exception:
            log.warning("cancel_order %s failed (non-fatal)", order_id)
