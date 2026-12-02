# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field

from domain.import_batch import ImportBatch
from ingestion.analysis.account_balance_effects import AccountBalanceEffects
from ingestion.analysis.statement_snapshot_effect import StatementSnapshotEffect
from ingestion.analysis.transaction_row_analysis import TransactionRowAnalysis
from institutions.manulife.rrsp_evidence import ManulifeHolding, ParsedManulifeRrsp


@dataclass(frozen=True, slots=True)
class ManulifeHoldingEffect:
    account_id: int
    source_filename: str = field(repr=False)
    holding: ManulifeHolding = field(repr=False)
    replaces_holding_id: int | None
    replaces_position: tuple[int, int] | None


@dataclass(frozen=True, slots=True)
class ManulifeFileEffects:
    document: ParsedManulifeRrsp = field(repr=False)
    account_id: int | None
    existing_batch: ImportBatch | None = field(default=None, repr=False)
    repeats_file_index: int | None = None
    batch_row_count: int = 0
    rows: tuple[TransactionRowAnalysis, ...] = field(default=(), repr=False)
    locked_through: str | None = None
    new_transactions: tuple[tuple[int, int], ...] = ()
    checkpoint_reviews: tuple[tuple[int, int], ...] = ()
    balance_snapshots: tuple[StatementSnapshotEffect, ...] = field(default=(), repr=False)
    holdings: tuple[ManulifeHoldingEffect, ...] = field(default=(), repr=False)
    selected_balance_updates: AccountBalanceEffects | None = None


@dataclass(frozen=True, slots=True)
class ManulifeRrspImportAnalysis:
    state_fingerprint: str
    files: tuple[ManulifeFileEffects, ...] = field(repr=False)
