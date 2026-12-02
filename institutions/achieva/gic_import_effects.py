# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field

from domain.account_ownership import AccountOwnership
from domain.import_batch import ImportBatch
from ingestion.analysis.account_balance_effects import AccountBalanceEffects
from ingestion.analysis.statement_snapshot_effect import StatementSnapshotEffect
from ingestion.analysis.transaction_row_analysis import TransactionRowAnalysis
from institutions.achieva.gic_account_rules import AchievaChildCreation
from institutions.achieva.gic_evidence import ParsedAchievaGic


@dataclass(frozen=True, slots=True)
class AchievaGicFileEffects:
    document: ParsedAchievaGic = field(repr=False)
    parent_account_id: int | None = None
    child_account_id: int | None = None
    child_creation_file_index: int | None = None
    new_child: AchievaChildCreation | None = field(default=None, repr=False)
    copied_ownership: tuple[AccountOwnership, ...] = field(default=(), repr=False)
    clears_child_rate: bool = False
    closing_snapshot: StatementSnapshotEffect | None = field(default=None, repr=False)
    existing_batch: ImportBatch | None = field(default=None, repr=False)
    repeats_file_index: int | None = None
    batch_row_count: int = 0
    rows: tuple[TransactionRowAnalysis, ...] = field(default=(), repr=False)
    locked_through: str | None = None
    new_transactions: tuple[tuple[int, int], ...] = ()
    checkpoint_reviews: tuple[tuple[int, int], ...] = ()
    selected_balance_updates: AccountBalanceEffects | None = None


@dataclass(frozen=True, slots=True)
class AchievaGicImportAnalysis:
    state_fingerprint: str
    files: tuple[AchievaGicFileEffects, ...] = field(repr=False)
