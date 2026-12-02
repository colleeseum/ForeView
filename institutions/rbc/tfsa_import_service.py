# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Import workflow for RBC TFSA statements and GIC maturity notices."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import cast

from domain.account import Account
from domain.money import (
    MoneyInput,
    from_cents,
    optional_cents,
    optional_decimal_from_cents,
    to_cents,
)
from ingestion.parsing.import_source import ImportSource
from ingestion.statement_import import already_imported, unrecognized_pdf
from ingestion.statement_row_writer import StatementRowWriter
from institutions.rbc import raw_sources
from institutions.rbc.tfsa_evidence import (
    ParsedRbcTfsaDocument,
    RbcTfsaGicEvidence,
    legacy_dollars,
    validate_tfsa_account,
)
from repositories.account_ownership_repository import AccountOwnershipRepository
from repositories.account_repository import AccountRepository
from repositories.balance_snapshot_repository import BalanceSnapshotRepository
from repositories.fixed_term_deposit_repository import FixedTermDepositRepository
from repositories.import_batch_repository import ImportBatchRepository
from services.transactions.transaction_service import TransactionService

StatementParser = Callable[[ImportSource], ParsedRbcTfsaDocument]


class RbcTfsaImportService:
    """Persist RBC TFSA cash activity and linked GIC facts."""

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
        self._snapshots = BalanceSnapshotRepository(connection)
        self._deposits = FixedTermDepositRepository(connection)
        self._batches = ImportBatchRepository(connection)
        self._rows = StatementRowWriter(connection, allow_reconciled=allow_reconciled)

    def import_document(
        self, account_id: int, filename: str, content: bytes
    ) -> dict[str, int | float | str | None]:
        source = ImportSource(filename, content)
        file_hash = source.content_hash
        existing = self._batches.get_by_hash(file_hash)
        if existing:
            return already_imported(existing)
        account = self._require_account(account_id)
        try:
            document = self._parser(source)
        except ValueError as error:
            raise unrecognized_pdf(account.institution or "RBC") from error
        evidence = document.evidence

        with self._connection:
            existing = self._batches.get_by_hash_for_write(file_hash)
            if existing:
                return already_imported(existing)
            account = self._require_account(account_id)
            validate_tfsa_account(account, document)
            batch_id = self._batches.create(
                account_id, filename, file_hash, len(evidence.savings)
            ).id
            imported = self._rows.write_parsed(
                batch_id,
                account_id,
                ((event.transaction, event.legacy_row()) for event in evidence.savings),
                source=raw_sources.RBC_TFSA_PDF,
                raw_fields={},
            ).imported
            if evidence.document_type == "statement":
                assert (
                    evidence.statement_end is not None and evidence.closing_value_cents is not None
                )
                savings = evidence.savings_closing_cents
                self._accounts.set_balance_includes_children(account_id, savings is None)
                self._snapshots.add(
                    account_id,
                    evidence.statement_end,
                    from_cents(evidence.closing_value_cents if savings is None else savings),
                    source_sheet=raw_sources.RBC_TFSA_SNAPSHOT_SOURCE,
                    source_address=filename,
                )
            for gic in evidence.gics:
                self._upsert_gic(account, gic, filename, evidence.statement_end)
            self._batches.update_row_count(batch_id, imported)
            TransactionService(self._connection).recalculate_balances(account_id)
        return {
            "batch_id": batch_id,
            "imported": imported,
            "duplicates": len(evidence.savings) - imported,
            "status": "imported",
            "document_type": evidence.document_type,
            "gics": len(evidence.gics),
            "closing_value": legacy_dollars(evidence.closing_value_cents),
        }

    def upsert_gic(self, account_id: int, gic: dict[str, object], filename: str) -> int:
        """Keep the dollar-based helper available to existing callers."""
        evidence = RbcTfsaGicEvidence(
            certificate=str(gic["certificate"]),
            start_date=str(gic["start_date"]),
            principal_cents=to_cents(cast(MoneyInput, gic["principal"])),
            interest_rate=float(cast(float | str, gic["interest_rate"])),
            value_at_statement_cents=optional_cents(
                cast(MoneyInput | None, gic.get("value_at_statement"))
            ),
            maturity_date=str(gic["maturity_date"]),
            maturity_value_cents=optional_cents(cast(MoneyInput | None, gic.get("maturity_value"))),
            redeemable=bool(gic.get("redeemable", False)),
        )
        snapshot_date = gic.get("snapshot_date")
        return self._upsert_gic(
            self._require_account(account_id),
            evidence,
            filename,
            str(snapshot_date) if snapshot_date else None,
        )

    def _require_account(self, account_id: int) -> Account:
        account = self._accounts.get(account_id)
        if account is None:
            raise ValueError("Account not found")
        return account

    def _upsert_gic(
        self, parent: Account, gic: RbcTfsaGicEvidence, filename: str, snapshot_date: str | None
    ) -> int:
        terms = gic.terms(parent.id)
        principal = from_cents(gic.principal_cents)
        deposit_id = self._deposits.upsert_imported(
            parent.id,
            gic.name,
            principal,
            gic.interest_rate,
            gic.start_date,
            gic.maturity_date,
            maturity_value=optional_decimal_from_cents(gic.maturity_value_cents),
            source_filename=filename,
            redeemable=gic.redeemable,
        ).id
        child = self._accounts.find_gic_child(
            parent.id,
            name=gic.name,
            certificate_pattern=f"%{gic.certificate}%",
            principal=principal,
            start_date=gic.start_date,
        )
        if child:
            child_id = child.id
            self._accounts.update_gic_child(child_id, parent, terms)
        else:
            child_id = self._accounts.create_gic_child(parent, gic.name, terms)
            self._ownership.copy(parent.id, child_id)
        if gic.value_at_statement_cents is not None:
            self._snapshots.add(
                child_id,
                snapshot_date or gic.maturity_date,
                from_cents(gic.value_at_statement_cents),
                gic.interest_rate,
                lock_date=gic.start_date,
                maturity_date=gic.maturity_date,
                source_sheet=raw_sources.RBC_TFSA_SNAPSHOT_SOURCE,
                source_address=filename,
            )
        return deposit_id
