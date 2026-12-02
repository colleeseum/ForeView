# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

import sqlite3
from contextlib import closing
from pathlib import Path

from domain.achieva_gic_analysis_snapshot import AchievaGicAnalysisSnapshot
from institution_support.registry import InstitutionRegistry
from repositories.account_ownership_repository import AccountOwnershipRepository
from repositories.account_repository import AccountRepository
from repositories.import_batch_repository import ImportBatchRepository
from repositories.person_repository import PersonRepository
from repositories.transaction_analysis_repository import TransactionAnalysisRepository


class AchievaGicAnalysisRepository:
    """Read one committed snapshot for Achieva destination and ledger analysis."""

    def __init__(self, database_path: Path) -> None:
        self._database_path = database_path

    def read(
        self, account_id: int, file_hashes: tuple[str, ...], registry: InstitutionRegistry
    ) -> AchievaGicAnalysisSnapshot:
        uri = self._database_path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            connection.execute("BEGIN")
            batches = ImportBatchRepository(connection)
            receipts = tuple((key, batches.get_by_hash(key)) for key in sorted(set(file_hashes)))
            accounts = AccountRepository(connection)
            selected = accounts.get(account_id)
            if selected is None:
                return AchievaGicAnalysisSnapshot(None, (), (), receipts, (), ())
            parent = None
            if any(batch is None for _, batch in receipts):
                linked = selected.linked_gic_parent_id
                parent = accounts.get(linked) if linked is not None else selected
            children = tuple(accounts.gic_children(parent.id)) if parent is not None else ()
            owners = (
                tuple(AccountOwnershipRepository(connection).list_for_account(parent.id))
                if parent is not None
                else ()
            )
            destinations = {item.id: item for item in (selected, *children)}
            ledgers = tuple(
                TransactionAnalysisRepository.read_account_snapshot(
                    connection, destinations[key], registry, track_snapshots=True
                )
                for key in sorted(destinations)
            )
            people = PersonRepository(connection)
            return AchievaGicAnalysisSnapshot(
                parent,
                children,
                ledgers,
                receipts,
                owners,
                tuple(
                    owner.person_id for owner in owners if people.get(owner.person_id) is not None
                ),
            )
