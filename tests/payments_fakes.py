"""In-process substitutes for payment tests. Neither binds a port or opens a socket."""
from __future__ import annotations

from dataclasses import dataclass, field
from io import BytesIO

import requests
from requests.adapters import BaseAdapter
from urllib3.response import HTTPResponse

from app.services.payments import ProviderUnavailable
from app.services.payments.providers.base import ProviderHealth, ProviderInvoice, ProviderInvoiceState


@dataclass
class FakeProvider:
    """Supply a result or exception for each provider operation in orchestration tests."""

    id: str = "moneropay"
    invoice: ProviderInvoice | Exception = field(default_factory=lambda: ProviderUnavailable("fake_invoice_unset"))
    states: dict[str, ProviderInvoiceState | Exception] = field(default_factory=dict)
    health: ProviderHealth = field(default_factory=lambda: ProviderHealth(healthy=False))
    creates: list[tuple[int, str]] = field(default_factory=list)
    lookups: list[str] = field(default_factory=list)

    def create_invoice(self, *, amount_atomic: int, reference: str) -> ProviderInvoice:
        self.creates.append((amount_atomic, reference))
        if isinstance(self.invoice, Exception):
            raise self.invoice
        return self.invoice

    def get_invoice(self, external_id: str) -> ProviderInvoiceState:
        self.lookups.append(external_id)
        outcome = self.states.get(external_id)
        if outcome is None:
            raise ProviderUnavailable("fake_state_unset")
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def check_health(self) -> ProviderHealth:
        return self.health


class FakeMoneroPayTransport(BaseAdapter):
    """Run the real Requests session and redirect handling without opening a socket."""

    def __init__(self):
        self.calls = []
        self.status = 200
        self.headers = {"Content-Type": "application/json"}
        self.body = b'{"ok": true}'
        self.raw = None

    def send(self, request, **kwargs):
        self.calls.append((request, kwargs))
        self.raw = HTTPResponse(body=BytesIO(self.body), preload_content=False)
        response = requests.Response()
        response.status_code = self.status
        response.headers = requests.structures.CaseInsensitiveDict(self.headers)
        response.raw = self.raw
        response.request = request
        response.url = request.url
        return response

    def close(self):
        pass
