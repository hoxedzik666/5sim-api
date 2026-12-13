from __future__ import annotations

from datetime import datetime, timezone

import pytest
from flask import Flask

from app.services.payments import ProviderContractError, ProviderUnavailable
from app.services.payments.providers import moneropay

# Public subaddress from the upstream receive documentation, used as fixture data only.
ADDRESS = "84WsptnLmjTYQjm52SMkhQWsepprkcchNguxdyLkURTSW1WLo3tShTnCRvepijbc2X8GAKPGxJK9hfQhLHzoKSxh7y8Yqrg"
TX_HASH = "ab" * 32


@pytest.fixture
def adapter():
    app = Flask(__name__)
    app.config.update(PAYMENTS_ENABLED=True, MONERO_NETWORK="mainnet")
    with app.app_context():
        yield moneropay.MoneroPay()


def test_receive_creates_subaddress(adapter, monkeypatch):
    calls = []

    def request(method, path, **kwargs):
        calls.append((method, path, kwargs))
        return {"address": ADDRESS, "amount": 15, "description": "HB-7KQ2M9", "address_index": 23}

    monkeypatch.setattr(moneropay, "provider_request", request)
    invoice = adapter.create_invoice(amount_atomic=15, reference="HB-7KQ2M9")
    assert calls == [("POST", "/receive", {"payload": {"amount": 15, "description": "HB-7KQ2M9"}})]
    assert invoice.address == invoice.external_id == ADDRESS
    assert invoice.subaddr_index is None  # not a field of MoneroPay v2.8.1 POST /receive


def test_receive_rejects_mismatched_response_amount(adapter, monkeypatch):
    monkeypatch.setattr(moneropay, "provider_request", lambda *a, **k: {"address": ADDRESS, "amount": 16})
    with pytest.raises(ProviderContractError, match="amount_mismatch"):
        adapter.create_invoice(amount_atomic=15, reference="HB-7KQ2M9")


@pytest.mark.parametrize("address", ["/transfer", ADDRESS[:-1], "4" + ADDRESS[1:]])
def test_lookup_requires_subaddress_before_request(adapter, address):
    with pytest.raises(ProviderContractError, match="invalid_subaddress"):
        adapter.get_invoice(address)


def transfer(**overrides):
    return {
        "tx_hash": TX_HASH.upper(), "amount": 15, "confirmations": 10, "height": 2402648,
        "timestamp": "2022-07-11T19:19:05Z", "unlock_time": 0, "locked": False,
        "double_spend_seen": False, "fee": 4, **overrides,
    }


def test_get_invoice_normalises_allowlist(adapter, monkeypatch):
    def request(method, path):
        assert (method, path) == ("GET", f"/receive/{ADDRESS}")
        return {"transactions": [transfer()], "complete": True, "amount": {"covered": {"unlocked": 500}}}

    monkeypatch.setattr(moneropay, "provider_request", request)
    state = adapter.get_invoice(ADDRESS)
    (tx,) = state.transactions
    assert state.address == tx.address == ADDRESS
    assert tx.tx_hash == TX_HASH and tx.amount_atomic == 15
    assert tx.block_timestamp == datetime(2022, 7, 11, 19, 19, 5, tzinfo=timezone.utc)
    assert tx.locked is False and tx.double_spend_seen is False
    assert not hasattr(state, "complete") and not hasattr(tx, "fee")


@pytest.mark.parametrize("field", ["locked", "double_spend_seen", "unlock_time", "confirmations"])
def test_missing_safety_data_fails_closed(adapter, monkeypatch, field):
    tx = transfer()
    del tx[field]
    monkeypatch.setattr(moneropay, "provider_request", lambda *a: {"transactions": [tx]})
    with pytest.raises(ProviderContractError):
        adapter.get_invoice(ADDRESS)


@pytest.mark.parametrize("overrides", [
    {"amount": -1}, {"amount": True}, {"amount": 2**63}, {"amount": "15"}, {"tx_hash": "g" * 64},
    {"locked": "false"}, {"double_spend_seen": None}, {"timestamp": "2022-07-11T19:19:05"},
    {"confirmations": 2**31}, {"height": 0}, {"unlock_time": -1},
])
def test_get_invoice_rejects_malformed_transfer(adapter, monkeypatch, overrides):
    monkeypatch.setattr(moneropay, "provider_request", lambda *a: {"transactions": [transfer(**overrides)]})
    with pytest.raises(ProviderContractError):
        adapter.get_invoice(ADDRESS)


def test_get_invoice_accepts_go_nil_slice_and_never_uses_complete(adapter, monkeypatch):
    monkeypatch.setattr(moneropay, "provider_request", lambda *a: {"transactions": None, "complete": True})
    assert adapter.get_invoice(ADDRESS).transactions == ()
    monkeypatch.setattr(moneropay, "provider_request", lambda *a: {"complete": False})
    with pytest.raises(ProviderContractError, match="invalid_transactions"):
        adapter.get_invoice(ADDRESS)


def test_mempool_height_and_timestamp_are_not_block_evidence(adapter, monkeypatch):
    tx = transfer(confirmations=0, height=0, locked=True)
    monkeypatch.setattr(moneropay, "provider_request", lambda *a: {"transactions": [tx]})
    (result,) = adapter.get_invoice(ADDRESS).transactions
    assert result.height is None and result.block_timestamp is None and result.locked is True


def test_health_uses_actual_service_bits(adapter, monkeypatch):
    def request(method, path, **kwargs):
        assert (method, path, kwargs) == ("GET", "/health", {})
        return {"status": 200, "services": {"walletrpc": True, "sqlite": True}, "watch_only": True}

    monkeypatch.setattr(moneropay, "provider_request", request)
    assert adapter.check_health().healthy is True
    assert adapter.check_health().wallet_height is None


def test_health_503_is_unhealthy(adapter, monkeypatch):
    def unavailable(method, path):
        raise ProviderUnavailable("provider_unhealthy")

    monkeypatch.setattr(moneropay, "provider_request", unavailable)
    assert adapter.check_health().healthy is False
