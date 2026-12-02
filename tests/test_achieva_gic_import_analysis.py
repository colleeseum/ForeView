# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
from threading import Barrier

import pytest

from devtools.synthetic.synthetic_documents import create_synthetic_achieva_gic
from domain.gic_terms import GicTerms
from ingestion.parsing.import_source import ImportSource
from ingestion.pdf_document import open_pdf
from ingestion.reconciled_period_change import ReconciledPeriodChange
from institutions.achieva import AchievaImportService
from institutions.achieva.document_importers import import_achieva_gic_pdf
from institutions.achieva.gic_import_analysis import AchievaGicAnalysis
from institutions.achieva.parser import (
    AchievaGicParser,
    parse_achieva_evidence,
    parse_achieva_gic_pdf,
)
from institutions.achieva.raw_sources import ACHIEVA_GIC_SNAPSHOT_SOURCE
from repositories.account_ownership_repository import AccountOwnershipRepository
from repositories.account_repository import AccountRepository
from repositories.achieva_gic_analysis_repository import AchievaGicAnalysisRepository
from repositories.balance_snapshot_repository import BalanceSnapshotRepository
from repositories.reconciliation_checkpoint_repository import ReconciliationCheckpointRepository
from repositories.transaction_repository import TransactionRepository
from services.transactions.transaction_service import TransactionService
from tests.support import create_account, create_person, ensure_domain_schema, set_account_owners


@contextmanager
def independent_connection(database):
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        yield connection


@pytest.fixture
def achieva_model(tmp_path):
    database = tmp_path / "achieva.sqlite3"
    pdf = create_synthetic_achieva_gic(tmp_path / "history.pdf")
    document = AchievaGicParser().parse(ImportSource(pdf.name, pdf.read_bytes()))
    with independent_connection(database) as connection:
        ensure_domain_schema(connection)
        parent = create_account(
            connection, "Synthetic Achieva", "tfsa", account_number="000-123", institution="Achieva"
        )
        people = (
            create_person(connection, "Synthetic one"),
            create_person(connection, "Synthetic two"),
        )
        set_account_owners(connection, parent, [(people[0], 0.42), (people[1], 0.58)])
    return database, parent, document, people


def preview(database, account, *documents):
    return AchievaGicAnalysis(AchievaGicAnalysisRepository(database)).analyse(account, documents)


def apply(connection, account, document, **options):
    return import_achieva_gic_pdf(
        connection, account, document.source.filename, document.source.content, **options
    )


def redownload(document):
    return AchievaGicParser().parse(
        replace(document.source, content=document.source.content + b"\n")
    )


def test_ordered_new_child_and_repeat_effects_match_direct_import(achieva_model):
    database, parent, document, people = achieva_model
    renamed = replace(document, source=replace(document.source, filename="renamed.pdf"))
    fresh = redownload(document)
    with independent_connection(database) as connection:
        before = tuple(connection.iterdump())
    first, repeat, later = preview(database, parent, document, renamed, fresh).files
    assert first.parent_account_id == parent and first.child_account_id is None
    assert (
        first.child_creation_file_index
        == repeat.child_creation_file_index
        == later.child_creation_file_index
        == 0
    )
    assert first.new_child.principal_cents == 1_000_000
    assert first.new_child.start_date == "2023-08-05"
    assert [(owner.person_id, owner.share) for owner in first.copied_ownership] == [
        (people[0], 0.42),
        (people[1], 0.58),
    ]
    assert first.closing_snapshot.account_id is None
    assert first.closing_snapshot.lock_date == first.new_child.start_date
    assert first.closing_snapshot.amount_cents == 1_045_000
    assert first.batch_row_count == repeat.batch_row_count == 2
    assert first.new_transactions == ((1, 1), (2, 2))
    assert first.rows[0].row.source_balance_cents == 1_045_000
    assert "System Generated Entry" in first.rows[0].row.raw_data
    assert first.selected_balance_updates.account_id == parent
    assert first.selected_balance_updates.updates == ()
    assert repeat.repeats_file_index == 0 and repeat.closing_snapshot is None
    assert repeat.rows == () and not repeat.clears_child_rate
    assert later.new_child is None and later.copied_ownership == ()
    assert later.batch_row_count == 0 and all(row.duplicate for row in later.rows)
    assert later.closing_snapshot.replaces_file_index == 0
    with independent_connection(database) as connection:
        assert tuple(connection.iterdump()) == before
        first_result = apply(connection, parent, document)
        assert apply(connection, parent, renamed)["batch_id"] == first_result["batch_id"]
        assert apply(connection, parent, fresh)["imported"] == later.batch_row_count
        [child] = AccountRepository(connection).gic_children(parent)
        assert child.account_number == first.new_child.terms().account_number
        assert child.account_type == first.new_child.parent.account_type
        assert child.tax_treatment == first.new_child.parent.tax_treatment
        owners = AccountOwnershipRepository(connection).list_for_account(child.id)
        assert [(owner.person_id, owner.share) for owner in owners] == [
            (owner.person_id, owner.share) for owner in first.copied_ownership
        ]
        [observation] = BalanceSnapshotRepository(connection).evidence_for_account(child.id)
        assert (observation.amount_cents, observation.lock_date) == (
            later.closing_snapshot.amount_cents,
            later.closing_snapshot.lock_date,
        )
    [stored] = preview(database, 99999, renamed).files
    assert stored.child_account_id == child.id
    assert stored.existing_batch.filename == document.source.filename
    assert stored.batch_row_count == 2 and stored.selected_balance_updates is None


def test_existing_child_name_matching_and_selected_account_rebuild(achieva_model):
    database, parent, document, people = achieva_model
    with independent_connection(database) as connection:
        accounts = AccountRepository(connection)
        parent_record = accounts.get(parent)
        target = accounts.create_gic_child(
            parent_record, "TFSA gic - syn", GicTerms("target", interest_rate=0.03)
        )
        selected = accounts.create_gic_child(parent_record, "Other certificate", GicTerms("other"))
        set_account_owners(connection, target, [(people[1], 1)])
        connection.execute("DELETE FROM account_owners WHERE account_id = ?", (parent,))
        checkpoints = ReconciliationCheckpointRepository(connection)
        checkpoint = checkpoints.create(
            target,
            period_start="2026-01-01",
            reconciled_through="2026-08-05",
            closing_balance=10_000,
            net_change=0,
            transaction_count=0,
            source="manual",
        )
        snapshots = BalanceSnapshotRepository(connection)
        snapshots.add(
            target,
            document.evidence.statement_date,
            10000,
            source_sheet=ACHIEVA_GIC_SNAPSHOT_SOURCE,
            source_address=document.source.filename,
        )
        [old_snapshot] = snapshots.evidence_for_account(target)
        snapshots.add(selected, "2026-12-31", 222)
        transactions = TransactionRepository(connection)
        old = transactions.create(target, "2023-07-02", 100)
        selected_row = transactions.create(selected, "2026-01-10", 200)
    [effect] = preview(database, selected, document).files
    assert effect.parent_account_id == parent and effect.child_account_id == target
    assert effect.closing_snapshot.replaces_snapshot_id == old_snapshot.id
    assert effect.clears_child_rate and effect.new_child is None and effect.copied_ownership == ()
    assert effect.checkpoint_reviews == ((checkpoint.id, 45_000),)
    assert effect.rows[0].enters_reconciled_period
    assert effect.selected_balance_updates.account_id == selected
    assert effect.selected_balance_updates.updates == ((selected_row.id, 22_200),)
    with independent_connection(database) as connection:
        before = tuple(connection.iterdump())
        with pytest.raises(ReconciledPeriodChange):
            apply(connection, selected, document)
        assert tuple(connection.iterdump()) == before
        assert apply(connection, selected, document, allow_reconciled=True)["imported"] == 2
        TransactionService(connection).recalculate_balances(selected)
        assert AccountRepository(connection).get(target).current_interest_rate is None
        assert (
            AccountOwnershipRepository(connection).list_for_account(target)[0].person_id
            == people[1]
        )
        assert TransactionRepository(connection).get(old.id).balance_after is None
        assert TransactionRepository(connection).get(selected_row.id).balance_after == 222
        assert (
            ReconciliationCheckpointRepository(connection).get(checkpoint.id).difference_cents
            == 45_000
        )


def test_ownerless_import_and_later_failure_do_not_leave_a_child(achieva_model, monkeypatch):
    database, parent, document, people = achieva_model
    with independent_connection(database) as connection:
        connection.execute("DELETE FROM account_owners WHERE account_id = ?", (parent,))
    with independent_connection(database) as connection:
        before = tuple(connection.iterdump())
        with pytest.raises(ValueError, match="At least one account owner"):
            preview(database, parent, document)
        with pytest.raises(ValueError, match="At least one account owner"):
            apply(connection, parent, document)
        assert tuple(connection.iterdump()) == before
        set_account_owners(connection, parent, [(people[0], 1)])

    def fail_snapshot(*args, **kwargs):
        raise RuntimeError("synthetic snapshot failure")

    with independent_connection(database) as connection:
        before = tuple(connection.iterdump())
        monkeypatch.setattr(BalanceSnapshotRepository, "add", fail_snapshot)
        with pytest.raises(RuntimeError, match="synthetic snapshot failure"):
            apply(connection, parent, document)
        assert tuple(connection.iterdump()) == before
    with pytest.raises(ValueError, match="Parent account not found"):
        preview(database, 99999, document)
    with pytest.raises(ValueError, match="Select at least one"):
        preview(database, parent)


def test_exact_printed_money_survives_persistence(achieva_model, monkeypatch):
    database, parent, document, _ = achieva_model
    page = """Transactions
24 Month TFSA GIC-SYN
$90,071,992,547,409.93
Sat, Aug 05, 2023
System Generated Entry Tax Sheltered TFSA Transfer Credit
$90,071,992,547,409.93 $90,071,992,547,409.93
"""
    document = replace(document, evidence=parse_achieva_evidence((page,), document.source.filename))
    precise = 9_007_199_254_740_993
    [effect] = preview(database, parent, document).files
    assert effect.new_child.principal_cents == precise
    assert effect.closing_snapshot.amount_cents == precise
    monkeypatch.setattr(
        "institutions.achieva.import_service.parse_achieva_evidence",
        lambda pages, filename: document.evidence,
    )
    with independent_connection(database) as connection:
        writer = AchievaImportService(connection)
        writer.import_gic(parent, document.source.filename, document.source.content)
        assert connection.execute(
            "SELECT amount_cents, balance_after_cents FROM transactions"
        ).fetchone() == (precise, precise)
        [gic] = AccountRepository(connection).gic_children_snapshot(parent)
        assert gic.principal_cents == precise
        [snapshot] = BalanceSnapshotRepository(connection).evidence_for_account(gic.account.id)
        assert snapshot.amount_cents == precise


def test_fingerprint_does_not_mix_concurrent_owner_updates(achieva_model, monkeypatch):
    database, parent, document, people = achieva_model
    with independent_connection(database) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
    initial = preview(database, parent, document)
    original = AccountRepository.gic_children

    def read_children_then_write(repository, account_id):
        children = original(repository, account_id)
        with independent_connection(database) as connection:
            set_account_owners(connection, parent, [(people[1], 1)])
        return children

    with monkeypatch.context() as patch:
        patch.setattr(AccountRepository, "gic_children", read_children_then_write)
        assert preview(database, parent, document) == initial
    changed = preview(database, parent, document)
    assert changed.state_fingerprint != initial.state_fingerprint
    assert [owner.person_id for owner in changed.files[0].copied_ownership] == [people[1]]


@pytest.mark.parametrize("same_file", (True, False))
def test_concurrent_imports_cannot_create_duplicate_children(achieva_model, same_file, monkeypatch):
    database, parent, document, _ = achieva_model
    barrier = Barrier(2)
    files = (document, document if same_file else redownload(document))

    def parse(pages, filename):
        barrier.wait(timeout=10)
        return parse_achieva_evidence(pages, filename)

    monkeypatch.setattr("institutions.achieva.import_service.parse_achieva_evidence", parse)

    def import_one(parsed):
        with independent_connection(database) as connection:
            writer = AchievaImportService(connection)
            return writer.import_gic(parent, parsed.source.filename, parsed.source.content)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(import_one, files))
    assert sorted(result["imported"] for result in results) == [0, 2]
    assert len({result["batch_id"] for result in results}) == (1 if same_file else 2)
    with independent_connection(database) as connection:
        assert len(AccountRepository(connection).gic_children(parent)) == 1


def test_selected_destination_uses_printed_balances_as_anchors(achieva_model):
    database, parent, document, _ = achieva_model
    with independent_connection(database) as connection:
        accounts = AccountRepository(connection)
        child = accounts.create_gic_child(
            accounts.get(parent), document.evidence.name, GicTerms("existing")
        )
        old = TransactionRepository(connection).create(child, "2023-07-02", 100)
    [effect] = preview(database, child, document).files
    assert effect.child_account_id == child
    assert effect.selected_balance_updates.updates == ((old.id, 0),)
    with independent_connection(database) as connection:
        apply(connection, child, document)
        assert TransactionService(connection).recalculate_balances(child) == 1
        assert TransactionRepository(connection).get(old.id).balance_after == 0


@pytest.mark.parametrize("custom_parser", (False, True))
def test_exported_service_accepts_legacy_parser_and_pdf_opener(achieva_model, custom_parser):
    database, parent, document, _ = achieva_model
    opened = []

    def opener(stream):
        opened.append(stream.getvalue())
        return open_pdf(stream)

    def parse(pages, filename):
        assert filename == document.source.filename
        parsed = parse_achieva_gic_pdf(pages, filename)
        for row in parsed["rows"]:
            row["custom_evidence"] = "synthetic"
        return parsed

    with independent_connection(database) as connection:
        writer = AchievaImportService(
            connection,
            parser=parse if custom_parser else parse_achieva_gic_pdf,
            pdf_opener=opener,
        )
        result = writer.import_gic(parent, document.source.filename, document.source.content)
        assert result["imported"] == 2
        assert opened == [document.source.content]
        raw_rows = [
            json.loads(row[0])
            for row in connection.execute(
                "SELECT raw_data FROM raw_transactions ORDER BY row_number"
            )
        ]
        assert raw_rows[0]["amount"] == 450
        assert raw_rows[0]["balance"] == 10450
        assert raw_rows[0].get("custom_evidence") == ("synthetic" if custom_parser else None)
