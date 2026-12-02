# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

import hashlib
import json
from collections.abc import Sequence
from dataclasses import asdict, replace

from domain.investment_holding_evidence import InvestmentHoldingEvidence
from domain.manulife_analysis_snapshot import ManulifeFileRead
from ingestion.analysis.account_balance_effects import AccountBalanceEffects
from ingestion.analysis.proposed_account_ledger import ProposedAccountLedger
from ingestion.analysis.transaction_occurrences import analyse_occurrences
from institution_support.registry import institution_registry
from institutions.manulife.raw_sources import MANULIFE_RRSP_SNAPSHOT_SOURCE
from institutions.manulife.rrsp_evidence import ParsedManulifeRrsp, validate_manulife_account
from institutions.manulife.rrsp_import_effects import (
    ManulifeFileEffects,
    ManulifeHoldingEffect,
    ManulifeRrspImportAnalysis,
)
from repositories.manulife_analysis_repository import ManulifeAnalysisRepository


class ManulifeRrspAnalysis:
    """Propose new statements and duplicate-file holding refreshes in file order."""

    def __init__(self, repository: ManulifeAnalysisRepository) -> None:
        self._repository = repository

    def analyse(
        self, account_id: int, documents: Sequence[ParsedManulifeRrsp]
    ) -> ManulifeRrspImportAnalysis:
        selection = tuple(documents)
        if not selection:
            raise ValueError("Select at least one Manulife RRSP document")
        files = tuple(
            ManulifeFileRead(
                document.source.content_hash,
                document.source.filename,
                tuple(
                    (holding.valuation_date, holding.fund_code)
                    for holding in document.evidence.holdings
                ),
            )
            for document in selection
        )
        registry = institution_registry()
        before = self._repository.read(account_id, files, registry)
        sources = tuple(sorted(registry.statement_sources()))
        payload = json.dumps(
            (account_id, asdict(before), sources),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        fingerprint = hashlib.sha256(f"manulife-rrsp-selection-v1:{payload}".encode()).hexdigest()
        ledger = (
            ProposedAccountLedger(before.selected, sources) if before.selected is not None else None
        )
        batches = dict(before.batches)
        holdings = _HoldingRefresh(before.holdings, frozenset(before.existing_holding_account_ids))
        first_files: dict[str, int] = {}
        effects: list[ManulifeFileEffects] = []
        for index, (file, document) in enumerate(zip(files, selection, strict=True)):
            batch = batches[file.file_hash]
            repeat = first_files.get(file.file_hash)
            if batch is not None:
                effect = ManulifeFileEffects(
                    document,
                    batch.account_id,
                    existing_batch=batch,
                    batch_row_count=batch.row_count,
                )
            elif repeat is not None:
                effect = ManulifeFileEffects(
                    document,
                    account_id,
                    repeats_file_index=repeat,
                    batch_row_count=effects[repeat].batch_row_count,
                )
            else:
                if ledger is None:
                    raise ValueError("Account not found")
                effect = _analyse_new_file(document, ledger, index)
                first_files[file.file_hash] = index
            holding_account = effect.account_id if batch is None else batch.account_id or None
            changes = holdings.apply(document, holding_account, index)
            # The route also rebuilds the selected account after a stored-file refresh.
            balances = (
                AccountBalanceEffects(account_id, ledger.rebuild_balances())
                if ledger is not None
                else None
            )
            effects.append(replace(effect, holdings=changes, selected_balance_updates=balances))
        return ManulifeRrspImportAnalysis(fingerprint, tuple(effects))


class _HoldingRefresh:
    def __init__(
        self, holdings: tuple[InvestmentHoldingEvidence, ...], accounts: frozenset[int]
    ) -> None:
        self._stored = {holding.key: holding.id for holding in holdings}
        self._accounts = accounts
        self._earlier: dict[tuple[int, str, str, str], tuple[int, int]] = {}

    def apply(
        self, document: ParsedManulifeRrsp, account_id: int | None, index: int
    ) -> tuple[ManulifeHoldingEffect, ...]:
        if account_id is None or not document.evidence.holdings:
            return ()
        if account_id not in self._accounts:
            raise ValueError("Account not found for Manulife holding refresh")
        filename = document.source.filename
        effects = []
        for row_index, holding in enumerate(document.evidence.holdings):
            key = account_id, holding.valuation_date, holding.fund_code, filename
            prior = self._earlier.get(key)
            effects.append(
                ManulifeHoldingEffect(
                    account_id,
                    filename,
                    holding,
                    self._stored.get(key) if prior is None else None,
                    prior,
                )
            )
            self._earlier[key] = index, row_index
        return tuple(effects)


def _analyse_new_file(
    document: ParsedManulifeRrsp, ledger: ProposedAccountLedger, index: int
) -> ManulifeFileEffects:
    evidence = document.evidence
    validate_manulife_account(ledger.account, evidence, document.source.filename)
    decisions, lock = analyse_occurrences(
        evidence.rows,
        ledger.rows.values(),
        ledger.checkpoints.values(),
        match_calendar_dates=False,
        match_transaction_type=True,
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
    snapshots = tuple(
        ledger.upsert_snapshot(
            day, cents, MANULIFE_RRSP_SNAPSHOT_SOURCE, document.source.filename, index
        )
        for day, cents in (
            (evidence.statement_start, evidence.opening_value_cents),
            (evidence.statement_end, evidence.closing_value_cents),
        )
    )
    return ManulifeFileEffects(
        document,
        ledger.account.id,
        batch_row_count=len(inserted),
        rows=decisions,
        locked_through=lock,
        new_transactions=inserted,
        checkpoint_reviews=reviews,
        balance_snapshots=snapshots,
    )
