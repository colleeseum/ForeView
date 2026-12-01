# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

from dataclasses import dataclass

from domain.money import from_cents


def _dollars(cents: int | None) -> float | None:
    return None if cents is None else float(from_cents(cents))


@dataclass(frozen=True, slots=True)
class StatementReconciliation:
    """One immutable comparison between a statement and imported transactions."""

    id: int
    account_id: int
    import_batch_id: int
    statement_start: str
    statement_end: str
    opening_balance_cents: int | None
    closing_balance_cents: int | None
    statement_deposits_cents: int | None
    statement_withdrawals_cents: int | None
    csv_transaction_count: int
    csv_net_change_cents: int | None
    difference_cents: int | None
    status: str
    created_at: str

    @property
    def opening_balance(self) -> float | None:
        return _dollars(self.opening_balance_cents)

    @property
    def closing_balance(self) -> float | None:
        return _dollars(self.closing_balance_cents)

    @property
    def statement_deposits(self) -> float | None:
        return _dollars(self.statement_deposits_cents)

    @property
    def statement_withdrawals(self) -> float | None:
        return _dollars(self.statement_withdrawals_cents)

    @property
    def csv_net_change(self) -> float | None:
        return _dollars(self.csv_net_change_cents)

    @property
    def difference(self) -> float | None:
        return _dollars(self.difference_cents)
