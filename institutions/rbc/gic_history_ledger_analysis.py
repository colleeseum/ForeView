# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

import hashlib
import json
from collections.abc import Sequence
from dataclasses import asdict, replace

from domain.transaction_account_snapshot import TransactionAccountSnapshot
from ingestion.analysis.proposed_account_ledger import ProposedAccountLedger
from ingestion.analysis.statement_snapshot_effect import StatementSnapshotEffect
from ingestion.analysis.transaction_occurrences import analyse_occurrences
from ingestion.parsing.parsed_transaction import ParsedTransaction
from institution_support.registry import institution_registry
from institutions.rbc.gic_history_account_planner import (
    RbcGicHistoryAccountPlanner,
    gic_history_file_keys,
)
from institutions.rbc.gic_history_account_rules import GicHistoryChildCreation
from institutions.rbc.gic_history_ledger_effects import (
    GicHistoryBalanceEffects,
    GicHistoryFileEffects,
    GicHistoryLedgerAnalysis,
    GicHistoryLegEffects,
)
from institutions.rbc.gic_history_parser import ParsedRbcGicHistory, legacy_activity_row
from institutions.rbc.raw_sources import (
    RBC_GIC_HISTORY_SNAPSHOT_SOURCE,
    RBC_GIC_PDF,
    RBC_GIC_PDF_CASH,
)
from repositories.gic_history_account_repository import GicHistoryAccountRepository


class RbcGicHistoryLedgerAnalysis:
    """Replay explicitly selected GIC history imports against request-local ledgers."""

    def __init__(self, repository: GicHistoryAccountRepository) -> None:
        self._repository = repository

    def analyse(
        self, account_id: int, documents: Sequence[ParsedRbcGicHistory]
    ) -> GicHistoryLedgerAnalysis:
        selection = tuple(documents)
        registry = institution_registry()
        destinations, snapshots = self._repository.read_with_ledgers(
            account_id, gic_history_file_keys(selection), registry
        )
        plan = RbcGicHistoryAccountPlanner.plan_snapshot(account_id, selection, destinations)
        statement_sources = tuple(sorted(registry.statement_sources()))
        excluded_sources = tuple(sorted(registry.balance_excluded_sources()))
        starting_state = json.dumps(
            {
                "accounts": plan.state_fingerprint,
                "ledgers": [asdict(snapshot) for snapshot in snapshots],
                "statement_sources": statement_sources,
                "excluded_sources": excluded_sources,
            },
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        fingerprint = hashlib.sha256(
            f"rbc-gic-history-ledgers-v1:{starting_state}".encode()
        ).hexdigest()
        ledgers = {
            snapshot.account.id: ProposedAccountLedger(snapshot, statement_sources)
            for snapshot in snapshots
        }
        proposed: dict[int, ProposedAccountLedger] = {}
        selected = ledgers.get(account_id)
        files: list[GicHistoryFileEffects] = []
        for index, accounts in enumerate(plan.files):
            gic = savings = None
            rebuilds: list[GicHistoryBalanceEffects] = []
            if accounts.existing_batch is not None:
                imported = accounts.existing_batch.row_count
            elif accounts.repeats_file_index is not None:
                imported = files[accounts.repeats_file_index].batch_row_count
            else:
                parent_id = accounts.parent_account_id
                assert parent_id is not None
                parent = ledgers[parent_id]
                creation_index = accounts.child_creation_file_index
                if accounts.new_child is not None:
                    proposed[index] = _new_child_ledger(
                        accounts.new_child, index, statement_sources, excluded_sources
                    )
                if creation_index is not None:
                    child = proposed[creation_index]
                else:
                    assert accounts.child_account_id is not None
                    child = ledgers[accounts.child_account_id]
                evidence = accounts.document.evidence
                filename = accounts.document.source.filename
                gic = _analyse_leg(child, evidence.gic_rows, RBC_GIC_PDF)
                savings = _analyse_leg(parent, evidence.savings_rows, RBC_GIC_PDF_CASH)
                gic = replace(
                    gic,
                    closing_snapshot=replace(
                        _closing_snapshot(
                            child,
                            evidence.statement_date,
                            evidence.closing_value_cents,
                            filename,
                            index,
                        ),
                        account_id=accounts.child_account_id,
                    ),
                )
                if evidence.savings_closing_cents is not None:
                    savings = replace(
                        savings,
                        closing_snapshot=_closing_snapshot(
                            parent,
                            evidence.statement_date,
                            evidence.savings_closing_cents,
                            filename,
                            index,
                        ),
                    )
                imported = len(gic.new_transactions) + len(savings.new_transactions)
                rebuilds.append(
                    GicHistoryBalanceEffects(
                        accounts.child_account_id, creation_index, child.rebuild_balances()
                    )
                )
            # The route runs a rebuild for its selected account after every result.
            # Repeating the prior rebuild on the same ledger would yield the same balances.
            if selected is not None and (not rebuilds or rebuilds[0].account_id != account_id):
                rebuilds.append(
                    GicHistoryBalanceEffects(account_id, None, selected.rebuild_balances())
                )
            files.append(GicHistoryFileEffects(accounts, gic, savings, tuple(rebuilds), imported))
        return GicHistoryLedgerAnalysis(fingerprint, tuple(files))


def _new_child_ledger(
    creation: GicHistoryChildCreation,
    index: int,
    statement_sources: tuple[str, ...],
    excluded_sources: tuple[str, ...],
) -> ProposedAccountLedger:
    account = replace(
        creation.parent,
        id=-index - 1,
        name=creation.name,
        account_number=creation.account_number,
        asset_kind="gic",
        parent_account_id=creation.parent.id,
        balance_includes_children=False,
        current_interest_rate=None,
        start_date=None,
        maturity_date=None,
        maturity_value=None,
        principal=None,
        redeemable=creation.redeemable,
        external_provider=None,
        external_account_id=None,
    )
    snapshot = TransactionAccountSnapshot(account, (), (), None, (), excluded_sources, ())
    return ProposedAccountLedger(snapshot, statement_sources)


def _analyse_leg(
    ledger: ProposedAccountLedger,
    rows: tuple[ParsedTransaction, ...],
    source: str,
) -> GicHistoryLegEffects:
    # The direct writer matches stored date keys, including their original spelling.
    decisions, lock = analyse_occurrences(
        rows, ledger.rows.values(), ledger.checkpoints.values(), match_calendar_dates=False
    )
    inserted = []
    changed_dates = []
    for decision in decisions:
        if decision.duplicate:
            continue
        row = decision.row
        raw = json.dumps({"source": source, **legacy_activity_row(row)}, sort_keys=True)
        inserted.append((row.row_number, ledger.add_transaction(replace(row, raw_data=raw))))
        if decision.enters_reconciled_period:
            changed_dates.append(row.transaction_date)
    reviews = ledger.review_checkpoints(changed_dates)
    return GicHistoryLegEffects(decisions, lock, tuple(inserted), reviews, None)


def _closing_snapshot(
    ledger: ProposedAccountLedger, day: str, cents: int, filename: str, index: int
) -> StatementSnapshotEffect:
    return ledger.upsert_snapshot(day, cents, RBC_GIC_HISTORY_SNAPSHOT_SOURCE, filename, index)
