# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field

from ingestion.analysis.transaction_document_analysis import TransactionDocumentAnalysis


@dataclass(frozen=True, slots=True)
class TransactionFileEffects:
    """Effects of one file in selection order.

    New transaction references pair a source row number with an ID local to the
    proposal. Other transaction IDs refer to stored rows. A repeat of a proposed
    batch points to the zero-based index of its first file.
    """

    analysis: TransactionDocumentAnalysis = field(repr=False)
    new_transactions: tuple[tuple[int, int], ...] = ()
    balance_updates: tuple[tuple[int, int], ...] = field(default=(), repr=False)
    checkpoint_reviews: tuple[tuple[int, int], ...] = field(default=(), repr=False)
    repeats_file_index: int | None = None
    repeated_imported_count: int = 0

    @property
    def status(self) -> str:
        return "already_imported" if self.repeats_file_index is not None else self.analysis.status

    @property
    def duplicate_count(self) -> int:
        if self.repeats_file_index is not None:
            return self.repeated_imported_count
        return self.analysis.duplicate_count

    @property
    def batch_row_count(self) -> int:
        return self.analysis.new_count
