# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class BalanceSnapshotEvidence:
    """Stored observation with exact monetary values and its replacement key."""

    id: int
    snapshot_date: str
    amount_cents: int
    source_sheet: str
    source_address: str = field(repr=False)
    contribution_cents: int | None
    lock_date: str | None
    maturity_date: str | None
    interest_rate: float | None

    @property
    def key(self) -> tuple[str, str, str]:
        return self.snapshot_date, self.source_sheet, self.source_address
