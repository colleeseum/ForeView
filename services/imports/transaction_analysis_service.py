# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import asdict

from domain.account import Account
from domain.calendar_date import canonical_date_or_stored, parse_calendar_date
from domain.import_batch import ImportBatch
from domain.reconciliation_checkpoint import ReconciliationCheckpoint
from domain.statement_reconciliation import StatementReconciliation
from domain.transaction_analysis_ledger_row import TransactionAnalysisLedgerRow
from ingestion.analysis.account_balance_effects import AccountBalanceEffects
from ingestion.analysis.deposit_statement_file_effects import DepositStatementFileEffects
from ingestion.analysis.proposed_account_ledger import ProposedAccountLedger
from ingestion.analysis.transaction_document_analysis import TransactionDocumentAnalysis
from ingestion.analysis.transaction_file_effects import TransactionFileEffects
from ingestion.analysis.transaction_row_analysis import TransactionRowAnalysis
from ingestion.analysis.transaction_selection_analysis import (
    FileEffects,
    TransactionSelectionAnalysis,
)
from ingestion.parsing.parsed_deposit_statement import ParsedDepositStatement
from ingestion.parsing.parsed_transaction_document import ParsedTransactionDocument
from ingestion.statement_import import account_digits
from institution_support.registry import institution_registry
from repositories.transaction_analysis_repository import TransactionAnalysisRepository


class TransactionAnalysisService:
    """Analyse transaction evidence without invoking a writing importer or guard.

    Matching follows RecordedTransactionMatcher's occurrence policy, including
    independent keys for rows with and without printed balances. Newly proposed
    occurrences are added to the ledger only after matching the whole file.
    """

    def __init__(self, repository: TransactionAnalysisRepository) -> None:
        self._repository = repository

    def analyse(
        self, account_id: int, document: ParsedTransactionDocument
    ) -> TransactionDocumentAnalysis:
        snapshot = self._repository.read(account_id, document.source.content_hash)
        return self._analyse_document(
            document,
            snapshot.account,
            snapshot.ledger,
            snapshot.checkpoints,
            snapshot.existing_batch,
        )

    def analyse_selection(
        self,
        account_id: int,
        documents: Sequence[ParsedTransactionDocument | ParsedDepositStatement],
    ) -> TransactionSelectionAnalysis:
        """Apply proposed effects to in-memory ledgers in selection order."""
        selection = tuple(documents)
        if not selection:
            raise ValueError("Select at least one transaction document")
        file_hashes = tuple(document.source.content_hash for document in selection)
        statement_hashes = frozenset(
            key
            for key, document in zip(file_hashes, selection, strict=True)
            if isinstance(document, ParsedDepositStatement)
        )
        snapshot = self._repository.read_selection(
            account_id,
            file_hashes,
            institution_registry(),
            statement_file_hashes=statement_hashes,
        )
        fingerprint_data = json.dumps(
            asdict(snapshot), sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        fingerprint = hashlib.sha256(
            f"transaction-selection-v2:{fingerprint_data}".encode()
        ).hexdigest()
        batches = dict(snapshot.batches)
        stored_statements = dict(snapshot.repeat_reconciliations)
        selected = ProposedAccountLedger(
            snapshot.selected, snapshot.statement_sources, snapshot.selected_reconciliations
        )
        ledgers = {
            state.account.id: ProposedAccountLedger(state, snapshot.statement_sources)
            for state in snapshot.related
        }
        ledgers[account_id] = selected
        earlier_files: dict[str, int] = {}
        effects: list[FileEffects] = []
        for index, (document, file_hash) in enumerate(zip(selection, file_hashes, strict=True)):
            repeated_index = earlier_files.get(file_hash)
            earlier = effects[repeated_index] if repeated_index is not None else None
            batch = batches[file_hash]
            if isinstance(document, ParsedDepositStatement):
                result: FileEffects = self._analyse_statement(
                    document,
                    selected,
                    ledgers,
                    index,
                    batch=batch,
                    stored=stored_statements.get(batch.id) if batch is not None else None,
                    repeated_index=repeated_index,
                    earlier=earlier,
                )
            else:
                result = self._analyse_rows(document, selected, batch, repeated_index, earlier)
            if batch is None and repeated_index is None:
                earlier_files[file_hash] = index
            effects.append(result)
        return TransactionSelectionAnalysis(fingerprint, tuple(effects))

    def _analyse_rows(
        self,
        document: ParsedTransactionDocument,
        ledger: ProposedAccountLedger,
        batch: ImportBatch | None,
        repeated_index: int | None,
        earlier: FileEffects | None,
    ) -> TransactionFileEffects:
        if earlier is not None:
            self._validate_account(document, ledger.account)
            analysis = TransactionDocumentAnalysis(document, ledger.account, None, (), None)
        else:
            analysis = self._analyse_document(
                document, ledger.account, ledger.rows.values(), ledger.checkpoints.values(), batch
            )
        new_transactions = []
        changed_dates = []
        for decision in analysis.rows:
            if decision.duplicate:
                continue
            row = decision.row
            new_transactions.append((row.row_number, ledger.add_transaction(row)))
            if decision.enters_reconciled_period:
                changed_dates.append(row.transaction_date)
        return TransactionFileEffects(
            analysis=analysis,
            new_transactions=tuple(new_transactions),
            checkpoint_reviews=ledger.review_checkpoints(changed_dates),
            balance_updates=ledger.rebuild_balances(),
            repeats_file_index=repeated_index,
            repeated_imported_count=earlier.batch_row_count if earlier is not None else 0,
        )

    @staticmethod
    def _analyse_statement(
        document: ParsedDepositStatement,
        selected: ProposedAccountLedger,
        ledgers: dict[int, ProposedAccountLedger],
        file_index: int,
        *,
        batch: ImportBatch | None,
        stored: StatementReconciliation | None,
        repeated_index: int | None,
        earlier: FileEffects | None,
    ) -> DepositStatementFileEffects:
        summary = document.summary
        comparison = None
        checkpoint_id = None
        superseded: tuple[int, ...] = ()
        closing = None
        closing_date = summary.statement_end
        status = None
        affected_account_id = selected.account.id
        if batch is None and earlier is None:
            if account_digits(summary.account_number) != account_digits(
                selected.account.account_number
            ):
                raise ValueError("Source account number does not match the selected account")
            comparison, checkpoint_id, superseded = selected.reconcile_statement(summary)
            status = comparison.status
            closing = summary.closing_balance_cents
        elif stored is not None:
            affected_account_id = stored.account_id
            status = stored.status
            closing_date = stored.statement_end
            closing = stored.closing_balance_cents
        elif isinstance(earlier, DepositStatementFileEffects):
            status = earlier.reconciliation_status
            if earlier.closing_snapshot is not None:
                closing_date = earlier.closing_snapshot.snapshot_date
                closing = earlier.closing_snapshot.amount_cents

        snapshot = None
        rebuild = [selected]
        if closing is not None:
            target = ledgers[affected_account_id]
            snapshot = target.upsert_snapshot(
                closing_date,
                closing,
                document.snapshot_source,
                document.source.filename,
                file_index,
            )
            if target is not selected:
                rebuild.insert(0, target)
        return DepositStatementFileEffects(
            document=document,
            account_id=affected_account_id,
            reconciliation_status=status,
            comparison=comparison,
            existing_batch=batch,
            existing_reconciliation=stored,
            repeats_file_index=repeated_index,
            duplicate_count=batch.row_count
            if batch is not None
            else (earlier.batch_row_count if earlier is not None else 0),
            closing_snapshot=snapshot,
            balance_updates=tuple(
                AccountBalanceEffects(ledger.account.id, ledger.rebuild_balances())
                for ledger in rebuild
            ),
            checkpoint_id=checkpoint_id,
            superseded_checkpoint_ids=superseded,
        )

    @staticmethod
    def _validate_account(document: ParsedTransactionDocument, account: Account) -> None:
        source_account = document.account_number
        if source_account is None:
            return
        selected_digits = account_digits(account.account_number)
        if document.allow_missing_selected_account_number and not selected_digits:
            return
        source_digits = account_digits(source_account)
        if not source_digits or source_digits != selected_digits:
            raise ValueError("Source account number does not match the selected account")

    @staticmethod
    def _analyse_document(
        document: ParsedTransactionDocument,
        account: Account,
        ledger: Iterable[TransactionAnalysisLedgerRow],
        checkpoints: Iterable[ReconciliationCheckpoint],
        existing_batch: ImportBatch | None,
    ) -> TransactionDocumentAnalysis:
        TransactionAnalysisService._validate_account(document, account)
        if existing_batch is not None:
            return TransactionDocumentAnalysis(document, account, existing_batch, (), None)
        # New evidence uses canonical dates. Equivalent legacy ISO forms must
        # match that same day without rewriting the stored source date.
        counts: Counter[tuple[object, ...]] = Counter()
        for stored in ledger:
            base = (
                canonical_date_or_stored(stored.transaction_date),
                stored.amount_cents,
                stored.description,
            )
            counts[base] += 1
            counts[(*base, stored.balance_after_cents)] += 1
        checkpoint_dates = [
            day
            for checkpoint in checkpoints
            if (day := parse_calendar_date(checkpoint.reconciled_through)) is not None
        ]
        lock_date = max(checkpoint_dates, default=None)
        locked_through = lock_date.isoformat() if lock_date is not None else None
        decisions = []
        for row in document.rows:
            key: tuple[object, ...] = (row.transaction_date, row.amount_cents, row.description)
            if row.source_balance_cents is not None:
                key = (*key, row.source_balance_cents)
            duplicate = counts[key] > 0
            if duplicate:
                counts[key] -= 1
            enters = (
                not duplicate
                and locked_through is not None
                and row.transaction_date <= locked_through
            )
            decisions.append(TransactionRowAnalysis(row, duplicate, enters))
        return TransactionDocumentAnalysis(
            document, account, None, tuple(decisions), locked_through
        )
