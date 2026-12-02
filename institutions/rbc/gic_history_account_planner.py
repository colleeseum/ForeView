# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

import hashlib
import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, replace

from domain.gic_history_account_snapshot import GicHistoryAccountSnapshot
from institutions.rbc.gic_history_account_effects import GicHistoryAccountEffects
from institutions.rbc.gic_history_account_rules import (
    GicHistoryChildCreation,
    validate_gic_history_parent,
)
from institutions.rbc.gic_history_parser import ParsedRbcGicHistory
from repositories.gic_history_account_repository import GicHistoryAccountRepository


@dataclass(frozen=True, slots=True)
class GicHistoryAccountPlan:
    state_fingerprint: str
    files: tuple[GicHistoryAccountEffects, ...] = field(repr=False)


class RbcGicHistoryAccountPlanner:
    """Resolve ordered GIC history accounts without invoking the writing importer."""

    def __init__(self, repository: GicHistoryAccountRepository) -> None:
        self._repository = repository

    def plan(
        self, account_id: int, documents: Sequence[ParsedRbcGicHistory]
    ) -> GicHistoryAccountPlan:
        selection = tuple(documents)
        snapshot = self._repository.read(account_id, gic_history_file_keys(selection))
        return self.plan_snapshot(account_id, selection, snapshot)

    @staticmethod
    def plan_snapshot(
        account_id: int,
        selection: tuple[ParsedRbcGicHistory, ...],
        snapshot: GicHistoryAccountSnapshot,
    ) -> GicHistoryAccountPlan:
        keys = tuple(document.source.content_hash for document in selection)
        state = json.dumps(
            {"account_id": account_id, "snapshot": asdict(snapshot)},
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        fingerprint = hashlib.sha256(f"rbc-gic-history-accounts-v1:{state}".encode()).hexdigest()
        batches = dict(snapshot.batches)
        committed_children = dict(snapshot.children)
        first_files: dict[str, int] = {}
        creations: dict[int, GicHistoryChildCreation] = {}
        effects: list[GicHistoryAccountEffects] = []
        for index, (key, document) in enumerate(zip(keys, selection, strict=True)):
            batch = batches[key]
            if batch is not None:
                effect = GicHistoryAccountEffects(
                    document, child_account_id=batch.account_id, existing_batch=batch
                )
            elif key in first_files:
                first = first_files[key]
                effect = replace(
                    effects[first],
                    document=document,
                    new_child=None,
                    copied_ownership=(),
                    repeats_file_index=first,
                )
            else:
                first_files[key] = index
                certificate = document.evidence.certificate
                committed = committed_children.get(certificate)
                effect = RbcGicHistoryAccountPlanner._plan_new_file(
                    document,
                    snapshot,
                    committed.id if committed is not None else None,
                    creations,
                    index,
                )
                if effect.new_child is not None:
                    creations[index] = effect.new_child
            effects.append(effect)
        return GicHistoryAccountPlan(fingerprint, tuple(effects))

    @staticmethod
    def _plan_new_file(
        document: ParsedRbcGicHistory,
        snapshot: GicHistoryAccountSnapshot,
        committed_child_id: int | None,
        creations: dict[int, GicHistoryChildCreation],
        file_index: int,
    ) -> GicHistoryAccountEffects:
        selected, parent = snapshot.selected, snapshot.parent
        if selected is None:
            raise ValueError("Account not found")
        evidence = document.evidence
        validate_gic_history_parent(parent, evidence, document.source.filename)
        assert parent is not None
        child_id = selected.id if selected.linked_gic_parent_id is not None else committed_child_id
        if child_id is not None:
            return GicHistoryAccountEffects(
                document, parent_account_id=parent.id, child_account_id=child_id
            )
        for index, creation in creations.items():
            if creation.matches_certificate(evidence.certificate):
                return GicHistoryAccountEffects(
                    document, parent_account_id=parent.id, child_creation_file_index=index
                )
        if len(snapshot.existing_owner_person_ids) != len(snapshot.owners):
            raise ValueError("A parent account owner does not exist")
        return GicHistoryAccountEffects(
            document,
            parent_account_id=parent.id,
            child_creation_file_index=file_index,
            new_child=GicHistoryChildCreation.from_history(parent, evidence),
            copied_ownership=snapshot.owners,
        )


def gic_history_file_keys(
    selection: tuple[ParsedRbcGicHistory, ...],
) -> tuple[tuple[str, str], ...]:
    if not selection:
        raise ValueError("Select at least one GIC history document")
    return tuple(
        (document.source.content_hash, document.evidence.certificate) for document in selection
    )
