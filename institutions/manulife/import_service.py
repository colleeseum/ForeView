# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Persistence workflow for Manulife RRSP statements."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from domain.money import from_cents, to_cents
from ingestion.parsing.import_source import ImportSource
from ingestion.pdf_document import PdfOpener, pdf_page_texts, read_pdf_page_texts
from ingestion.statement_import import already_imported
from ingestion.statement_row_writer import StatementRow, StatementRowWriter
from institutions.manulife.parser import parse_rrsp_evidence
from institutions.manulife.raw_sources import (
    MANULIFE_RRSP_PDF,
    MANULIFE_RRSP_SNAPSHOT_SOURCE,
    MANULIFE_TRANSACTION_IDENTITY,
)
from institutions.manulife.rrsp_evidence import (
    ManulifeHolding,
    ManulifeRrspEvidence,
    ManulifeStatementDetails,
    retained_activity_row,
    validate_manulife_account,
)
from repositories.account_repository import AccountRepository
from repositories.balance_snapshot_repository import BalanceSnapshotRepository
from repositories.import_batch_repository import ImportBatchRepository
from repositories.investment_holding_repository import InvestmentHoldingRepository
from services.transactions.transaction_service import TransactionService

StatementParser = Callable[[Iterable[str], str], dict[str, Any]]


@dataclass(frozen=True, slots=True)
class _LegacyStatement(ManulifeStatementDetails):
    rows: tuple[StatementRow, ...] = field(repr=False)
    holdings: tuple[dict[str, Any], ...] = field(repr=False)


class ManulifeImportService:
    """Import Manulife statement facts without exposing them to the web layer."""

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
        self._batches = ImportBatchRepository(connection)
        self._holdings = InvestmentHoldingRepository(connection)
        self._rows = StatementRowWriter(connection, allow_reconciled=allow_reconciled)
        self._snapshots = BalanceSnapshotRepository(connection)

    def import_rrsp(
        self, account_id: int, filename: str, content: bytes
    ) -> dict[str, int | float | str]:
        source = ImportSource(filename, content)
        file_hash = source.content_hash
        statement = self._parse(source)
        with self._connection:
            existing = self._batches.get_by_hash_for_write(file_hash)
            if existing:
                if existing.account_id and statement.holdings:
                    self._store_holdings(existing.account_id, filename, statement.holdings)
                return already_imported(existing)

            account = self._accounts.get(account_id)
            validate_manulife_account(account, statement, filename)
            batch_id = self._batches.create(account_id, filename, file_hash, len(statement.rows)).id
            if isinstance(statement, _LegacyStatement):
                counts = self._rows.write(
                    batch_id,
                    account_id,
                    statement.rows,
                    source=MANULIFE_RRSP_PDF,
                    identity=MANULIFE_TRANSACTION_IDENTITY,
                )
            else:
                counts = self._rows.write_parsed(
                    batch_id,
                    account_id,
                    ((row, retained_activity_row(row)) for row in statement.rows),
                    source=MANULIFE_RRSP_PDF,
                    raw_fields={},
                    identity=MANULIFE_TRANSACTION_IDENTITY,
                )
            for day, cents in (
                (statement.statement_start, statement.opening_value_cents),
                (statement.statement_end, statement.closing_value_cents),
            ):
                self._snapshots.add(
                    account_id,
                    day,
                    from_cents(cents),
                    source_sheet=MANULIFE_RRSP_SNAPSHOT_SOURCE,
                    source_address=filename,
                )
            self._store_holdings(account_id, filename, statement.holdings)
            self._batches.update_row_count(batch_id, counts.imported)
            TransactionService(self._connection).recalculate_balances(account_id)
        return {
            "batch_id": batch_id,
            "imported": counts.imported,
            "duplicates": counts.duplicates,
            "status": "imported",
            "document_type": "manulife_rrsp",
            "closing_value": float(from_cents(statement.closing_value_cents)),
        }

    def _parse(self, source: ImportSource) -> ManulifeRrspEvidence | _LegacyStatement:
        pages = (
            read_pdf_page_texts(source.content)
            if self._pdf_opener is None
            else pdf_page_texts(self._pdf_opener, source.content)
        )
        if self._parser is None:
            return parse_rrsp_evidence(pages, source.filename)
        parsed = self._parser(pages, source.filename)
        return _LegacyStatement(
            account_number=parsed["account_number"],
            statement_start=parsed["statement_start"],
            statement_end=parsed["statement_end"],
            opening_value_cents=to_cents(parsed["opening_value"]),
            closing_value_cents=to_cents(parsed["closing_value"]),
            rows=tuple(parsed["rows"]),
            holdings=tuple(parsed.get("holdings", ())),
        )

    def _store_holdings(
        self, account_id: int, filename: str, holdings: Sequence[ManulifeHolding | dict[str, Any]]
    ) -> None:
        for holding in holdings:
            if isinstance(holding, ManulifeHolding):
                self._holdings.upsert(
                    account_id,
                    holding.valuation_date,
                    holding.asset_class,
                    holding.fund_code,
                    holding.fund_name,
                    float(holding.units),
                    float(holding.unit_price),
                    from_cents(holding.market_value_cents),
                    float(holding.allocation_pct),
                    filename,
                )
            else:
                self._holdings.upsert(
                    account_id,
                    holding["valuation_date"],
                    holding["asset_class"],
                    holding["fund_code"],
                    holding["fund_name"],
                    holding["units"],
                    holding["unit_price"],
                    holding["market_value"],
                    holding["allocation_pct"],
                    filename,
                )
