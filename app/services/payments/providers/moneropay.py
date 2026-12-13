"""Receive-only adapter for MoneroPay v2.8.1 and a deployment-gated watch-only wallet."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from flask import current_app

from app.services.outbound import provider_request
from app.services.payments import ProviderContractError, ProviderUnavailable, policy
from app.services.payments.providers.base import ProviderHealth, ProviderInvoice, ProviderInvoiceState, ProviderTx
from app.services.providers import MONEROPAY_ID

_MAX_ATOMIC = 2**63 - 1
_MAX_CONFIRMATIONS = 2**31 - 1
_BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_SUBADDRESS = re.compile(r"[1-9A-HJ-NP-Za-km-z]{95}")
_SUBADDRESS_PREFIX = {"mainnet": 42, "testnet": 63, "stagenet": 36}
_TX_HASH = re.compile(r"[a-fA-F0-9]{64}")
_REFERENCE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


def _subaddress(value: Any) -> str:
    if not isinstance(value, str) or not _SUBADDRESS.fullmatch(value):
        raise ProviderContractError("invalid_subaddress")
    # Monero uses 11 base58 characters per eight decoded bytes, with a five-byte final block.
    # The first decoded byte determines the address kind and network.
    network = current_app.config.get("MONERO_NETWORK")
    if not isinstance(network, str) or network not in _SUBADDRESS_PREFIX:
        raise ProviderContractError("invalid_monero_network")
    prefix = _SUBADDRESS_PREFIX[network]
    for offset in range(0, len(value), 11):
        decoded = 0
        for digit in value[offset:offset + 11]:
            decoded = decoded * 58 + _BASE58.index(digit)
        if decoded >= (2**64 if offset < 88 else 2**40):
            raise ProviderContractError("invalid_subaddress")
        if offset == 0 and decoded >> 56 != prefix:
            raise ProviderContractError("invalid_subaddress")
    return value


def _integer(value: Any, code: str, *, minimum: int = 0, maximum: int = _MAX_ATOMIC) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ProviderContractError(code)
    return value


def _boolean(value: Any, code: str) -> bool:
    if type(value) is not bool:
        raise ProviderContractError(code)
    return value


def _timestamp(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str) and _TIMESTAMP.fullmatch(value):
        try:
            return datetime.fromisoformat(value).astimezone(timezone.utc)
        except (ValueError, OverflowError):
            pass
    raise ProviderContractError("invalid_timestamp")


def _transaction(value: Any, address: str) -> ProviderTx:
    if not isinstance(value, dict):
        raise ProviderContractError("invalid_transaction")
    tx_hash = value.get("tx_hash")
    if not isinstance(tx_hash, str) or not _TX_HASH.fullmatch(tx_hash):
        raise ProviderContractError("invalid_tx_hash")
    if "address" in value and value["address"] != address:
        raise ProviderContractError("address_mismatch")
    confirmations = _integer(value.get("confirmations"), "invalid_confirmations", maximum=_MAX_CONFIRMATIONS)
    height = value.get("height")
    if height is not None or confirmations:
        height = _integer(height, "invalid_height", minimum=int(confirmations > 0))
    timestamp = _timestamp(value.get("timestamp"))
    locked = _boolean(value.get("locked"), "invalid_locked")
    if not locked and confirmations < 10:
        raise ProviderContractError("inconsistent_lock_state")
    return ProviderTx(
        tx_hash=tx_hash.lower(), address=address,
        amount_atomic=_integer(value.get("amount"), "invalid_amount"), confirmations=confirmations,
        height=height if confirmations else None, block_timestamp=timestamp if confirmations else None,
        unlock_time=_integer(value.get("unlock_time"), "invalid_unlock_time"), locked=locked,
        double_spend_seen=_boolean(value.get("double_spend_seen"), "invalid_double_spend"),
    )


class MoneroPay:
    id = MONEROPAY_ID

    def create_invoice(self, *, amount_atomic: int, reference: str) -> ProviderInvoice:
        policy.ensure_enabled()
        amount = _integer(amount_atomic, "invalid_amount", minimum=1)
        if not isinstance(reference, str) or not _REFERENCE.fullmatch(reference):
            raise ProviderContractError("invalid_reference")
        result = provider_request("POST", "/receive", payload={"amount": amount, "description": reference})
        if _integer(result.get("amount"), "invalid_amount", minimum=1) != amount:
            raise ProviderContractError("amount_mismatch")
        address = _subaddress(result.get("address"))
        return ProviderInvoice(external_id=address, address=address)

    def get_invoice(self, external_id: str) -> ProviderInvoiceState:
        address = _subaddress(external_id)
        result = provider_request("GET", f"/receive/{address}")
        if "address" in result and result["address"] != address:
            raise ProviderContractError("address_mismatch")
        if "transactions" not in result:
            raise ProviderContractError("invalid_transactions")
        transactions = result["transactions"]
        if transactions is None:
            # The tagged Go implementation marshals its nil slice as null when it has no transfers.
            return ProviderInvoiceState(address, ())
        if not isinstance(transactions, list):
            raise ProviderContractError("invalid_transactions")
        return ProviderInvoiceState(address, tuple(_transaction(item, address) for item in transactions))

    def check_health(self) -> ProviderHealth:
        try:
            result = provider_request("GET", "/health")
        except ProviderUnavailable as error:
            if error.code == "provider_unhealthy":
                return ProviderHealth(healthy=False)
            raise
        services = result.get("services")
        if type(result.get("status")) is not int or result["status"] != 200 or not isinstance(services, dict):
            raise ProviderContractError("invalid_health")
        wallet = _boolean(services.get("walletrpc"), "invalid_health")
        sqlite = _boolean(services.get("sqlite", False), "invalid_health")
        postgres = _boolean(services.get("postgresql", False), "invalid_health")
        if not wallet or sqlite == postgres:
            raise ProviderContractError("invalid_health")
        # v2.8.1 reports connectivity and refresh only. The wallet container enforces watch-only.
        return ProviderHealth(healthy=True)
