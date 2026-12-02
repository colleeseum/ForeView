# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass

from domain.account import Account
from domain.rbc_tfsa_analysis_snapshot import RbcTfsaAnalysisSnapshot
from ingestion.analysis.statement_snapshot_effect import StatementSnapshotEffect
from institutions.rbc.raw_sources import RBC_TFSA_SNAPSHOT_SOURCE
from institutions.rbc.tfsa_evidence import RbcTfsaGicEvidence
from institutions.rbc.tfsa_import_effects import TfsaGicEffect, TfsaRecordReference


@dataclass(frozen=True, slots=True)
class _GicIdentity:
    name: str | None
    principal_cents: int | None
    start_date: str | None

    def matches(self, gic: RbcTfsaGicEvidence) -> bool:
        return self.name == gic.name or (
            self.principal_cents == gic.principal_cents and self.start_date == gic.start_date
        )


@dataclass(frozen=True, slots=True)
class _LinkedAccount:
    identity: _GicIdentity
    number: str | None


@dataclass(frozen=True, slots=True)
class _LegacyDeposit:
    identity: _GicIdentity
    maturity_date: str
    renewal_rule: str

    def matches(self, gic: RbcTfsaGicEvidence) -> bool:
        return self.identity.name == gic.name or (
            self.identity.principal_cents == gic.principal_cents
            and self.identity.start_date == gic.start_date
            and self.maturity_date == gic.maturity_date
        )


class TfsaGicPlanner:
    """Request-local shadows of the two records updated by a TFSA GIC import."""

    def __init__(self, snapshot: RbcTfsaAnalysisSnapshot) -> None:
        self._owners = snapshot.owners
        self._owner_person_ids = snapshot.owner_person_ids
        self._children = {
            TfsaRecordReference(stored_id=item.account.id): _LinkedAccount(
                _GicIdentity(item.account.name, item.principal_cents, item.account.start_date),
                item.account.account_number,
            )
            for item in snapshot.children
        }
        self._deposits = {
            TfsaRecordReference(stored_id=item.id): _LegacyDeposit(
                _GicIdentity(item.name, item.principal_cents, item.start_date),
                item.maturity_date,
                item.renewal_rule,
            )
            for item in snapshot.deposits
        }
        self._stored_snapshots = {
            (TfsaRecordReference(stored_id=child_id), observation.key): observation.id
            for child_id, observations in snapshot.child_balances
            for observation in observations
        }
        self._proposed_snapshots: dict[tuple[TfsaRecordReference, tuple[str, str, str]], int] = {}

    def apply(
        self,
        parent: Account,
        gic: RbcTfsaGicEvidence,
        statement_end: str | None,
        filename: str,
        position: tuple[int, int],
    ) -> TfsaGicEffect:
        existing_child = self._find_child(gic)
        new_record = TfsaRecordReference(created_at_position=position)
        child = existing_child if existing_child is not None else new_record
        if existing_child is None and len(self._owners) != len(self._owner_person_ids):
            raise ValueError("A parent account owner does not exist")
        child_name = self._children[child].identity.name if existing_child is not None else gic.name
        child_number = gic.account_number(parent.id)
        self._children[child] = _LinkedAccount(
            _GicIdentity(child_name, gic.principal_cents, gic.start_date), child_number
        )
        deposit = next(
            (ref for ref, item in self._deposits.items() if item.matches(gic)), new_record
        )
        existing_deposit = self._deposits.get(deposit)
        deposit_name = existing_deposit.identity.name if existing_deposit is not None else gic.name
        assert deposit_name is not None
        renewal_rule = (
            existing_deposit.renewal_rule if existing_deposit is not None else "cash_at_maturity"
        )
        self._deposits[deposit] = _LegacyDeposit(
            _GicIdentity(deposit_name, gic.principal_cents, gic.start_date),
            gic.maturity_date,
            renewal_rule,
        )
        return TfsaGicEffect(
            child,
            child_name,
            child_number,
            parent.account_type,
            parent.institution,
            parent.tax_treatment,
            self._owners if existing_child is None else (),
            deposit,
            deposit_name,
            renewal_rule,
            gic,
            self._snapshot(child, gic, statement_end or gic.maturity_date, filename, position[0]),
        )

    def _find_child(self, gic: RbcTfsaGicEvidence) -> TfsaRecordReference | None:
        # The writer prefers a certificate in the stored account number,
        # then matches by name or by principal and start date, in ID order.
        fallback = None
        for ref, child in self._children.items():
            if child.number is not None and gic.certificate in child.number:
                return ref
            if fallback is None and child.identity.matches(gic):
                fallback = ref
        return fallback

    def _snapshot(
        self,
        child: TfsaRecordReference,
        gic: RbcTfsaGicEvidence,
        day: str,
        filename: str,
        file_index: int,
    ) -> StatementSnapshotEffect | None:
        if gic.value_at_statement_cents is None:
            return None
        key = child, (day, RBC_TFSA_SNAPSHOT_SOURCE, filename)
        preceding = self._proposed_snapshots.get(key)
        self._proposed_snapshots[key] = file_index
        return StatementSnapshotEffect(
            child.stored_id,
            day,
            gic.value_at_statement_cents,
            RBC_TFSA_SNAPSHOT_SOURCE,
            filename,
            replaces_snapshot_id=self._stored_snapshots.get(key) if preceding is None else None,
            replaces_file_index=preceding,
            interest_rate=gic.interest_rate,
            lock_date=gic.start_date,
            maturity_date=gic.maturity_date,
        )
