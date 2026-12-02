# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

import sqlite3
from contextlib import closing
from pathlib import Path

from domain.manulife_analysis_snapshot import ManulifeAnalysisSnapshot, ManulifeFileRead
from institution_support.registry import InstitutionRegistry
from repositories.account_repository import AccountRepository
from repositories.import_batch_repository import ImportBatchRepository
from repositories.investment_holding_repository import InvestmentHoldingRepository
from repositories.transaction_analysis_repository import TransactionAnalysisRepository


class ManulifeAnalysisRepository:
    """Read batch, selected-account and holding facts in a single SQLite snapshot."""

    def __init__(self, database_path: Path) -> None:
        self._database_path = database_path

    def read(
        self,
        account_id: int,
        selection: tuple[ManulifeFileRead, ...],
        registry: InstitutionRegistry,
    ) -> ManulifeAnalysisSnapshot:
        uri = self._database_path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            connection.execute("BEGIN")
            batch_repository = ImportBatchRepository(connection)
            batches = {
                key: batch_repository.get_by_hash(key)
                for key in sorted({item.file_hash for item in selection})
            }
            accounts = AccountRepository(connection)
            selected = accounts.get(account_id)
            ledger = (
                TransactionAnalysisRepository.read_account_snapshot(
                    connection, selected, registry, track_snapshots=True
                )
                if selected is not None
                else None
            )
            scopes: dict[tuple[int, str, str], set[str]] = {}
            for item in selection:
                batch = batches[item.file_hash]
                target = account_id if batch is None else batch.account_id or None
                if target is not None:
                    for day, code in item.holding_keys:
                        scopes.setdefault((target, day, item.filename), set()).add(code)
            holdings = InvestmentHoldingRepository(connection)
            return ManulifeAnalysisSnapshot(
                tuple(batches.items()),
                ledger,
                tuple(
                    holding
                    for scope in sorted(scopes)
                    for holding in holdings.evidence_for_scope(*scope)
                    if holding.fund_code in scopes[scope]
                ),
                tuple(
                    target
                    for target in sorted({scope[0] for scope in scopes})
                    if accounts.get(target) is not None
                ),
            )
