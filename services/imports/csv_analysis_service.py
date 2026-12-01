# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import asdict, replace

from domain.account import Account
from domain.balance_recalculation_row import BalanceRecalculationRow
from domain.calendar_date import canonical_date_or_stored, parse_calendar_date
from domain.csv_ledger_row import CsvLedgerRow
from domain.import_batch import ImportBatch
from domain.reconciliation_checkpoint import ReconciliationCheckpoint
from domain.reconciliation_period import plan_checkpoint_reviews
from ingestion.analysis.csv_document_analysis import CsvDocumentAnalysis
from ingestion.analysis.csv_file_effects import CsvFileEffects
from ingestion.analysis.csv_row_analysis import CsvRowAnalysis
from ingestion.analysis.csv_selection_analysis import CsvSelectionAnalysis
from ingestion.csv_format import digits
from ingestion.parsing.parsed_transaction_document import ParsedTransactionDocument
from ingestion.running_balances import plan_running_balances
from institution_support.registry import institution_registry
from repositories.csv_analysis_repository import CsvAnalysisRepository


class CsvAnalysisService:
    """Analyse CSV evidence without invoking a writing importer or guard.

    Matching follows RecordedTransactionMatcher's occurrence policy, including
    independent keys for rows with and without printed balances. Newly proposed
    occurrences are added to the ledger only after matching the whole file.
    """

    def __init__(self, repository: CsvAnalysisRepository) -> None:
        self._repository = repository

    def analyse(self, account_id: int, document: ParsedTransactionDocument) -> CsvDocumentAnalysis:
        snapshot = self._repository.read(account_id, document.source.content_hash)
        return self._analyse_document(
            document,
            snapshot.account,
            snapshot.ledger,
            snapshot.checkpoints,
            snapshot.existing_batch,
        )

    def analyse_selection(
        self, account_id: int, documents: Sequence[ParsedTransactionDocument]
    ) -> CsvSelectionAnalysis:
        """Apply proposed effects to an in-memory ledger in selection order."""
        selection = tuple(documents)
        if not selection:
            raise ValueError("Select at least one CSV document")
        file_hashes = tuple(document.source.content_hash for document in selection)
        snapshot = self._repository.read_selection(account_id, file_hashes, institution_registry())
        fingerprint_data = json.dumps(
            asdict(snapshot), sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        fingerprint = hashlib.sha256(f"csv-selection-v1:{fingerprint_data}".encode()).hexdigest()
        batches = dict(snapshot.batches)
        earlier_files: dict[str, tuple[int, int]] = {}
        ledger = {row.id: row for row in snapshot.ledger}
        eligible = {row.id: row.raw_data for row in snapshot.balance_rows}
        checkpoints = {row.id: row for row in snapshot.checkpoints}
        next_id = max(ledger, default=0) + 1
        effects = []
        for index, (document, file_hash) in enumerate(zip(selection, file_hashes, strict=True)):
            repeated = earlier_files.get(file_hash)
            batch = batches[file_hash]
            if repeated is not None:
                self._validate_account(document, snapshot.account)
                analysis = CsvDocumentAnalysis(document, snapshot.account, None, (), None)
            else:
                analysis = self._analyse_document(
                    document, snapshot.account, ledger.values(), checkpoints.values(), batch
                )
                if batch is None:
                    earlier_files[file_hash] = (index, analysis.new_count)

            new_transactions = []
            changed_dates = []
            for decision in analysis.rows:
                if decision.duplicate:
                    continue
                row = decision.row
                ledger[next_id] = CsvLedgerRow(
                    next_id,
                    row.transaction_date,
                    row.amount_cents,
                    row.description,
                    row.source_balance_cents,
                )
                if (
                    snapshot.anchor is not None
                    and json.loads(row.raw_data).get("source") not in snapshot.excluded_sources
                ):
                    eligible[next_id] = row.raw_data
                if decision.enters_reconciled_period:
                    changed_dates.append(row.transaction_date)
                new_transactions.append((row.row_number, next_id))
                next_id += 1

            reviews: tuple[tuple[int, int], ...] = ()
            if changed_dates:
                dated_amounts = tuple(
                    (row.transaction_date, row.amount_cents) for row in ledger.values()
                )
                reviews = plan_checkpoint_reviews(
                    checkpoints.values(), dated_amounts, changed_dates
                )
                for checkpoint_id, difference in reviews:
                    checkpoints[checkpoint_id] = replace(
                        checkpoints[checkpoint_id],
                        status=ReconciliationCheckpoint.NEEDS_REVIEW,
                        difference_cents=difference,
                    )

            balances: tuple[tuple[int, int], ...] = ()
            if snapshot.anchor is not None:
                balance_rows = sorted(
                    (
                        BalanceRecalculationRow(
                            row_id,
                            canonical_date_or_stored(ledger[row_id].transaction_date),
                            ledger[row_id].amount_cents,
                            ledger[row_id].balance_after_cents,
                            raw_data,
                        )
                        for row_id, raw_data in eligible.items()
                    ),
                    key=lambda row: (row.transaction_date, row.id),
                    reverse=True,
                )
                balances = plan_running_balances(
                    snapshot.anchor, balance_rows, snapshot.statement_sources
                )
                for transaction_id, balance in balances:
                    ledger[transaction_id] = replace(
                        ledger[transaction_id], balance_after_cents=balance
                    )
            effects.append(
                CsvFileEffects(
                    analysis=analysis,
                    new_transactions=tuple(new_transactions),
                    balance_updates=balances,
                    checkpoint_reviews=reviews,
                    repeats_file_index=repeated[0] if repeated is not None else None,
                    repeated_imported_count=repeated[1] if repeated is not None else 0,
                )
            )
        return CsvSelectionAnalysis(fingerprint, tuple(effects))

    @staticmethod
    def _validate_account(document: ParsedTransactionDocument, account: Account) -> None:
        source_account = document.account_number
        if source_account is not None and (
            not digits(source_account) or digits(source_account) != digits(account.account_number)
        ):
            raise ValueError("Source account number does not match the selected account")

    @staticmethod
    def _analyse_document(
        document: ParsedTransactionDocument,
        account: Account,
        ledger: Iterable[CsvLedgerRow],
        checkpoints: Iterable[ReconciliationCheckpoint],
        existing_batch: ImportBatch | None,
    ) -> CsvDocumentAnalysis:
        CsvAnalysisService._validate_account(document, account)
        if existing_batch is not None:
            return CsvDocumentAnalysis(document, account, existing_batch, (), None)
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
            decisions.append(CsvRowAnalysis(row, duplicate, enters))
        return CsvDocumentAnalysis(document, account, None, tuple(decisions), locked_through)
