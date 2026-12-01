# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class DepositStatementSummary:
    """Reported deposit-account balances and optional totals in cents."""

    account_number: str = field(repr=False)
    statement_start: str
    statement_end: str
    opening_balance_cents: int
    closing_balance_cents: int
    statement_deposits_cents: int | None = None
    statement_withdrawals_cents: int | None = None
