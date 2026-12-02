# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Persistence workflow for Achieva GIC statements."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from domain.account import Account
from domain.money import from_cents, optional_cents, to_cents
from ingestion.parsing.import_source import ImportSource
from ingestion.pdf_document import PdfOpener, pdf_page_texts, read_pdf_page_texts
from ingestion.statement_import import already_imported, unrecognized_pdf
from ingestion.statement_row_writer import StatementRow, StatementRowWriter
from institutions.achieva.gic_account_rules import AchievaChildCreation, matches_gic_name
from institutions.achieva.gic_evidence import (
    AchievaGicDetails,
    AchievaGicEvidence,
    legacy_activity_row,
)
from institutions.achieva.parser import parse_achieva_evidence
from institutions.achieva.raw_sources import ACHIEVA_GIC_PDF, ACHIEVA_GIC_SNAPSHOT_SOURCE
from repositories.account_ownership_repository import AccountOwnershipRepository
from repositories.account_repository import AccountRepository
from repositories.balance_snapshot_repository import BalanceSnapshotRepository
from repositories.import_batch_repository import ImportBatchRepository

StatementParser = Callable[[Iterable[str], str], dict[str, Any]]


@dataclass(frozen=True, slots=True)
class _LegacyGicEvidence(AchievaGicDetails):
    rows: tuple[StatementRow, ...] = field(repr=False)


class AchievaImportService:
    """Import one Achieva GIC statement into its linked account tree."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        *,
        parser: StatementParser | None = None,
        pdf_opener: PdfOpener | None = None,
        allow_reconciled: bool = False,
    ) -> None:
        self._connection = connection
        self._parser = parser
        self._pdf_opener = pdf_opener
        self._accounts = AccountRepository(connection)
        self._ownership = AccountOwnershipRepository(connection)
        self._snapshots = BalanceSnapshotRepository(connection)
        self._batches = ImportBatchRepository(connection)
        self._rows = StatementRowWriter(connection, allow_reconciled=allow_reconciled)

    def import_gic(
        self, parent_account_id: int, filename: str, content: bytes
    ) -> dict[str, int | float | str | None]:
        source = ImportSource(filename, content)
        file_hash = source.content_hash
        if existing := self._batches.get_by_hash(file_hash):
            return already_imported(existing)
        self._require_parent(parent_account_id)
        try:
            parsed = self._parse_document(source)
        except ValueError as error:
            raise unrecognized_pdf("Achieva") from error
        with self._connection:
            if existing := self._batches.get_by_hash_for_write(file_hash):
                return already_imported(existing)
            parent = self._require_parent(parent_account_id)
            child_id = next(
                (
                    child.id
                    for child in self._accounts.gic_children(parent.id)
                    if matches_gic_name(child.name, parsed.name)
                ),
                None,
            )
            if child_id is None:
                creation = AchievaChildCreation.from_evidence(parent, parsed)
                child_id = self._accounts.create_gic_child(
                    creation.parent, creation.name, creation.terms()
                )
                owners = self._ownership.list_for_account(parent.id)
                self._ownership.replace(
                    child_id, [(owner.person_id, owner.share) for owner in owners]
                )
            self._accounts.set_current_interest_rate(child_id, None)
            self._snapshots.add(
                child_id,
                parsed.statement_date,
                from_cents(parsed.closing_value_cents),
                lock_date=parsed.start_date,
                source_sheet=ACHIEVA_GIC_SNAPSHOT_SOURCE,
                source_address=filename,
            )
            batch_id = self._batches.create(child_id, filename, file_hash, len(parsed.rows)).id
            if isinstance(parsed, _LegacyGicEvidence):
                counts = self._rows.write(batch_id, child_id, parsed.rows, source=ACHIEVA_GIC_PDF)
            else:
                counts = self._rows.write_parsed(
                    batch_id,
                    child_id,
                    ((row, legacy_activity_row(row)) for row in parsed.rows),
                    source=ACHIEVA_GIC_PDF,
                    raw_fields={},
                )
            imported = counts.imported
            self._batches.update_row_count(batch_id, imported)
        return {
            "batch_id": batch_id,
            "imported": imported,
            "duplicates": len(parsed.rows) - imported,
            "status": "imported",
            "document_type": "gic",
            "gic_name": parsed.name,
        }

    def _parse_document(self, source: ImportSource) -> AchievaGicEvidence | _LegacyGicEvidence:
        pages = (
            read_pdf_page_texts(source.content)
            if self._pdf_opener is None
            else pdf_page_texts(self._pdf_opener, source.content)
        )
        if self._parser is None:
            return parse_achieva_evidence(pages, source.filename)
        parsed = self._parser(pages, source.filename)
        return _LegacyGicEvidence(
            name=str(parsed["name"]),
            closing_value_cents=to_cents(parsed["closing_value"]),
            statement_date=parsed["statement_date"],
            principal_cents=optional_cents(parsed["principal"]),
            start_date=parsed["start_date"],
            rows=tuple(parsed["rows"]),
        )

    def _require_parent(self, selected_id: int) -> Account:
        selected = self._accounts.get(selected_id)
        linked = selected.linked_gic_parent_id if selected is not None else None
        parent = self._accounts.get(linked) if linked is not None else selected
        if parent is None:
            raise ValueError("Parent account not found")
        return parent
