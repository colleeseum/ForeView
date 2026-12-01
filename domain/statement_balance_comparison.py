# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass
from decimal import Decimal

from domain.deposit_statement_summary import DepositStatementSummary


@dataclass(frozen=True, slots=True)
class StatementBalanceComparison:
    """Compare a statement's balance change with inclusive ledger totals."""

    transaction_count: int
    net_change_cents: int
    difference_cents: int
    status: str

    @classmethod
    def compare(
        cls, statement: DepositStatementSummary, net_change_cents: int, transaction_count: int
    ) -> "StatementBalanceComparison":
        difference = int(
            Decimal(statement.opening_balance_cents)
            + net_change_cents
            - statement.closing_balance_cents
        )
        if transaction_count == 0:
            status = "no_matching_transactions"
        elif abs(difference) <= 1:
            status = "reconciled"
        else:
            status = "difference"
        return cls(transaction_count, net_change_cents, difference, status)
