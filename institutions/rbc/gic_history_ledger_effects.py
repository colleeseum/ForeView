# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field

from ingestion.analysis.statement_snapshot_effect import StatementSnapshotEffect
from ingestion.analysis.transaction_row_analysis import TransactionRowAnalysis
from institutions.rbc.gic_history_account_effects import GicHistoryAccountEffects


@dataclass(frozen=True, slots=True)
class GicHistoryLegEffects:
    """Decisions for one destination's activity. New IDs are local to its proposed ledger."""

    rows: tuple[TransactionRowAnalysis, ...] = field(repr=False)
    locked_through: str | None
    new_transactions: tuple[tuple[int, int], ...]
    checkpoint_reviews: tuple[tuple[int, int], ...]
    closing_snapshot: StatementSnapshotEffect | None


@dataclass(frozen=True, slots=True)
class GicHistoryBalanceEffects:
    account_id: int | None
    child_creation_file_index: int | None
    updates: tuple[tuple[int, int], ...]


@dataclass(frozen=True, slots=True)
class GicHistoryFileEffects:
    accounts: GicHistoryAccountEffects
    gic: GicHistoryLegEffects | None
    savings: GicHistoryLegEffects | None
    balance_updates: tuple[GicHistoryBalanceEffects, ...]
    batch_row_count: int


@dataclass(frozen=True, slots=True)
class GicHistoryLedgerAnalysis:
    state_fingerprint: str
    files: tuple[GicHistoryFileEffects, ...] = field(repr=False)
