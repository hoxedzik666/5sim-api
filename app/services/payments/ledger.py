"""Append-only, double-entry postings in the caller's transaction."""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Literal, cast, get_args

from sqlalchemy import Table, func, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.extensions import db
from app.models import LedgerEntry, LedgerJournal
from app.services.payments import LedgerError

Account = Literal["customer_receipts", "suspense", "revenue", "refund_liability", "write_off"]
_ACCOUNTS = get_args(Account)
_KEY_PREFIX = re.compile(r"^(receipt|settle|overpay|extra|refund_due|refund_sent|manual|reject):")
_MIN_ATOMIC = -(2**63)
_MAX_ATOMIC = 2**63 - 1


@dataclass(frozen=True)
class LedgerOp:
    idem_key: str
    kind: str
    entries: tuple[tuple[Account, int], ...]
    invoice_id: int | None
    order_id: int
    tx_hash: str | None = None
    memo: str = ""


def _validate(op: LedgerOp) -> None:
    if not isinstance(op.idem_key, str) or len(op.idem_key) > 160 or not _KEY_PREFIX.match(op.idem_key):
        raise LedgerError("invalid_idem_key")
    if len(op.entries) < 2:
        raise LedgerError("too_few_entries")

    total = 0
    for account, amount in op.entries:
        if account not in _ACCOUNTS:
            raise LedgerError("invalid_account")
        if not isinstance(amount, int) or isinstance(amount, bool) or amount == 0 or not _MIN_ATOMIC <= amount <= _MAX_ATOMIC:
            raise LedgerError("invalid_amount")
        total += amount
    if total != 0:
        raise LedgerError("unbalanced_journal")


def post(op: LedgerOp, *, created_by: int | None = None) -> uuid.UUID | None:
    """Write one balanced journal and return its ID, or None for a duplicate key.

    The caller owns the transaction, including commit and rollback.
    """
    _validate(op)
    header = (
        pg_insert(cast(Table, LedgerJournal.__table__))
        .values(
            idem_key=op.idem_key,
            kind=op.kind,
            invoice_id=op.invoice_id,
            order_id=op.order_id,
            tx_hash=op.tx_hash,
            memo=op.memo,
            created_by=created_by,
        )
        .on_conflict_do_nothing(index_elements=[LedgerJournal.idem_key])
        .returning(LedgerJournal.id)
    )
    journal_id = db.session.execute(header).scalar_one_or_none()
    if journal_id is None:
        return None

    db.session.execute(insert(cast(Table, LedgerEntry.__table__)), [
        {"journal_id": journal_id, "account": account, "amount_atomic": amount}
        for account, amount in op.entries
    ])
    return journal_id


def balance(account: Account, *, invoice_id: int | None = None, order_id: int | None = None) -> int:
    """Return the signed total in atomic units with optional invoice and order filters."""
    statement = (
        select(func.sum(LedgerEntry.amount_atomic))
        .join(LedgerJournal, LedgerJournal.id == LedgerEntry.journal_id)
        .where(LedgerEntry.account == account)
    )
    if invoice_id is not None:
        statement = statement.where(LedgerJournal.invoice_id == invoice_id)
    if order_id is not None:
        statement = statement.where(LedgerJournal.order_id == order_id)

    # PostgreSQL SUM(bigint) returns numeric, which can exceed bigint.
    total = db.session.execute(statement).scalar_one()
    return int(total) if total is not None else 0


def suspense_credit(invoice_id: int) -> int:
    return -balance("suspense", invoice_id=invoice_id)


def refund_liability_credit(order_id: int) -> int:
    return -balance("refund_liability", order_id=order_id)
