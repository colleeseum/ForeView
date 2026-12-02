# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

import hashlib
import json
from collections.abc import Sequence
from dataclasses import asdict, replace

from ingestion.analysis.proposed_account_ledger import ProposedAccountLedger
from ingestion.analysis.transaction_occurrences import analyse_occurrences
from institution_support.registry import institution_registry
from institutions.rbc.raw_sources import RBC_TFSA_PDF, RBC_TFSA_SNAPSHOT_SOURCE
from institutions.rbc.tfsa_evidence import ParsedRbcTfsaDocument, validate_tfsa_account
from institutions.rbc.tfsa_gic_planner import TfsaGicPlanner
from institutions.rbc.tfsa_import_effects import TfsaFileEffects, TfsaImportAnalysis
from repositories.rbc_tfsa_analysis_repository import RbcTfsaAnalysisRepository


class RbcTfsaImportAnalysis:
    """Propose cumulative effects of RBC TFSA documents for a selected account."""

    def __init__(self, repository: RbcTfsaAnalysisRepository) -> None:
        self._repository = repository

    def analyse(
        self, account_id: int, documents: Sequence[ParsedRbcTfsaDocument]
    ) -> TfsaImportAnalysis:
        selection = tuple(documents)
        if not selection:
            raise ValueError("Select at least one RBC TFSA investment document")
        keys = tuple(document.source.content_hash for document in selection)
        registry = institution_registry()
        before = self._repository.read(account_id, keys, registry)
        statement_sources = tuple(sorted(registry.statement_sources()))
        excluded = tuple(sorted(registry.balance_excluded_sources()))
        parent = before.parent
        provider = (
            registry.find(parent.account.institution)
            if parent is not None and parent.account.institution
            else None
        )
        including_sources = provider.balance_including_snapshot_sources if provider else ()
        payload = json.dumps(
            (account_id, asdict(before), statement_sources, excluded, including_sources),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        fingerprint = hashlib.sha256(f"rbc-tfsa-investment-v1:{payload}".encode()).hexdigest()
        ledger = ProposedAccountLedger(parent, statement_sources) if parent is not None else None
        including_balance = parent is not None and bool(
            set(including_sources)
            & {RBC_TFSA_SNAPSHOT_SOURCE, *(item.source_sheet for item in parent.balance_snapshots)}
        )
        after_statement_exclusions = () if including_balance else excluded
        planner = TfsaGicPlanner(before)
        batches = dict(before.batches)
        first: dict[str, int] = {}
        effects: list[TfsaFileEffects] = []
        for index, (key, document) in enumerate(zip(keys, selection, strict=True)):
            batch = batches[key]
            repeat = first.get(key)
            if batch is not None or repeat is not None:
                count = (
                    batch.row_count if batch is not None else effects[first[key]].batch_row_count
                )
                effect = TfsaFileEffects(
                    document,
                    account_id,
                    batch,
                    repeat,
                    count,
                    (),
                    None,
                    (),
                    (),
                    None,
                    None,
                    (),
                    ledger.rebuild_balances() if ledger is not None else (),
                )
            else:
                if ledger is None:
                    raise ValueError("Account not found")
                effect = _analyse_file(document, ledger, planner, index, after_statement_exclusions)
                first[key] = index
            effects.append(effect)
        return TfsaImportAnalysis(fingerprint, tuple(effects))


def _analyse_file(
    document: ParsedRbcTfsaDocument,
    ledger: ProposedAccountLedger,
    planner: TfsaGicPlanner,
    index: int,
    after_statement_exclusions: tuple[str, ...],
) -> TfsaFileEffects:
    validate_tfsa_account(ledger.account, document)
    evidence = document.evidence
    filename = document.source.filename
    decisions, lock = analyse_occurrences(
        (event.transaction for event in evidence.savings),
        ledger.rows.values(),
        ledger.checkpoints.values(),
        match_calendar_dates=False,
    )
    inserted = []
    changed = []
    for event, decision in zip(evidence.savings, decisions, strict=True):
        if decision.duplicate:
            continue
        raw = json.dumps({"source": RBC_TFSA_PDF, **event.legacy_row()}, sort_keys=True)
        row = decision.row
        inserted.append((row.row_number, ledger.add_transaction(replace(row, raw_data=raw))))
        if decision.enters_reconciled_period:
            changed.append(row.transaction_date)
    reviews = ledger.review_checkpoints(changed)
    includes_children = None
    observation = None
    if evidence.document_type == "statement":
        assert evidence.statement_end is not None and evidence.closing_value_cents is not None
        savings = evidence.savings_closing_cents
        includes_children = savings is None
        observation = ledger.upsert_snapshot(
            evidence.statement_end,
            evidence.closing_value_cents if savings is None else savings,
            RBC_TFSA_SNAPSHOT_SOURCE,
            filename,
            index,
        )
        ledger.set_balance_exclusions(() if includes_children else after_statement_exclusions)
    gics = tuple(
        planner.apply(ledger.account, gic, evidence.statement_end, filename, (index, gic_index))
        for gic_index, gic in enumerate(evidence.gics)
    )
    return TfsaFileEffects(
        document,
        ledger.account.id,
        None,
        None,
        len(inserted),
        decisions,
        lock,
        tuple(inserted),
        reviews,
        includes_children,
        observation,
        gics,
        ledger.rebuild_balances(),
    )
