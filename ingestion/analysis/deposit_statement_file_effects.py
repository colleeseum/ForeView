# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field

from domain.import_batch import ImportBatch
from domain.statement_balance_comparison import StatementBalanceComparison
from domain.statement_reconciliation import StatementReconciliation
from ingestion.analysis.account_balance_effects import AccountBalanceEffects
from ingestion.analysis.statement_snapshot_effect import StatementSnapshotEffect
from ingestion.parsing.parsed_deposit_statement import ParsedDepositStatement


@dataclass(frozen=True, slots=True)
class DepositStatementFileEffects:
    """Statement reconciliation and balance effects without inserted transactions.

    For a new file, comparison and summary provide the batch count and every
    reconciliation field. A checkpoint, when proposed, uses the same period,
    ledger totals and closing balance. Its ID is local to the proposal.
    """

    document: ParsedDepositStatement = field(repr=False)
    account_id: int
    reconciliation_status: str | None
    comparison: StatementBalanceComparison | None = field(default=None, repr=False)
    existing_batch: ImportBatch | None = field(default=None, repr=False)
    existing_reconciliation: StatementReconciliation | None = field(default=None, repr=False)
    repeats_file_index: int | None = None
    duplicate_count: int = 0
    closing_snapshot: StatementSnapshotEffect | None = field(default=None, repr=False)
    balance_updates: tuple[AccountBalanceEffects, ...] = field(default=(), repr=False)
    checkpoint_id: int | None = None
    superseded_checkpoint_ids: tuple[int, ...] = ()

    @property
    def status(self) -> str:
        return "reconciled" if self.comparison is not None else "already_reconciled"

    @property
    def batch_row_count(self) -> int:
        return self.comparison.transaction_count if self.comparison is not None else 0
