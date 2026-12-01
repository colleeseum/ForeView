# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

from dataclasses import dataclass

from domain.money import from_cents


@dataclass(frozen=True, slots=True)
class ReconciliationCheckpoint:
    """A period of an account's ledger confirmed against a statement or known balance.

    ``net_change_cents`` and ``transaction_count`` describe the ledger for the period
    when it was reconciled, so a later change to the period can be detected.
    """

    id: int
    account_id: int
    period_start: str | None
    reconciled_through: str
    closing_balance_cents: int
    net_change_cents: int
    transaction_count: int
    source: str
    status: str
    difference_cents: int | None
    created_at: str

    RECONCILED = "reconciled"
    NEEDS_REVIEW = "needs_review"
    SUPERSEDED = "superseded"

    @property
    def closing_balance(self) -> float:
        return float(from_cents(self.closing_balance_cents))

    @property
    def net_change(self) -> float:
        return float(from_cents(self.net_change_cents))

    @property
    def difference(self) -> float | None:
        if self.difference_cents is None:
            return None
        return float(from_cents(self.difference_cents))
