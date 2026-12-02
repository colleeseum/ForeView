# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

import hashlib
import json
from collections.abc import Sequence
from dataclasses import asdict, replace

from domain.account_ownership import validate_owner_shares
from domain.achieva_gic_analysis_snapshot import AchievaGicAnalysisSnapshot
from domain.transaction_account_snapshot import TransactionAccountSnapshot
from ingestion.analysis.account_balance_effects import AccountBalanceEffects
from ingestion.analysis.proposed_account_ledger import ProposedAccountLedger
from ingestion.analysis.transaction_occurrences import analyse_occurrences
from institution_support.registry import institution_registry
from institutions.achieva.gic_account_rules import AchievaChildCreation, matches_gic_name
from institutions.achieva.gic_evidence import ParsedAchievaGic
from institutions.achieva.gic_import_effects import AchievaGicFileEffects, AchievaGicImportAnalysis
from institutions.achieva.raw_sources import ACHIEVA_GIC_SNAPSHOT_SOURCE
from repositories.achieva_gic_analysis_repository import AchievaGicAnalysisRepository


class AchievaGicAnalysis:
    """Propose the ordered effects of importing Achieva GIC statements."""

    def __init__(self, repository: AchievaGicAnalysisRepository) -> None:
        self._repository = repository

    def analyse(
        self, account_id: int, documents: Sequence[ParsedAchievaGic]
    ) -> AchievaGicImportAnalysis:
        selection = tuple(documents)
        if not selection:
            raise ValueError("Select at least one Achieva GIC document")
        keys = tuple(document.source.content_hash for document in selection)
        registry = institution_registry()
        before = self._repository.read(account_id, keys, registry)
        sources = tuple(sorted(registry.statement_sources()))
        payload = json.dumps(
            (account_id, asdict(before), sources),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        fingerprint = hashlib.sha256(f"achieva-gic-selection-v1:{payload}".encode()).hexdigest()
        ledgers = {
            state.account.id: ProposedAccountLedger(state, sources) for state in before.accounts
        }
        selected = ledgers.get(account_id)
        children = [(ledgers[child.id], None) for child in before.children]
        planning = _AchievaSelection(before, sources, children)
        batches = dict(before.batches)
        first_files: dict[str, int] = {}
        effects: list[AchievaGicFileEffects] = []
        for index, (key, document) in enumerate(zip(keys, selection, strict=True)):
            batch = batches[key]
            if batch is not None:
                effect = AchievaGicFileEffects(
                    document,
                    child_account_id=batch.account_id,
                    existing_batch=batch,
                    batch_row_count=batch.row_count,
                )
            elif key in first_files:
                first = first_files[key]
                original = effects[first]
                effect = AchievaGicFileEffects(
                    document,
                    parent_account_id=original.parent_account_id,
                    child_account_id=original.child_account_id,
                    child_creation_file_index=original.child_creation_file_index,
                    repeats_file_index=first,
                    batch_row_count=original.batch_row_count,
                )
            else:
                effect = planning.add_file(document, index)
                first_files[key] = index
            # Only the transaction route rebuilds balances, and only for its selected account.
            if selected is not None:
                effect = replace(
                    effect,
                    selected_balance_updates=AccountBalanceEffects(
                        account_id, selected.rebuild_balances()
                    ),
                )
            effects.append(effect)
        return AchievaGicImportAnalysis(fingerprint, tuple(effects))


class _AchievaSelection:
    def __init__(
        self,
        before: AchievaGicAnalysisSnapshot,
        sources: tuple[str, ...],
        children: Sequence[tuple[ProposedAccountLedger, int | None]],
    ) -> None:
        self._before = before
        self._sources = sources
        self._children = list(children)

    def add_file(self, document: ParsedAchievaGic, index: int) -> AchievaGicFileEffects:
        parent = self._before.parent
        if parent is None:
            raise ValueError("Parent account not found")
        evidence = document.evidence
        child = next(
            (
                item
                for item in self._children
                if matches_gic_name(item[0].account.name, evidence.name)
            ),
            None,
        )
        creation = None
        if child is None:
            owners = self._before.owners
            validate_owner_shares([(owner.person_id, owner.share) for owner in owners])
            if len(owners) != len(self._before.existing_owner_person_ids):
                raise ValueError("A parent account owner does not exist")
            creation = AchievaChildCreation.from_evidence(parent, evidence)
            child = self._new_child(creation, index), index
            self._children.append(child)
        ledger, origin = child
        child_id = ledger.account.id if origin is None else None
        snapshot = replace(
            ledger.upsert_snapshot(
                evidence.statement_date,
                evidence.closing_value_cents,
                ACHIEVA_GIC_SNAPSHOT_SOURCE,
                document.source.filename,
                index,
            ),
            account_id=child_id,
            lock_date=evidence.start_date,
        )
        decisions, lock = analyse_occurrences(
            evidence.rows,
            ledger.rows.values(),
            ledger.checkpoints.values(),
            match_calendar_dates=False,
        )
        inserted = tuple(
            (decision.row.row_number, ledger.add_transaction(decision.row))
            for decision in decisions
            if not decision.duplicate
        )
        reviews = ledger.review_checkpoints(
            [
                decision.row.transaction_date
                for decision in decisions
                if decision.enters_reconciled_period
            ]
        )
        return AchievaGicFileEffects(
            document=document,
            parent_account_id=parent.id,
            child_account_id=child_id,
            child_creation_file_index=origin,
            new_child=creation,
            copied_ownership=self._before.owners if creation is not None else (),
            clears_child_rate=True,
            closing_snapshot=snapshot,
            batch_row_count=len(inserted),
            rows=decisions,
            locked_through=lock,
            new_transactions=inserted,
            checkpoint_reviews=reviews,
        )

    def _new_child(self, creation: AchievaChildCreation, index: int) -> ProposedAccountLedger:
        terms = creation.terms()
        account = replace(
            creation.parent,
            id=-index - 1,
            name=creation.name,
            account_number=terms.account_number,
            current_interest_rate=None,
            asset_kind="gic",
            parent_account_id=creation.parent.id,
            balance_includes_children=False,
            start_date=terms.start_date,
            maturity_date=None,
            maturity_value=None,
            principal=None,
            redeemable=False,
            external_provider=None,
            external_account_id=None,
        )
        # The proposed child cannot be the already selected account, so no rebuild
        # runs against it in this selection. Its rows still participate in matching.
        return ProposedAccountLedger(
            TransactionAccountSnapshot(account, (), (), None, (), (), ()), self._sources
        )
