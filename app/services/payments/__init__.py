"""XMR payments (docs/superpowers/specs/xmr/01-backend-data-model-and-services.md §3).

This module holds only the package exceptions (01 §3.0 point 5), so that the policy, ledger and
verification modules can be built in parallel without sharing a file. HTTP and bot layers map them to
`ApiError` with an i18n error code. Exception arguments are short codes or status names: never an
address, a full tx hash, a token or a provider's raw message.
"""
from __future__ import annotations


class PaymentsError(Exception):
    """Base class of the payments package errors."""


class PaymentsDisabled(PaymentsError):
    """Payments are switched off (configuration or the admin setting)."""


class _CodedError(PaymentsError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class RateUnavailable(PaymentsError):
    """No usable XMR/USD rate (missing, stale or held after a jump)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ProviderUnavailable(_CodedError):
    """The payment provider could not be reached or answered with a transient error."""


class ProviderContractError(_CodedError):
    """The provider answered outside its contract (unexpected fields, types or values)."""


class LedgerError(_CodedError):
    """A ledger posting was refused (unbalanced journal, unknown account, duplicate key, ...)."""


class LimitExceeded(_CodedError):
    """A customer, product or global limit would be exceeded."""


class IllegalTransition(PaymentsError):
    """A status change that is not in the transition table of the entity."""

    def __init__(self, entity: str, frm: str, to: str) -> None:
        super().__init__(f"{entity}: {frm} -> {to}")
        self.entity = entity
        self.frm = frm
        self.to = to


__all__ = [
    "IllegalTransition", "LedgerError", "LimitExceeded", "PaymentsDisabled", "PaymentsError",
    "ProviderContractError", "ProviderUnavailable", "RateUnavailable",
]
