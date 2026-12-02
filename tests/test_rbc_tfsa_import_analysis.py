# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
from threading import Barrier

import pytest

from devtools.synthetic.synthetic_documents import (
    create_synthetic_rbc_maturity_notice,
    create_synthetic_rbc_tfsa_statement,
)
from ingestion.parsing.import_source import ImportSource
from ingestion.reconciled_period_change import ReconciledPeriodChange
from institutions.rbc.document_importers import import_rbc_tfsa_pdf
from institutions.rbc.raw_sources import RBC_TFSA_PDF, RBC_TFSA_SNAPSHOT_SOURCE
from institutions.rbc.tfsa_import_analysis import RbcTfsaImportAnalysis
from institutions.rbc.tfsa_import_service import RbcTfsaImportService
from institutions.rbc.tfsa_parser import RbcTfsaParser, parse_tfsa_evidence
from repositories.account_ownership_repository import AccountOwnershipRepository
from repositories.account_repository import AccountRepository
from repositories.balance_snapshot_repository import BalanceSnapshotRepository
from repositories.fixed_term_deposit_repository import FixedTermDepositRepository
from repositories.import_batch_repository import ImportBatchRepository
from repositories.raw_transaction_repository import RawTransactionRepository
from repositories.rbc_tfsa_analysis_repository import RbcTfsaAnalysisRepository
from repositories.reconciliation_checkpoint_repository import ReconciliationCheckpointRepository
from repositories.transaction_repository import TransactionRepository
from tests.support import create_account, create_person, ensure_domain_schema, set_account_owners


@contextmanager
def independent_connection(database):
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        yield connection


@pytest.fixture
def tfsa_model(tmp_path):
    database = tmp_path / "tfsa.sqlite3"
    paths = (
        create_synthetic_rbc_tfsa_statement(tmp_path / "statement.pdf"),
        create_synthetic_rbc_maturity_notice(tmp_path / "notice.pdf"),
    )
    statement, notice = (
        RbcTfsaParser().parse(ImportSource(path.name, path.read_bytes())) for path in paths
    )
    with independent_connection(database) as connection:
        ensure_domain_schema(connection)
        parent = create_account(
            connection, "Synthetic TFSA", "tfsa", account_number="999-888-777", institution="RBC"
        )
        people = (
            create_person(connection, "Synthetic one"),
            create_person(connection, "Synthetic two"),
        )
        set_account_owners(connection, parent, [(people[0], 0.333), (people[1], 0.667)])
    return database, parent, statement, notice, people


def preview(database, account, *documents):
    return RbcTfsaImportAnalysis(RbcTfsaAnalysisRepository(database)).analyse(account, documents)


def apply(connection, account, document, **options):
    return import_rbc_tfsa_pdf(
        connection, account, document.source.filename, document.source.content, **options
    )


def alternate(document, *, suffix=b"\n", **evidence):
    return replace(
        document,
        source=replace(document.source, content=document.source.content + suffix),
        evidence=replace(document.evidence, **evidence),
    )


def test_ordered_investment_preview_matches_direct_import(tfsa_model):
    database, parent, statement, notice, people = tfsa_model
    repeated = replace(statement, source=replace(statement.source, filename="different-name.pdf"))
    replacement = alternate(statement)
    with independent_connection(database) as connection:
        batches = ImportBatchRepository(connection)
        batch_id = batches.create(parent, "earlier.pdf", "older-synthetic-statement").id
        raw = RawTransactionRepository(connection).add_if_new(
            batch_id, 1, "older-row", json.dumps({"source": RBC_TFSA_PDF, "balance": 102.5})
        )
        prior = TransactionRepository(connection).create(
            parent, "2025-03-01", 2.5, raw_transaction_id=raw.id
        )
        checkpoint = ReconciliationCheckpointRepository(connection).create(
            parent,
            period_start="2025-12-01",
            reconciled_through="2025-12-31",
            closing_balance=100,
            net_change=0,
            transaction_count=0,
            source="manual",
        )
    with independent_connection(database) as connection:
        before = tuple(connection.iterdump())

    analysed = preview(database, parent, statement, repeated, replacement, notice)
    first, repeat, refreshed, maturity = analysed.files
    assert first.parent_balance_includes_children is False
    assert first.parent_snapshot.amount_cents == 10_750
    assert first.batch_row_count == repeat.batch_row_count == 2
    assert not any(row.duplicate for row in first.rows)
    assert first.checkpoint_reviews == ((checkpoint.id, 250),)
    assert first.balance_updates == (
        (prior.id + 2, 10_750),
        (prior.id + 1, 10_500),
        (prior.id, 10_250),
    )
    assert first.document.evidence.savings[0].printed_balance_cents == 10_500
    assert first.rows[0].row.source_balance_cents is None
    [gic] = first.gics
    assert gic.child.created_at_position == gic.deposit.created_at_position == (0, 0)
    assert [(owner.person_id, owner.share) for owner in gic.copied_ownership] == [
        (people[0], 0.333),
        (people[1], 0.667),
    ]
    assert (gic.snapshot.amount_cents, gic.snapshot.lock_date, gic.snapshot.maturity_date) == (
        1_045_000,
        "2025-09-26",
        "2026-09-26",
    )
    assert repeat.repeats_file_index == 0 and repeat.gics == () and repeat.parent_snapshot is None
    assert all(row.duplicate for row in refreshed.rows)
    [refresh_gic] = refreshed.gics
    assert refresh_gic.child == gic.child and refresh_gic.deposit == gic.deposit
    assert refresh_gic.copied_ownership == ()
    assert (
        refreshed.parent_snapshot.replaces_file_index
        == refresh_gic.snapshot.replaces_file_index
        == 0
    )
    assert maturity.parent_snapshot is None and maturity.parent_balance_includes_children is None
    assert maturity.gics[0].snapshot is None

    with independent_connection(database) as connection:
        assert tuple(connection.iterdump()) == before
        with pytest.raises(ReconciledPeriodChange):
            apply(connection, parent, statement)
        assert tuple(connection.iterdump()) == before
        for document, effect in zip(
            (statement, repeated, replacement, notice), analysed.files, strict=True
        ):
            result = apply(connection, parent, document, allow_reconciled=True)
            count = (
                result["duplicates"]
                if effect.repeats_file_index is not None
                else result["imported"]
            )
            assert count == effect.batch_row_count
        [child, second_child] = AccountRepository(connection).gic_children(parent)
        assert child.account_number == gic.child_account_number
        assert second_child.account_number == maturity.gics[0].child_account_number
        owners = AccountOwnershipRepository(connection).list_for_account(child.id)
        assert [(owner.person_id, owner.share) for owner in owners] == [
            (owner.person_id, owner.share) for owner in gic.copied_ownership
        ]
        [observation] = BalanceSnapshotRepository(connection).evidence_for_account(child.id)
        assert observation.amount_cents == gic.snapshot.amount_cents
        assert observation.interest_rate == gic.snapshot.interest_rate
        assert observation.lock_date == gic.snapshot.lock_date
        assert not BalanceSnapshotRepository(connection).evidence_for_account(second_child.id)
        assert TransactionRepository(connection).get(prior.id).balance_after == 102.5
        assert (
            ReconciliationCheckpointRepository(connection).get(checkpoint.id).difference_cents
            == 250
        )
    [stored] = preview(database, parent, repeated).files
    assert stored.existing_batch.filename == statement.source.filename
    assert stored.batch_row_count == 2 and stored.gics == () and stored.balance_updates == ()


def test_child_certificate_priority_and_legacy_deposit_matching(tfsa_model):
    database, parent, statement, _, people = tfsa_model
    [terms] = statement.evidence.gics
    with independent_connection(database) as connection:
        accounts = AccountRepository(connection)
        selected = accounts.get(parent)
        fallback = accounts.create_gic_child(selected, terms.name, terms.terms(parent))
        accounts.update_gic_child(
            fallback, selected, replace(terms.terms(parent), account_number="fallback")
        )
        child = accounts.create_gic_child(selected, "Original child name", terms.terms(parent))
        set_account_owners(connection, child, [(people[0], 1)])
        deposit = FixedTermDepositRepository(connection).create(
            parent,
            "Original legacy name",
            10000,
            0.04,
            terms.start_date,
            terms.maturity_date,
            renewal_rule="reinvest",
        )
        snapshots = BalanceSnapshotRepository(connection)
        snapshots.add(
            child,
            statement.evidence.statement_end,
            5000,
            source_sheet=RBC_TFSA_SNAPSHOT_SOURCE,
            source_address=statement.source.filename,
        )
        [old_observation] = snapshots.evidence_for_account(child)
    [file] = preview(database, parent, statement).files
    [proposed] = file.gics
    assert proposed.child.stored_id == child and proposed.child_name == "Original child name"
    assert proposed.copied_ownership == () and proposed.deposit.stored_id == deposit.id
    assert (
        proposed.deposit_name == "Original legacy name"
        and proposed.deposit_renewal_rule == "reinvest"
    )
    assert proposed.snapshot.replaces_snapshot_id == old_observation.id
    with independent_connection(database) as connection:
        apply(connection, parent, statement)
        assert AccountRepository(connection).get(fallback).account_number == "fallback"
        assert AccountRepository(connection).get(child).name == proposed.child_name
        assert AccountOwnershipRepository(connection).list_for_account(child)[0].share == 1
        legacy = FixedTermDepositRepository(connection).get(deposit.id)
        assert legacy.name == proposed.deposit_name and legacy.renewal_rule == "reinvest"
        assert legacy.interest_rate == proposed.terms.interest_rate


@pytest.mark.parametrize("savings", [None, 0])
def test_exact_cents_with_missing_or_zero_savings(tfsa_model, savings):
    database, parent, template, _, _ = tfsa_model
    page = f"""1 janvier 2025 au 31 décembre 2025
Votre n° de compte Votre succursale
999888777 000RUEEXEMPLE
Compte d'épargne libre d'impôt
Total $1.00 $90,071,992,547,409.93 $3.00
Activité de vos dépôts d'épargne
30jun2025 Intérêtsréinvesti 90,071,992,547,409.93 1.00
{"31déc2025 Soldedeclôture 0.00" if savings is not None else ""}
Activité de vos CPG
BanqueRoyaleCPG
900000001 26sep2025 90,071,992,547,409.93 4.500 90,071,992,547,409.93 26sep2026 90,071,992,547,409.93
"""
    document = replace(template, evidence=parse_tfsa_evidence((page,), template.source.filename))
    precise = 9_007_199_254_740_993
    [effect] = preview(database, parent, document).files
    assert effect.parent_balance_includes_children is (savings is None)
    assert effect.parent_snapshot.amount_cents == (precise if savings is None else 0)
    assert effect.rows[0].row.amount_cents == precise
    assert effect.gics[0].terms.principal_cents == precise
    with independent_connection(database) as connection:
        writer = RbcTfsaImportService(connection, parser=lambda source: document)
        assert (
            writer.import_document(parent, template.source.filename, template.source.content)[
                "imported"
            ]
            == 1
        )
        assert connection.execute("SELECT amount_cents FROM transactions").fetchone() == (precise,)
        [actual_gic] = AccountRepository(connection).gic_children_snapshot(parent)
        assert (actual_gic.principal_cents, actual_gic.maturity_value_cents) == (precise, precise)
        [actual_deposit] = FixedTermDepositRepository(connection).evidence_for_account(parent)
        assert actual_deposit.principal_cents == precise
        [actual_parent] = BalanceSnapshotRepository(connection).evidence_for_account(parent)
        assert actual_parent.amount_cents == effect.parent_snapshot.amount_cents


def test_preview_fingerprints_owner_changes_in_one_committed_snapshot(tfsa_model, monkeypatch):
    database, parent, statement, _, people = tfsa_model
    with independent_connection(database) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
    initial = preview(database, parent, statement)
    original = AccountRepository.gic_children_snapshot

    def read_children_and_change_owner(repository, account_id):
        result = original(repository, account_id)
        with independent_connection(database) as connection:
            set_account_owners(connection, parent, [(people[1], 1)])
        return result

    with monkeypatch.context() as patch:
        patch.setattr(AccountRepository, "gic_children_snapshot", read_children_and_change_owner)
        assert preview(database, parent, statement) == initial
    after = preview(database, parent, statement)
    assert after.state_fingerprint != initial.state_fingerprint
    assert [owner.person_id for owner in after.files[0].gics[0].copied_ownership] == [people[1]]


def test_rejects_wrong_account_without_writing_or_importing_any_file(tfsa_model):
    database, parent, statement, notice, _ = tfsa_model
    wrong = alternate(notice, account_number="10000")
    with independent_connection(database) as connection:
        before = tuple(connection.iterdump())
        with pytest.raises(ValueError, match="belongs to a different account"):
            preview(database, parent, statement, wrong)
        assert tuple(connection.iterdump()) == before
    with pytest.raises(ValueError, match="Account not found"):
        preview(database, 99999, statement)
    with pytest.raises(ValueError, match="Select at least one"):
        preview(database, parent)


def test_concurrent_exact_imports_share_the_same_receipt(tfsa_model):
    database, parent, statement, _, _ = tfsa_model
    barrier = Barrier(2)

    def parser(source):
        barrier.wait(timeout=10)
        return statement

    def import_statement():
        with independent_connection(database) as connection:
            writer = RbcTfsaImportService(connection, parser=parser)
            return writer.import_document(
                parent, statement.source.filename, statement.source.content
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(import_statement) for _ in range(2)]
        results = [job.result() for job in jobs]
    assert sorted(result["status"] for result in results) == ["already_imported", "imported"]
    assert len({result["batch_id"] for result in results}) == 1
    with independent_connection(database) as connection:
        assert len(AccountRepository(connection).gic_children(parent)) == 1
        assert len(FixedTermDepositRepository(connection).evidence_for_account(parent)) == 1
