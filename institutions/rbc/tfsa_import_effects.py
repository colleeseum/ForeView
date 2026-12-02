# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field

from domain.account_ownership import AccountOwnership
from domain.import_batch import ImportBatch
from ingestion.analysis.statement_snapshot_effect import StatementSnapshotEffect
from ingestion.analysis.transaction_row_analysis import TransactionRowAnalysis
from institutions.rbc.tfsa_evidence import ParsedRbcTfsaDocument, RbcTfsaGicEvidence


@dataclass(frozen=True, slots=True)
class TfsaRecordReference:
    """An existing ID or the file and GIC positions that introduce the record."""

    stored_id: int | None = None
    created_at_position: tuple[int, int] | None = None


@dataclass(frozen=True, slots=True)
class TfsaGicEffect:
    """One GIC update includes the linked account and the legacy deposit upsert."""

    child: TfsaRecordReference
    child_name: str | None = field(repr=False)
    child_account_number: str = field(repr=False)
    account_type: str
    institution: str | None
    tax_treatment: str
    copied_ownership: tuple[AccountOwnership, ...] = field(repr=False)
    deposit: TfsaRecordReference
    deposit_name: str = field(repr=False)
    deposit_renewal_rule: str
    terms: RbcTfsaGicEvidence = field(repr=False)
    snapshot: StatementSnapshotEffect | None = field(repr=False)


@dataclass(frozen=True, slots=True)
class TfsaFileEffects:
    document: ParsedRbcTfsaDocument = field(repr=False)
    account_id: int
    existing_batch: ImportBatch | None = field(repr=False)
    repeats_file_index: int | None
    batch_row_count: int
    rows: tuple[TransactionRowAnalysis, ...] = field(repr=False)
    locked_through: str | None
    new_transactions: tuple[tuple[int, int], ...]
    checkpoint_reviews: tuple[tuple[int, int], ...]
    parent_balance_includes_children: bool | None
    parent_snapshot: StatementSnapshotEffect | None = field(repr=False)
    gics: tuple[TfsaGicEffect, ...] = field(repr=False)
    balance_updates: tuple[tuple[int, int], ...]


@dataclass(frozen=True, slots=True)
class TfsaImportAnalysis:
    state_fingerprint: str
    files: tuple[TfsaFileEffects, ...] = field(repr=False)
