"""Normalized provider values. Only orchestration jobs call a concrete provider."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True)
class ProviderInvoice:
    external_id: str
    address: str
    subaddr_index: int | None = None


@dataclass(frozen=True)
class ProviderTx:
    tx_hash: str
    address: str
    amount_atomic: int
    confirmations: int
    height: int | None = None
    block_timestamp: datetime | None = None
    unlock_time: int = 0
    locked: bool = True
    double_spend_seen: bool = False


@dataclass(frozen=True)
class ProviderInvoiceState:
    address: str
    transactions: tuple[ProviderTx, ...]


@dataclass(frozen=True)
class ProviderHealth:
    healthy: bool
    wallet_height: int | None = None


class PaymentProvider(Protocol):
    id: str

    def create_invoice(self, *, amount_atomic: int, reference: str) -> ProviderInvoice: ...
    def get_invoice(self, external_id: str) -> ProviderInvoiceState: ...
    def check_health(self) -> ProviderHealth: ...
