# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Plan running balance updates for a stored or proposed account ledger."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from decimal import Decimal

from domain.balance_anchor import BalanceAnchor
from domain.balance_recalculation_row import BalanceRecalculationRow
from ingestion.raw_sources import has_bank_reported_balance


def plan_running_balances(
    anchor: BalanceAnchor,
    rows: Sequence[BalanceRecalculationRow],
    statement_sources: Collection[str],
) -> tuple[tuple[int, int], ...]:
    """Return (row ID, balance cents) updates for eligible rows in newest-first order.

    The caller supplies canonical dates and orders same-day rows by descending ID.
    A snapshot before the newest row cannot anchor the rebuild. A printed
    balance stays as supplied and anchors the walk for earlier rows.
    """
    if not rows or rows[0].transaction_date > anchor.snapshot_date:
        return ()

    running_cents = Decimal(anchor.amount_cents)
    updates = []
    for row in rows:
        if row.balance_after_cents is not None and has_bank_reported_balance(
            row.raw_data, statement_sources
        ):
            running_cents = Decimal(row.balance_after_cents)
        else:
            updates.append((row.id, int(running_cents)))
        running_cents -= row.amount_cents
    return tuple(updates)
