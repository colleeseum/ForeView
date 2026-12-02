# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

from dataclasses import dataclass

from domain.money import MoneyInput


@dataclass(frozen=True, slots=True)
class GicTerms:
    """Identity and terms stored on an imported GIC account."""

    account_number: str
    interest_rate: float | None = None
    start_date: str | None = None
    maturity_date: str | None = None
    maturity_value: MoneyInput | None = None
    principal: MoneyInput | None = None
    redeemable: bool = False
