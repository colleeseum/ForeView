# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from domain.account import Account
from domain.balance_recalculation_row import BalanceRecalculationRow
from domain.transaction_account_snapshot import TransactionAccountSnapshot
from domain.transaction_analysis_ledger_row import TransactionAnalysisLedgerRow
from domain.transaction_analysis_snapshot import TransactionAnalysisSnapshot
from domain.transaction_selection_snapshot import TransactionSelectionSnapshot
from domain.validation_error import ValidationError
from institution_support.registry import InstitutionRegistry
from repositories.account_repository import AccountRepository
from repositories.balance_snapshot_repository import BalanceSnapshotRepository
from repositories.import_batch_repository import ImportBatchRepository
from repositories.reconciliation_checkpoint_repository import ReconciliationCheckpointRepository
from repositories.statement_reconciliation_repository import StatementReconciliationRepository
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
        self,
        account_id: int,
        file_hashes: tuple[str, ...],
        registry: InstitutionRegistry,
        *,
        statement_file_hashes: frozenset[str] = frozenset(),
    ) -> TransactionSelectionSnapshot:
        """Read every input to the ordered analysis in one SQLite snapshot."""
        with closing(self._connect()) as connection:
            connection.execute("BEGIN")
            account = self._account(connection, account_id)
            batch_repository = ImportBatchRepository(connection)
            batches = tuple(
                (key, batch_repository.get_by_hash(key)) for key in sorted(set(file_hashes))
            )
            statements = StatementReconciliationRepository(connection)
            repeats = tuple(
                (batch.id, statements.get_by_import_batch(batch.id))
                for key, batch in batches
                if key in statement_file_hashes and batch is not None
            )
            related_ids = {
                reconciliation.account_id
                for _, reconciliation in repeats
                if reconciliation is not None and reconciliation.closing_balance_cents is not None
            } - {account_id}
            return TransactionSelectionSnapshot(
                selected=self.read_account_snapshot(
                    connection, account, registry, track_snapshots=bool(statement_file_hashes)
                ),
                related=tuple(
                    self.read_account_snapshot(
                        connection,
                        self._account(connection, related_id),
                        registry,
                        track_snapshots=True,
                    )
                    for related_id in sorted(related_ids)
                ),
                batches=batches,
                repeat_reconciliations=repeats,
                selected_reconciliations=(
                    tuple(statements.list_for_account(account_id)) if statement_file_hashes else ()
                ),
                statement_sources=tuple(sorted(registry.statement_sources())),
            )

    @staticmethod
    def read_account_snapshot(
        connection: sqlite3.Connection,
        account: Account,
        registry: InstitutionRegistry,
        *,
        track_snapshots: bool,
        include_excluded_balance_rows: bool = False,
    ) -> TransactionAccountSnapshot:
        account_id = account.id
        transactions = TransactionRepository(connection)
        anchor = transactions.latest_snapshot(account_id)
        excluded_sources: tuple[str, ...] = ()
        balance_rows: tuple[BalanceRecalculationRow, ...] = ()
        if anchor is not None or track_snapshots:
            provider = registry.find(account.institution) if account.institution else None
            excluded_sources = transactions.effective_balance_exclusions(
                account,
                registry.balance_excluded_sources(),
                provider.balance_including_snapshot_sources if provider else (),
            )
            balance_rows = tuple(
                transactions.rows_for_balance_recalculation(
                    account_id, excluded_sources, include_excluded=include_excluded_balance_rows
                )
            )
        return TransactionAccountSnapshot(
            account=account,
            ledger=TransactionAnalysisRepository._ledger(connection, account_id),
            checkpoints=tuple(
                ReconciliationCheckpointRepository(connection).active_for_account(account_id)
            ),
            anchor=anchor,
            balance_rows=balance_rows,
            excluded_sources=excluded_sources,
            balance_snapshots=(
                BalanceSnapshotRepository(connection).evidence_for_account(account_id)
                if track_snapshots
                else ()
            ),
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
            """SELECT id, transaction_date, amount_cents, description, balance_after_cents,
                      transaction_type
               FROM transactions WHERE account_id = ? ORDER BY id""",
            (account_id,),
        )
        return tuple(
            TransactionAnalysisLedgerRow(int(r[0]), str(r[1]), int(r[2]), r[3], r[4], r[5])
            for r in rows
        )
