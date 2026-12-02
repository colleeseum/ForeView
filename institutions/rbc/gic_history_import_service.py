# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Import workflow for RBC GIC transaction-history documents."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

from domain.money import from_cents
from ingestion.parsing.import_source import ImportSource
from ingestion.statement_import import already_imported, content_hash
from ingestion.statement_row_writer import StatementRowWriter
from institutions.rbc import raw_sources
from institutions.rbc.gic_history_account_rules import (
    GicHistoryChildCreation,
    validate_gic_history_parent,
)
from institutions.rbc.gic_history_parser import ParsedRbcGicHistory, legacy_activity_row
from repositories.account_ownership_repository import AccountOwnershipRepository
from repositories.account_repository import AccountRepository
from repositories.balance_snapshot_repository import BalanceSnapshotRepository
from repositories.import_batch_repository import ImportBatchRepository
from services.transactions.transaction_service import TransactionService

StatementParser = Callable[[ImportSource], ParsedRbcGicHistory]


class RbcGicHistoryImportService:
    """Persist GIC and associated savings activity under an RBC TFSA or RESP."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        *,
        parser: StatementParser,
        allow_reconciled: bool = False,
    ) -> None:
        self._connection = connection
        self._parser = parser
        self._accounts = AccountRepository(connection)
        self._ownership = AccountOwnershipRepository(connection)
        self._batches = ImportBatchRepository(connection)
        self._rows = StatementRowWriter(connection, allow_reconciled=allow_reconciled)
        self._snapshots = BalanceSnapshotRepository(connection)

    def import_history(
        self, account_id: int, filename: str, content: bytes
    ) -> dict[str, int | float | str]:
        file_hash = content_hash(content)
        existing = self._batches.get_by_hash(file_hash)
        if existing:
            return already_imported(existing)
        evidence = self._parser(ImportSource(filename, content)).evidence
        closing = from_cents(evidence.closing_value_cents)
        with self._connection:
            existing = self._batches.get_by_hash_for_write(file_hash)
            if existing:
                return already_imported(existing)
            account = self._accounts.get(account_id)
            if account is None:
                raise ValueError("Account not found")
            explicit_parent_id = account.linked_gic_parent_id
            parent = (
                self._accounts.get(explicit_parent_id)
                if explicit_parent_id is not None
                else account
            )
            validate_gic_history_parent(parent, evidence, filename)
            assert parent is not None
            child = (
                account
                if explicit_parent_id is not None
                else self._accounts.find_gic_child_by_certificate(parent.id, evidence.certificate)
            )
            if child is None:
                creation = GicHistoryChildCreation.from_history(parent, evidence)
                child_id = self._accounts.create_gic_child(parent, creation.name, creation.terms())
                self._ownership.copy(parent.id, child_id)
            else:
                child_id = child.id
            batch_id = self._batches.create(
                child_id, filename, file_hash, len(evidence.gic_rows)
            ).id
            counts = self._rows.write_parsed(
                batch_id,
                child_id,
                ((row, legacy_activity_row(row)) for row in evidence.gic_rows),
                source=raw_sources.RBC_GIC_PDF,
                raw_fields={"account_id": child_id},
            ) + self._rows.write_parsed(
                batch_id,
                parent.id,
                ((row, legacy_activity_row(row)) for row in evidence.savings_rows),
                source=raw_sources.RBC_GIC_PDF_CASH,
                raw_fields={"account_id": parent.id},
            )
            self._snapshots.add(
                child_id,
                evidence.statement_date,
                closing,
                source_sheet=raw_sources.RBC_GIC_HISTORY_SNAPSHOT_SOURCE,
                source_address=filename,
            )
            if evidence.savings_closing_cents is not None:
                self._snapshots.add(
                    parent.id,
                    evidence.statement_date,
                    from_cents(evidence.savings_closing_cents),
                    source_sheet=raw_sources.RBC_GIC_HISTORY_SNAPSHOT_SOURCE,
                    source_address=filename,
                )
            self._batches.update_row_count(batch_id, counts.imported)
            TransactionService(self._connection).recalculate_balances(child_id)
        return {
            "batch_id": batch_id,
            "imported": counts.imported,
            "duplicates": counts.duplicates,
            "status": "imported",
            "closing_value": float(closing),
            "document_type": "gic",
        }
