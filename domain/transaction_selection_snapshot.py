# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field

from domain.import_batch import ImportBatch
from domain.statement_reconciliation import StatementReconciliation
from domain.transaction_account_snapshot import TransactionAccountSnapshot


@dataclass(frozen=True, slots=True)
class TransactionSelectionSnapshot:
    """Committed inputs for the selected account and any stored repeat targets."""

    selected: TransactionAccountSnapshot = field(repr=False)
    related: tuple[TransactionAccountSnapshot, ...] = field(repr=False)
    batches: tuple[tuple[str, ImportBatch | None], ...] = field(repr=False)
    repeat_reconciliations: tuple[tuple[int, StatementReconciliation | None], ...] = field(
        repr=False
    )
    selected_reconciliations: tuple[StatementReconciliation, ...] = field(repr=False)
    statement_sources: tuple[str, ...]
