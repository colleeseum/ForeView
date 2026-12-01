# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Reconciliation workflow for RBC deposit statements."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

from domain.money import from_cents, optional_decimal_from_cents
from domain.statement_balance_comparison import StatementBalanceComparison
from ingestion.parsing.import_source import ImportSource
from ingestion.parsing.parsed_deposit_statement import ParsedDepositStatement
from ingestion.statement_import import account_digits, content_hash, unrecognized_pdf
from repositories.account_repository import AccountRepository
from repositories.balance_snapshot_repository import BalanceSnapshotRepository
from repositories.import_batch_repository import ImportBatchRepository
from repositories.statement_reconciliation_repository import StatementReconciliationRepository
from repositories.transaction_repository import TransactionRepository
from services.transactions.reconciliation_checkpoint_service import ReconciliationCheckpointService
from services.transactions.transaction_service import TransactionService

from .raw_sources import RBC_DEPOSIT_SNAPSHOT_SOURCE

StatementParser = Callable[[ImportSource], ParsedDepositStatement]


class RbcDepositImportService:
    """Reconcile one RBC monthly statement against imported transactions."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        *,
        parser: StatementParser,
    ) -> None:
        self._connection = connection
        self._parser = parser
        self._accounts = AccountRepository(connection)
        self._batches = ImportBatchRepository(connection)
        self._reconciliations = StatementReconciliationRepository(connection)
        self._snapshots = BalanceSnapshotRepository(connection)
        self._transactions = TransactionService(connection)
        self._transaction_rows = TransactionRepository(connection)

    def import_statement(
        self, account_id: int, filename: str, content: bytes
    ) -> dict[str, int | float | str | None]:
        file_hash = content_hash(content)
        existing = self._batches.get_by_hash(file_hash)
        if existing:
            reconciliation = self._reconciliations.get_by_import_batch(existing.id)
            if reconciliation and reconciliation.closing_balance_cents is not None:
                self._store_closing_balance(
                    reconciliation.account_id,
                    reconciliation.statement_end,
                    reconciliation.closing_balance_cents,
                    filename,
                )
                self._transactions.recalculate_balances(reconciliation.account_id)
            return {
                "batch_id": existing.id,
                "imported": 0,
                "duplicates": existing.row_count,
                "status": "already_reconciled",
                "reconciliation_status": reconciliation.status if reconciliation else None,
            }

        account = self._accounts.get(account_id)
        if account is None:
            raise ValueError("Account not found")
        try:
            summary = self._parser(ImportSource(filename, content)).summary
        except ValueError as error:
            raise unrecognized_pdf("RBC") from error
        if account_digits(summary.account_number) != account_digits(account.account_number):
            raise ValueError(f"{filename} belongs to a different account")

        net_change_cents, count = self._transaction_rows.period_totals_cents(
            account_id, summary.statement_start, summary.statement_end
        )
        comparison = StatementBalanceComparison.compare(summary, net_change_cents, count)
        with self._connection:
            batch_id = self._batches.create(
                account_id, filename, file_hash, comparison.transaction_count
            ).id
            reconciliation_id = self._reconciliations.create(
                account_id,
                batch_id,
                summary.statement_start,
                summary.statement_end,
                opening_balance=from_cents(summary.opening_balance_cents),
                closing_balance=from_cents(summary.closing_balance_cents),
                statement_deposits=optional_decimal_from_cents(summary.statement_deposits_cents),
                statement_withdrawals=optional_decimal_from_cents(
                    summary.statement_withdrawals_cents
                ),
                csv_transaction_count=comparison.transaction_count,
                csv_net_change=from_cents(comparison.net_change_cents),
                difference=from_cents(comparison.difference_cents),
                status=comparison.status,
            ).id
            self._store_closing_balance(
                account_id,
                summary.statement_end,
                summary.closing_balance_cents,
                filename,
            )
            if comparison.status == "reconciled":
                ReconciliationCheckpointService(self._connection).record_statement(
                    account_id,
                    summary.statement_start,
                    summary.statement_end,
                    from_cents(summary.closing_balance_cents),
                )
            self._transactions.recalculate_balances(account_id)
        return {
            "batch_id": batch_id,
            "reconciliation_id": reconciliation_id,
            "imported": 0,
            "duplicates": 0,
            "status": "reconciled",
            "reconciliation_status": comparison.status,
            "csv_transaction_count": comparison.transaction_count,
            "difference": float(from_cents(comparison.difference_cents)),
        }

    def _store_closing_balance(
        self, account_id: int, statement_end: str, closing_balance_cents: int, filename: str
    ) -> None:
        self._snapshots.add(
            account_id,
            statement_end,
            from_cents(closing_balance_cents),
            source_sheet=RBC_DEPOSIT_SNAPSHOT_SOURCE,
            source_address=filename,
        )
