# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Record reconciled ledger periods and detect later changes to them."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import date, timedelta

from domain.money import MoneyInput, from_cents, optional_decimal_from_cents
from domain.reconciliation_checkpoint import ReconciliationCheckpoint
from domain.reconciliation_period import plan_checkpoint_reviews, superseded_checkpoint_ids
from repositories.reconciliation_checkpoint_repository import (
    ReconciliationCheckpointRepository,
)
from repositories.transaction_repository import TransactionRepository


class ReconciliationCheckpointService:
    """Keep each account's reconciled periods and flag those an import has changed."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._checkpoints = ReconciliationCheckpointRepository(connection)
        self._transactions = TransactionRepository(connection)

    def record_statement(
        self, account_id: int, period_start: str, period_end: str, closing_balance: MoneyInput
    ) -> ReconciliationCheckpoint:
        """A statement period whose ledger activity matched the statement."""
        return self._record(
            account_id,
            self._canonical_date(period_start),
            self._canonical_date(period_end),
            closing_balance,
            "statement",
        )

    def record_known_balance(
        self, account_id: int, reconciled_through: str, balance: MoneyInput
    ) -> ReconciliationCheckpoint:
        """A known balance that matched the ledger; covers everything since the last period."""
        reconciled_through = self._canonical_date(reconciled_through)
        previous = []
        for checkpoint in self._checkpoints.active_for_account(account_id):
            try:
                stored_date = self._canonical_date(checkpoint.reconciled_through)
            except ValueError:
                continue
            if stored_date < reconciled_through:
                previous.append(stored_date)
        period_start = (
            (date.fromisoformat(max(previous)) + timedelta(days=1)).isoformat()
            if previous
            else None
        )
        return self._record(account_id, period_start, reconciled_through, balance, "manual")

    def withdraw_known_balance(self, account_id: int, reconciled_through: str) -> None:
        """Retire the manual reconciliation of a date that is being reconciled again."""
        reconciled_through = self._canonical_date(reconciled_through)
        for checkpoint in self._checkpoints.active_for_account(account_id):
            try:
                stored_date = self._canonical_date(checkpoint.reconciled_through)
            except ValueError:
                continue
            if checkpoint.source == "manual" and stored_date == reconciled_through:
                self._checkpoints.set_status(
                    checkpoint.id,
                    ReconciliationCheckpoint.SUPERSEDED,
                    optional_decimal_from_cents(checkpoint.difference_cents),
                )

    def locked_through(self, account_id: int) -> str | None:
        """The latest date covered by a reconciled period, if any."""
        checkpoints = self._checkpoints.active_for_account(account_id)
        dates = []
        for checkpoint in checkpoints:
            try:
                dates.append(self._canonical_date(checkpoint.reconciled_through))
            except ValueError:
                continue
        return max(dates, default=None)

    def active(self, account_id: int) -> list[ReconciliationCheckpoint]:
        return self._checkpoints.active_for_account(account_id)

    def recheck(
        self, account_id: int, changed_dates: Iterable[str]
    ) -> list[ReconciliationCheckpoint]:
        """Flag reconciled periods whose ledger no longer matches what was reconciled.

        Returns the checkpoints now needing review.
        """
        dates = tuple(changed_dates)
        checkpoints = self._checkpoints.active_for_account(account_id)
        if not dates or not checkpoints:
            return []
        updates = plan_checkpoint_reviews(
            checkpoints, self._transactions.dated_amounts(account_id), dates
        )
        flagged = []
        for checkpoint_id, difference_cents in updates:
            self._checkpoints.set_status(
                checkpoint_id, ReconciliationCheckpoint.NEEDS_REVIEW, from_cents(difference_cents)
            )
            refreshed = self._checkpoints.get(checkpoint_id)
            if refreshed is not None:
                flagged.append(refreshed)
        return flagged

    def _record(
        self,
        account_id: int,
        period_start: str | None,
        period_end: str,
        closing_balance: MoneyInput,
        source: str,
    ) -> ReconciliationCheckpoint:
        # A new reconciliation replaces earlier ones for any part of the same period.
        checkpoints = {
            checkpoint.id: checkpoint
            for checkpoint in self._checkpoints.active_for_account(account_id)
        }
        start = date.fromisoformat(period_start) if period_start is not None else None
        for checkpoint_id in superseded_checkpoint_ids(
            checkpoints.values(), start, date.fromisoformat(period_end)
        ):
            self._checkpoints.set_status(
                checkpoint_id,
                ReconciliationCheckpoint.SUPERSEDED,
                optional_decimal_from_cents(checkpoints[checkpoint_id].difference_cents),
            )
        net_cents, count = self._transactions.period_totals_cents(
            account_id, period_start, period_end
        )
        return self._checkpoints.create(
            account_id,
            period_start=period_start,
            reconciled_through=period_end,
            closing_balance=closing_balance,
            net_change=from_cents(net_cents),
            transaction_count=count,
            source=source,
        )

    @staticmethod
    def _canonical_date(value: str) -> str:
        return date.fromisoformat(value).isoformat()
