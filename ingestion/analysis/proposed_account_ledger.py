# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date

from domain.balance_anchor import BalanceAnchor
from domain.balance_recalculation_row import BalanceRecalculationRow
from domain.calendar_date import canonical_date_or_stored, parse_calendar_date
from domain.deposit_statement_summary import DepositStatementSummary
from domain.reconciliation_checkpoint import ReconciliationCheckpoint
from domain.reconciliation_period import (
    DatedAmount,
    period_totals_cents,
    plan_checkpoint_reviews,
    superseded_checkpoint_ids,
)
from domain.statement_balance_comparison import StatementBalanceComparison
from domain.statement_reconciliation import StatementReconciliation
from domain.transaction_account_snapshot import TransactionAccountSnapshot
from domain.transaction_analysis_ledger_row import TransactionAnalysisLedgerRow
from domain.validation_error import ValidationError
from ingestion.analysis.statement_snapshot_effect import StatementSnapshotEffect
from ingestion.parsing.parsed_transaction import ParsedTransaction
from ingestion.running_balances import plan_running_balances


class ProposedAccountLedger:
    """Request-local state shared by the files in one ordered proposal."""

    def __init__(
        self,
        snapshot: TransactionAccountSnapshot,
        statement_sources: tuple[str, ...],
        reconciliations: tuple[StatementReconciliation, ...] = (),
    ) -> None:
        self.account = snapshot.account
        self.rows = {row.id: row for row in snapshot.ledger}
        self.checkpoints = {checkpoint.id: checkpoint for checkpoint in snapshot.checkpoints}
        self._anchor = snapshot.anchor
        self._balance_rows = {row.id: row.raw_data for row in snapshot.balance_rows}
        self._excluded_sources = snapshot.excluded_sources
        self._statement_sources = statement_sources
        self._snapshots = {
            observation.key: observation.id for observation in snapshot.balance_snapshots
        }
        self._proposed_snapshots: dict[tuple[str, str, str], int] = {}
        self._statement_periods = {
            (record.statement_start, record.statement_end) for record in reconciliations
        }
        self._next_transaction_id = max(self.rows, default=0) + 1
        self._next_checkpoint_id = min(min(self.checkpoints, default=0), 0) - 1

    def add_transaction(self, row: ParsedTransaction) -> int:
        transaction_id = self._next_transaction_id
        self._next_transaction_id += 1
        self.rows[transaction_id] = TransactionAnalysisLedgerRow(
            transaction_id,
            row.transaction_date,
            row.amount_cents,
            row.description,
            row.source_balance_cents,
            row.transaction_type,
        )
        self._balance_rows[transaction_id] = row.raw_data
        return transaction_id

    def review_checkpoints(self, changed_dates: list[str]) -> tuple[tuple[int, int], ...]:
        if not changed_dates:
            return ()
        reviews = plan_checkpoint_reviews(
            self.checkpoints.values(), self._dated_amounts(), changed_dates
        )
        for checkpoint_id, difference in reviews:
            self.checkpoints[checkpoint_id] = replace(
                self.checkpoints[checkpoint_id],
                status=ReconciliationCheckpoint.NEEDS_REVIEW,
                difference_cents=difference,
            )
        return reviews

    def reconcile_statement(
        self, summary: DepositStatementSummary
    ) -> tuple[StatementBalanceComparison, int | None, tuple[int, ...]]:
        period = summary.statement_start, summary.statement_end
        if period in self._statement_periods:
            raise ValueError("A different statement already exists for this account and period")
        start, end = (date.fromisoformat(value) for value in period)
        net_change, count = period_totals_cents(self._dated_amounts(), start, end)
        comparison = StatementBalanceComparison.compare(summary, net_change, count)
        self._statement_periods.add(period)
        if comparison.status != "reconciled":
            return comparison, None, ()

        superseded = superseded_checkpoint_ids(self.checkpoints.values(), start, end)
        for checkpoint_id in superseded:
            del self.checkpoints[checkpoint_id]
        checkpoint_id = self._next_checkpoint_id
        self._next_checkpoint_id -= 1
        self.checkpoints[checkpoint_id] = ReconciliationCheckpoint(
            id=checkpoint_id,
            account_id=self.account.id,
            period_start=summary.statement_start,
            reconciled_through=summary.statement_end,
            closing_balance_cents=summary.closing_balance_cents,
            net_change_cents=comparison.net_change_cents,
            transaction_count=comparison.transaction_count,
            source="statement",
            status=ReconciliationCheckpoint.RECONCILED,
            difference_cents=None,
            created_at="",
        )
        return comparison, checkpoint_id, superseded

    def upsert_snapshot(
        self,
        snapshot_date: str,
        amount_cents: int,
        source_sheet: str,
        filename: str,
        file_index: int,
    ) -> StatementSnapshotEffect:
        if amount_cents < 0:
            raise ValidationError("input_balance_cannot_be_negative", "Balance cannot be negative")
        key = snapshot_date, source_sheet, filename
        replaced_file = self._proposed_snapshots.get(key)
        effect = StatementSnapshotEffect(
            self.account.id,
            snapshot_date,
            amount_cents,
            source_sheet,
            filename,
            replaces_snapshot_id=self._snapshots.get(key) if replaced_file is None else None,
            replaces_file_index=replaced_file,
        )
        self._proposed_snapshots[key] = file_index
        day = parse_calendar_date(snapshot_date)
        if day is not None:
            canonical = day.isoformat()
            # SQLite chooses the last inserted observation when valid dates tie.
            if self._anchor is None or canonical >= self._anchor.snapshot_date:
                self._anchor = BalanceAnchor(canonical, amount_cents)
        return effect

    def set_balance_exclusions(self, sources: tuple[str, ...]) -> None:
        """Reapply balance-source policy after a proposed account or snapshot change."""
        self._excluded_sources = sources

    def _balance_row_allowed(self, raw_data: str | None) -> bool:
        data = json.loads(raw_data) if raw_data else None
        source = data.get("source") if isinstance(data, dict) else None
        return source not in self._excluded_sources

    def rebuild_balances(self) -> tuple[tuple[int, int], ...]:
        if self._anchor is None:
            return ()
        rows = sorted(
            (
                BalanceRecalculationRow(
                    row_id,
                    canonical_date_or_stored(self.rows[row_id].transaction_date),
                    self.rows[row_id].amount_cents,
                    self.rows[row_id].balance_after_cents,
                    raw_data,
                )
                for row_id, raw_data in self._balance_rows.items()
                if not self._excluded_sources or self._balance_row_allowed(raw_data)
            ),
            key=lambda row: (row.transaction_date, row.id),
            reverse=True,
        )
        updates = plan_running_balances(self._anchor, rows, self._statement_sources)
        for transaction_id, balance in updates:
            self.rows[transaction_id] = replace(
                self.rows[transaction_id], balance_after_cents=balance
            )
        return updates

    def _dated_amounts(self) -> tuple[DatedAmount, ...]:
        return tuple((row.transaction_date, row.amount_cents) for row in self.rows.values())
