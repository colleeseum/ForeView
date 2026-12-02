# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field

from domain.account import Account
from domain.account_ownership import AccountOwnership
from domain.import_batch import ImportBatch
from domain.transaction_account_snapshot import TransactionAccountSnapshot


@dataclass(frozen=True, slots=True)
class AchievaGicAnalysisSnapshot:
    """The account tree, ledgers and receipts used in an Achieva selection."""

    parent: Account | None = field(repr=False)
    children: tuple[Account, ...] = field(repr=False)
    accounts: tuple[TransactionAccountSnapshot, ...] = field(repr=False)
    batches: tuple[tuple[str, ImportBatch | None], ...] = field(repr=False)
    owners: tuple[AccountOwnership, ...] = field(repr=False)
    existing_owner_person_ids: tuple[int, ...]
