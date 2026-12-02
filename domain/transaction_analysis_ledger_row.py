# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class TransactionAnalysisLedgerRow:
    """Stored matching facts with authoritative integer-cent money."""

    id: int
    transaction_date: str
    amount_cents: int
    description: str | None = field(repr=False)
    balance_after_cents: int | None
    transaction_type: str = "unclassified"
