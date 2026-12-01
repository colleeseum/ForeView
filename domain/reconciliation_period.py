# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Read-only reconciliation calculations over committed or proposed ledger rows."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date
from decimal import Decimal
from typing import TypeAlias

from domain.calendar_date import parse_calendar_date
from domain.reconciliation_checkpoint import ReconciliationCheckpoint

DatedAmount: TypeAlias = tuple[str, int]


def period_totals_cents(
    ledger: Iterable[DatedAmount], start: date | None, end: date
) -> tuple[int, int]:
    """Return the net cents and row count within the inclusive calendar period."""
    total_cents = Decimal(0)
    count = 0
    for stored_date, amount_cents in ledger:
        day = parse_calendar_date(stored_date)
        if day is not None and (start is None or start <= day) and day <= end:
            total_cents += amount_cents
            count += 1
    return int(total_cents), count


def plan_checkpoint_reviews(
    checkpoints: Iterable[ReconciliationCheckpoint],
    ledger: Sequence[DatedAmount],
    changed_dates: Iterable[str],
) -> tuple[tuple[int, int], ...]:
    """Return (checkpoint ID, difference cents) for periods that now need review.

    The ledger includes the proposed changes. A count change can require review
    even when the net change is zero. Malformed legacy dates cannot establish a
    period or contribute to its ledger totals.
    """
    changed_days = {
        day for value in changed_dates if (day := parse_calendar_date(value)) is not None
    }
    updates: list[tuple[int, int]] = []
    for checkpoint in checkpoints:
        if checkpoint.status == ReconciliationCheckpoint.SUPERSEDED:
            continue
        end = parse_calendar_date(checkpoint.reconciled_through)
        if end is None:
            continue
        start = None
        if checkpoint.period_start is not None:
            start = parse_calendar_date(checkpoint.period_start)
            if start is None:
                continue
        if not any((start is None or start <= day) and day <= end for day in changed_days):
            continue
        net_cents, count = period_totals_cents(ledger, start, end)
        if (net_cents, count) != (checkpoint.net_change_cents, checkpoint.transaction_count):
            difference_cents = int(Decimal(net_cents) - checkpoint.net_change_cents)
            updates.append((checkpoint.id, difference_cents))
    return tuple(updates)


def superseded_checkpoint_ids(
    checkpoints: Iterable[ReconciliationCheckpoint],
    start: date | None,
    end: date,
) -> tuple[int, ...]:
    """Find active checkpoints whose end falls inside the new reconciliation."""
    return tuple(
        checkpoint.id
        for checkpoint in checkpoints
        if (day := parse_calendar_date(checkpoint.reconciled_through)) is not None
        and (start is None or start <= day)
        and day <= end
    )
