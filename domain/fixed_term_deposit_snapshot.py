# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class FixedTermDepositSnapshot:
    """Exact committed state of one legacy fixed-term deposit."""

    id: int
    name: str = field(repr=False)
    principal_cents: int
    interest_rate: float
    start_date: str
    maturity_date: str
    maturity_value_cents: int | None
    source_filename: str | None = field(repr=False)
    redeemable: bool
    renewal_rule: str
