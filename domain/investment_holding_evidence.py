# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class InvestmentHoldingEvidence:
    """Stored holding values and the exact key used to replace them."""

    id: int
    account_id: int
    valuation_date: str
    asset_class: str | None
    fund_code: str
    fund_name: str = field(repr=False)
    units: float
    unit_price: float
    market_value_cents: int
    allocation_pct: float | None
    source_filename: str = field(repr=False)

    @property
    def key(self) -> tuple[int, str, str, str]:
        return self.account_id, self.valuation_date, self.fund_code, self.source_filename
