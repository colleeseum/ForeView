# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from domain.account import Account
from domain.balance_recalculation_row import BalanceRecalculationRow
from domain.transaction_analysis_ledger_row import TransactionAnalysisLedgerRow
from domain.transaction_analysis_snapshot import TransactionAnalysisSnapshot
from domain.transaction_selection_snapshot import TransactionSelectionSnapshot
from domain.validation_error import ValidationError
from institution_support.registry import InstitutionRegistry
from repositories.account_repository import AccountRepository
from repositories.import_batch_repository import ImportBatchRepository
from repositories.reconciliation_checkpoint_repository import ReconciliationCheckpointRepository
from repositories.transaction_repository import TransactionRepository


class TransactionAnalysisRepository:
    """Capture a committed read snapshot using a dedicated read-only connection.

    No schema initialization, repair or caller-owned transaction is involved.
    Closing the connection releases the read transaction even on validation errors.
    """

    def __init__(self, database_path: Path) -> None:
        self._database_path = database_path

    def read(self, account_id: int, file_hash: str) -> TransactionAnalysisSnapshot:
        with closing(self._connect()) as connection:
            connection.execute("BEGIN")
            account = self._account(connection, account_id)
            batch = ImportBatchRepository(connection).get_by_hash(file_hash)
            checkpoints = ReconciliationCheckpointRepository(connection).active_for_account(
                account_id
            )
            return TransactionAnalysisSnapshot(
                account,
                batch,
                self._ledger(connection, account_id),
                tuple(checkpoints),
            )

    def read_selection(
        self, account_id: int, file_hashes: tuple[str, ...], registry: InstitutionRegistry
    ) -> TransactionSelectionSnapshot:
        """Read every input to the ordered analysis in one SQLite snapshot."""
        with closing(self._connect()) as connection:
            connection.execute("BEGIN")
            account = self._account(connection, account_id)
            batches = ImportBatchRepository(connection)
            transactions = TransactionRepository(connection)
            anchor = transactions.latest_snapshot(account_id)
            excluded_sources: tuple[str, ...] = ()
            balance_rows: tuple[BalanceRecalculationRow, ...] = ()
            if anchor is not None:
                provider = registry.find(account.institution) if account.institution else None
                excluded_sources = transactions.effective_balance_exclusions(
                    account,
                    registry.balance_excluded_sources(),
                    provider.balance_including_snapshot_sources if provider else (),
                )
                balance_rows = tuple(
                    transactions.rows_for_balance_recalculation(account_id, excluded_sources)
                )
            return TransactionSelectionSnapshot(
                account=account,
                batches=tuple((key, batches.get_by_hash(key)) for key in sorted(set(file_hashes))),
                ledger=self._ledger(connection, account_id),
                checkpoints=tuple(
                    ReconciliationCheckpointRepository(connection).active_for_account(account_id)
                ),
                anchor=anchor,
                balance_rows=balance_rows,
                excluded_sources=excluded_sources,
                statement_sources=tuple(sorted(registry.statement_sources())),
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._database_path.resolve().as_uri() + "?mode=ro", uri=True)

    @staticmethod
    def _account(connection: sqlite3.Connection, account_id: int) -> Account:
        account = AccountRepository(connection).get(account_id)
        if account is None:
            raise ValidationError("input_account_not_found", "Account not found")
        return account

    @staticmethod
    def _ledger(
        connection: sqlite3.Connection, account_id: int
    ) -> tuple[TransactionAnalysisLedgerRow, ...]:
        rows = connection.execute(
            """SELECT id, transaction_date, amount_cents, description, balance_after_cents
               FROM transactions WHERE account_id = ? ORDER BY id""",
            (account_id,),
        )
        return tuple(
            TransactionAnalysisLedgerRow(int(r[0]), str(r[1]), int(r[2]), r[3], r[4]) for r in rows
        )
