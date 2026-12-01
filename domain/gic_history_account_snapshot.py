# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field

from domain.account import Account
from domain.account_ownership import AccountOwnership
from domain.import_batch import ImportBatch


@dataclass(frozen=True, slots=True)
class GicHistoryAccountSnapshot:
    """Committed account, certificate, batch and ownership facts for a selection."""

    selected: Account | None = field(repr=False)
    parent: Account | None = field(repr=False)
    batches: tuple[tuple[str, ImportBatch | None], ...] = field(repr=False)
    children: tuple[tuple[str, Account | None], ...] = field(repr=False)
    owners: tuple[AccountOwnership, ...] = field(repr=False)
    existing_owner_person_ids: tuple[int, ...] = field(repr=False)
