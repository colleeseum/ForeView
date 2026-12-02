# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

import sqlite3
from contextlib import closing
from pathlib import Path

from domain.gic_history_account_snapshot import GicHistoryAccountSnapshot
from domain.transaction_account_snapshot import TransactionAccountSnapshot
from institution_support.registry import InstitutionRegistry
from repositories.account_ownership_repository import AccountOwnershipRepository
from repositories.account_repository import AccountRepository
from repositories.import_batch_repository import ImportBatchRepository
from repositories.person_repository import PersonRepository
from repositories.transaction_analysis_repository import TransactionAnalysisRepository


class GicHistoryAccountRepository:
    """Capture the committed inputs to GIC history account and ledger proposals."""

    def __init__(self, database_path: Path) -> None:
        self._database_path = database_path

    def read(
        self, account_id: int, files: tuple[tuple[str, str], ...]
    ) -> GicHistoryAccountSnapshot:
        with closing(self._connect()) as connection:
            connection.execute("BEGIN")
            return self._read_accounts(connection, account_id, files)

    def read_with_ledgers(
        self, account_id: int, files: tuple[tuple[str, str], ...], registry: InstitutionRegistry
    ) -> tuple[GicHistoryAccountSnapshot, tuple[TransactionAccountSnapshot, ...]]:
        """Capture destinations and the ledgers they can affect in the same snapshot."""
        with closing(self._connect()) as connection:
            connection.execute("BEGIN")
            destinations = self._read_accounts(connection, account_id, files)
            # The transaction import route rebuilds the selected ledger even for an exact repeat.
            selected = destinations.selected or AccountRepository(connection).get(account_id)
            accounts = {
                account.id: account
                for account in (
                    selected,
                    destinations.parent,
                    *(child for _, child in destinations.children),
                )
                if account is not None
            }
            return destinations, tuple(
                TransactionAnalysisRepository.read_account_snapshot(
                    connection, accounts[key], registry, track_snapshots=True
                )
                for key in sorted(accounts)
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._database_path.resolve().as_uri() + "?mode=ro", uri=True)

    @staticmethod
    def _read_accounts(
        connection: sqlite3.Connection, account_id: int, files: tuple[tuple[str, str], ...]
    ) -> GicHistoryAccountSnapshot:
        batch_repository = ImportBatchRepository(connection)
        batches = {
            key: batch_repository.get_by_hash(key) for key in sorted({key for key, _ in files})
        }
        receipts = tuple(batches.items())
        certificates = sorted({certificate for key, certificate in files if batches[key] is None})
        if not certificates:
            return GicHistoryAccountSnapshot(None, None, receipts, (), (), ())
        accounts = AccountRepository(connection)
        selected = accounts.get(account_id)
        if selected is None:
            return GicHistoryAccountSnapshot(None, None, receipts, (), (), ())
        parent_id = selected.linked_gic_parent_id
        if parent_id is not None:
            return GicHistoryAccountSnapshot(
                selected, accounts.get(parent_id), receipts, (), (), ()
            )
        children = tuple(
            (certificate, accounts.find_gic_child_by_certificate(account_id, certificate))
            for certificate in certificates
        )
        owners = (
            tuple(AccountOwnershipRepository(connection).list_for_account(account_id))
            if any(child is None for _, child in children)
            else ()
        )
        people = PersonRepository(connection)
        return GicHistoryAccountSnapshot(
            selected,
            selected,
            receipts,
            children,
            owners,
            tuple(owner.person_id for owner in owners if people.get(owner.person_id) is not None),
        )
