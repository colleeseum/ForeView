# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BalanceRecalculationRow:
    """Transaction facts needed to rebuild one running balance."""

    id: int
    transaction_date: str
    amount_cents: int
    balance_after_cents: int | None
    raw_data: str | None
