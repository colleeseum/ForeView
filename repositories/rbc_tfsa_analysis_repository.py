# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

import sqlite3
from contextlib import closing
from pathlib import Path

from domain.rbc_tfsa_analysis_snapshot import RbcTfsaAnalysisSnapshot
from institution_support.registry import InstitutionRegistry
from repositories.account_ownership_repository import AccountOwnershipRepository
from repositories.account_repository import AccountRepository
from repositories.balance_snapshot_repository import BalanceSnapshotRepository
from repositories.fixed_term_deposit_repository import FixedTermDepositRepository
from repositories.import_batch_repository import ImportBatchRepository
from repositories.person_repository import PersonRepository
from repositories.transaction_analysis_repository import TransactionAnalysisRepository


class RbcTfsaAnalysisRepository:
    """Read TFSA ledger, GIC and import facts within one read-only transaction."""

    def __init__(self, database_path: Path) -> None:
        self._database_path = database_path

    def read(
        self, account_id: int, file_hashes: tuple[str, ...], registry: InstitutionRegistry
    ) -> RbcTfsaAnalysisSnapshot:
        uri = self._database_path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            connection.execute("BEGIN")
            batches = ImportBatchRepository(connection)
            receipts = tuple((key, batches.get_by_hash(key)) for key in sorted(set(file_hashes)))
            accounts = AccountRepository(connection)
            parent = accounts.get(account_id)
            if parent is None:
                return RbcTfsaAnalysisSnapshot(receipts, None, (), (), (), (), ())
            parent_state = TransactionAnalysisRepository.read_account_snapshot(
                connection,
                parent,
                registry,
                track_snapshots=True,
                include_excluded_balance_rows=True,
            )
            # The route rebuilds the selected ledger on repeats, but the document importer
            # skips its GIC, provenance and ownership writes.
            if all(batch is not None for _, batch in receipts):
                return RbcTfsaAnalysisSnapshot(receipts, parent_state, (), (), (), (), ())
            children = accounts.gic_children_snapshot(account_id)
            balances = BalanceSnapshotRepository(connection)
            owners = tuple(AccountOwnershipRepository(connection).list_for_account(account_id))
            people = PersonRepository(connection)
            return RbcTfsaAnalysisSnapshot(
                receipts,
                parent_state,
                children,
                tuple(
                    (child.account.id, balances.evidence_for_account(child.account.id))
                    for child in children
                ),
                FixedTermDepositRepository(connection).evidence_for_account(account_id),
                owners,
                tuple(
                    owner.person_id for owner in owners if people.get(owner.person_id) is not None
                ),
            )
