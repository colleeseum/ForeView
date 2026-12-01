# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field

from domain.account import Account
from domain.balance_anchor import BalanceAnchor
from domain.balance_recalculation_row import BalanceRecalculationRow
from domain.import_batch import ImportBatch
from domain.reconciliation_checkpoint import ReconciliationCheckpoint
from domain.transaction_analysis_ledger_row import TransactionAnalysisLedgerRow


@dataclass(frozen=True, slots=True)
class TransactionSelectionSnapshot:
    """Committed inputs for an ordered transaction analysis on one account."""

    account: Account = field(repr=False)
    batches: tuple[tuple[str, ImportBatch | None], ...] = field(repr=False)
    ledger: tuple[TransactionAnalysisLedgerRow, ...] = field(repr=False)
    checkpoints: tuple[ReconciliationCheckpoint, ...] = field(repr=False)
    anchor: BalanceAnchor | None = field(repr=False)
    balance_rows: tuple[BalanceRecalculationRow, ...] = field(repr=False)
    excluded_sources: tuple[str, ...]
    statement_sources: tuple[str, ...]
