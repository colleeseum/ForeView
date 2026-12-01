# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field

from domain.account import Account
from domain.import_batch import ImportBatch
from domain.reconciliation_checkpoint import ReconciliationCheckpoint
from domain.transaction_analysis_ledger_row import TransactionAnalysisLedgerRow


@dataclass(frozen=True, slots=True)
class TransactionAnalysisSnapshot:
    """Single committed read view, closed before analysis returns to the caller."""

    account: Account = field(repr=False)
    existing_batch: ImportBatch | None = field(repr=False)
    ledger: tuple[TransactionAnalysisLedgerRow, ...] = field(repr=False)
    checkpoints: tuple[ReconciliationCheckpoint, ...] = field(repr=False)
