# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class AccountBalanceEffects:
    """Running-balance updates for one affected account, expressed in cents."""

    account_id: int
    updates: tuple[tuple[int, int], ...] = field(repr=False)
