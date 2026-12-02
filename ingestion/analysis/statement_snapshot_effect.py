# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class StatementSnapshotEffect:
    """Closing balance upsert with the exact storage key and replacement provenance."""

    account_id: int | None
    snapshot_date: str
    amount_cents: int
    source_sheet: str
    source_address: str = field(repr=False)
    replaces_snapshot_id: int | None = None
    replaces_file_index: int | None = None
    interest_rate: float | None = None
    lock_date: str | None = None
    maturity_date: str | None = None
