# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field

from domain.account_ownership import AccountOwnership
from domain.balance_snapshot_evidence import BalanceSnapshotEvidence
from domain.fixed_term_deposit_snapshot import FixedTermDepositSnapshot
from domain.gic_account_snapshot import GicAccountSnapshot
from domain.import_batch import ImportBatch
from domain.transaction_account_snapshot import TransactionAccountSnapshot


@dataclass(frozen=True, slots=True)
class RbcTfsaAnalysisSnapshot:
    """Single committed view of the inputs to the RBC TFSA preview."""

    batches: tuple[tuple[str, ImportBatch | None], ...] = field(repr=False)
    parent: TransactionAccountSnapshot | None = field(repr=False)
    children: tuple[GicAccountSnapshot, ...] = field(repr=False)
    child_balances: tuple[tuple[int, tuple[BalanceSnapshotEvidence, ...]], ...] = field(repr=False)
    deposits: tuple[FixedTermDepositSnapshot, ...] = field(repr=False)
    owners: tuple[AccountOwnership, ...] = field(repr=False)
    owner_person_ids: tuple[int, ...]
