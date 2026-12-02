# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from collections import Counter
from collections.abc import Iterable

from domain.calendar_date import canonical_date_or_stored, parse_calendar_date
from domain.reconciliation_checkpoint import ReconciliationCheckpoint
from domain.transaction_analysis_ledger_row import TransactionAnalysisLedgerRow
from ingestion.analysis.transaction_row_analysis import TransactionRowAnalysis
from ingestion.parsing.parsed_transaction import ParsedTransaction


def analyse_occurrences(
    rows: Iterable[ParsedTransaction],
    ledger: Iterable[TransactionAnalysisLedgerRow],
    checkpoints: Iterable[ReconciliationCheckpoint],
    *,
    match_calendar_dates: bool = True,
    match_transaction_type: bool = False,
) -> tuple[tuple[TransactionRowAnalysis, ...], str | None]:
    """Match occurrences against the ledger as it stood before the import leg."""
    counts: Counter[tuple[object, ...]] = Counter()
    for stored in ledger:
        base = (
            canonical_date_or_stored(stored.transaction_date)
            if match_calendar_dates
            else stored.transaction_date,
            stored.amount_cents,
            stored.transaction_type if match_transaction_type else stored.description,
        )
        counts[base] += 1
        counts[(*base, stored.balance_after_cents)] += 1
    checkpoint_dates = [
        day
        for checkpoint in checkpoints
        if (day := parse_calendar_date(checkpoint.reconciled_through)) is not None
    ]
    lock_date = max(checkpoint_dates, default=None)
    locked_through = lock_date.isoformat() if lock_date is not None else None
    decisions = []
    for row in rows:
        key: tuple[object, ...] = (
            row.transaction_date,
            row.amount_cents,
            row.transaction_type if match_transaction_type else row.description,
        )
        if row.source_balance_cents is not None:
            key = (*key, row.source_balance_cents)
        duplicate = counts[key] > 0
        if duplicate:
            counts[key] -= 1
        enters = (
            not duplicate and locked_through is not None and row.transaction_date <= locked_through
        )
        decisions.append(TransactionRowAnalysis(row, duplicate, enters))
    return tuple(decisions), locked_through
