# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
from threading import Barrier

import pytest

from devtools.synthetic.synthetic_documents import create_synthetic_rbc_gic_history
from domain.gic_terms import GicTerms
from ingestion.parsing.import_source import ImportSource
from ingestion.reconciled_period_change import ReconciledPeriodChange
from institutions.rbc.document_importers import import_rbc_gic_transaction_history_pdf
from institutions.rbc.gic_history_account_planner import RbcGicHistoryAccountPlanner
from institutions.rbc.gic_history_import_service import RbcGicHistoryImportService
from institutions.rbc.gic_history_ledger_analysis import RbcGicHistoryLedgerAnalysis
from institutions.rbc.gic_history_parser import RbcGicHistoryParser
from repositories.account_ownership_repository import AccountOwnershipRepository
from repositories.account_repository import AccountRepository
from repositories.balance_snapshot_repository import BalanceSnapshotRepository
from repositories.gic_history_account_repository import GicHistoryAccountRepository
from repositories.reconciliation_checkpoint_repository import ReconciliationCheckpointRepository
from repositories.transaction_repository import TransactionRepository
from services.transactions.transaction_service import TransactionService
from tests.support import create_account, create_person, ensure_domain_schema, set_account_owners


@contextmanager
def database_connection(database):
    with closing(sqlite3.connect(database)) as connection, connection:
        yield connection


@pytest.fixture
def history_model(tmp_path):
    database = tmp_path / "history.sqlite3"
    pdf = create_synthetic_rbc_gic_history(tmp_path / "history.pdf")
    document = RbcGicHistoryParser().parse(ImportSource(pdf.name, pdf.read_bytes()))
    with database_connection(database) as connection:
        ensure_domain_schema(connection)
        parent = create_account(
            connection, "Synthetic RBC", "tfsa", account_number="999-888-777", institution="RBC"
        )
        people = (
            create_person(connection, "Synthetic one"),
            create_person(connection, "Synthetic two"),
        )
        set_account_owners(
            connection, parent, list(zip(people, (0.333333333333, 0.666666666667), strict=True))
        )
    return database, parent, document, people


def plan(database, account, *documents):
    uri = database.as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as reader:
        before = tuple(reader.iterdump())
        try:
            return RbcGicHistoryAccountPlanner(GicHistoryAccountRepository(database)).plan(
                account, documents
            )
        finally:
            assert tuple(reader.iterdump()) == before


def redownload(document):
    return RbcGicHistoryParser().parse(
        replace(document.source, filename="another.pdf", content=document.source.content + b"\n")
    )


def apply_history(connection, account, document, **options):
    return import_rbc_gic_transaction_history_pdf(
        connection, account, document.source.filename, document.source.content, **options
    )


def test_ordered_creation_and_owner_copy_match_direct_import(history_model):
    database, parent, document, people = history_model
    renamed = replace(document, source=replace(document.source, filename="renamed.pdf"))
    fresh_batch = redownload(document)
    proposal = plan(database, parent, document, renamed, fresh_batch)
    first, repeat, later = proposal.files
    assert first.parent_account_id == parent
    assert first.child_account_id is None and first.child_creation_file_index == 0
    assert first.new_child.principal_cents == 1_045_000
    assert first.new_child.parent.account_type == "tfsa"
    assert first.new_child.parent.institution == "RBC"
    assert first.new_child.parent.tax_treatment == "tax_free"
    expected_owners = list(zip(people, (0.333333333333, 0.666666666667), strict=True))
    assert [(owner.person_id, owner.share) for owner in first.copied_ownership] == expected_owners
    assert repeat.repeats_file_index == 0 and repeat.child_creation_file_index == 0
    assert later.child_creation_file_index == 0 and later.repeats_file_index is None
    assert repeat.new_child is later.new_child is None
    assert repeat.copied_ownership == later.copied_ownership == ()

    with database_connection(database) as connection:
        first_result = apply_history(connection, parent, document)
        repeated_result = apply_history(connection, parent, renamed)
        later_result = apply_history(connection, parent, fresh_batch)
        assert repeated_result["batch_id"] == first_result["batch_id"]
        assert repeated_result["status"] == "already_imported"
        assert later_result["batch_id"] != first_result["batch_id"]
        assert later_result["duplicates"] == 3
        [child] = AccountRepository(connection).gic_children(parent)
        assert (child.name, child.account_number, child.redeemable) == (
            first.new_child.name,
            first.new_child.account_number,
            first.new_child.redeemable,
        )
        assert child.account_type == first.new_child.parent.account_type
        assert child.institution == first.new_child.parent.institution
        assert child.tax_treatment == first.new_child.parent.tax_treatment
        owners = AccountOwnershipRepository(connection).list_for_account(child.id)
        assert [(owner.person_id, owner.share) for owner in owners] == expected_owners
    [stored] = plan(database, 9999, renamed).files
    assert stored.existing_batch.id == first_result["batch_id"]
    assert stored.child_account_id == child.id and stored.new_child is None


def test_existing_and_explicit_children_keep_their_owners(history_model):
    database, parent, document, people = history_model
    with database_connection(database) as connection:
        repo = AccountRepository(connection)
        parent_account = repo.get(parent)
        older = repo.create_gic_child(
            parent_account, "Legacy certificate 900000001", GicTerms("old-child")
        )
        repo.create_gic_child(parent_account, "Later match", GicTerms("new-900000001"))
        selected = repo.create_gic_child(
            parent_account, "Explicit child", GicTerms("another-certificate")
        )
        set_account_owners(connection, selected, [(people[1], 1.0)])
    [matched] = plan(database, parent, document).files
    assert matched.child_account_id == older
    [explicit] = plan(database, selected, document).files
    assert explicit.parent_account_id == parent and explicit.child_account_id == selected
    assert explicit.new_child is None and explicit.copied_ownership == ()
    with database_connection(database) as connection:
        apply_history(connection, selected, document)
        [owner] = AccountOwnershipRepository(connection).list_for_account(selected)
        assert (owner.person_id, owner.share) == (people[1], 1.0)


def test_plan_fingerprint_tracks_committed_ownership_and_child_matches(history_model):
    database, parent, document, people = history_model
    initial = plan(database, parent, document)
    with database_connection(database) as connection:
        set_account_owners(connection, parent, [(people[0], 1.0)])
    updated = plan(database, parent, document)
    assert updated.state_fingerprint != initial.state_fingerprint
    with database_connection(database) as connection:
        accounts = AccountRepository(connection)
        child_id = accounts.create_gic_child(
            accounts.get(parent), "Stored GIC", GicTerms("existing-900000001")
        )
    current = plan(database, parent, document)
    assert current.state_fingerprint != updated.state_fingerprint
    assert current.files[0].child_account_id == child_id
    assert current.files[0].copied_ownership == ()


def test_ownerless_creation_and_dangling_owner_validation(history_model):
    database, parent, document, people = history_model
    with database_connection(database) as connection:
        connection.execute("DELETE FROM people WHERE id = ?", (people[0],))
    with pytest.raises(ValueError, match="parent account owner does not exist"):
        plan(database, parent, document)
    with database_connection(database) as connection:
        connection.execute("DELETE FROM account_owners WHERE account_id = ?", (parent,))
    [creation] = plan(database, parent, document).files
    assert creation.new_child is not None and creation.copied_ownership == ()
    with database_connection(database) as connection:
        apply_history(connection, parent, document)
        [child] = AccountRepository(connection).gic_children(parent)
        assert AccountOwnershipRepository(connection).list_for_account(child.id) == []


def test_read_snapshot_does_not_mix_new_owner_shares_with_old_account_state(
    history_model, monkeypatch
):
    database, parent, document, people = history_model
    with database_connection(database) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
    original_get = AccountRepository.get

    def read_then_edit(repository, account_id):
        account = original_get(repository, account_id)
        with database_connection(database) as writer:
            set_account_owners(writer, parent, [(people[1], 1.0)])
        return account

    with monkeypatch.context() as patches:
        patches.setattr(AccountRepository, "get", read_then_edit)
        planner = RbcGicHistoryAccountPlanner(GicHistoryAccountRepository(database))
        [first] = planner.plan(parent, (document,)).files
    [later] = plan(database, parent, document).files
    assert len(first.copied_ownership) == 2
    assert [(owner.person_id, owner.share) for owner in later.copied_ownership] == [
        (people[1], 1.0)
    ]


def test_wrong_account_and_reconciled_savings_roll_back_child_creation(history_model):
    database, parent, document, _ = history_model
    with database_connection(database) as connection:
        other = create_account(connection, "Wrong account", "tfsa", account_number="000000")
        ReconciliationCheckpointRepository(connection).create(
            parent,
            period_start=None,
            reconciled_through="2026-09-24",
            closing_balance=100,
            net_change=0,
            transaction_count=0,
            source="manual",
        )
    with pytest.raises(ValueError, match="belongs to a different account"):
        plan(database, other, document)
    with pytest.raises(ValueError, match="Account not found"):
        plan(database, 9999, document)
    with pytest.raises(ValueError, match="Select at least one"):
        plan(database, parent)
    with database_connection(database) as connection:
        before = tuple(connection.iterdump())
        with pytest.raises(ValueError, match="belongs to a different account"):
            apply_history(connection, other, document)
        assert tuple(connection.iterdump()) == before
        with pytest.raises(ReconciledPeriodChange):
            apply_history(connection, parent, document)
        assert tuple(connection.iterdump()) == before


@pytest.mark.parametrize("same_file", (True, False))
def test_concurrent_imports_share_child_and_same_file_receipt(history_model, same_file):
    database, parent, document, _ = history_model
    barrier = Barrier(2)
    files = (document, document if same_file else redownload(document))

    def import_file(parsed):
        def parse(source):
            barrier.wait(timeout=10)
            return parsed

        with database_connection(database) as connection:
            service = RbcGicHistoryImportService(connection, parser=parse)
            return service.import_history(parent, parsed.source.filename, parsed.source.content)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(import_file, files))
    assert sorted(result["imported"] for result in results) == [0, 3]
    assert len({result["batch_id"] for result in results}) == (1 if same_file else 2)
    with database_connection(database) as connection:
        assert len(AccountRepository(connection).gic_children(parent)) == 1


def analyse(database, account, *documents):
    return RbcGicHistoryLedgerAnalysis(GicHistoryAccountRepository(database)).analyse(
        account, documents
    )


def test_ordered_ledger_and_snapshot_effects_match_actual_import(history_model):
    database, parent, document, _ = history_model
    fresh = redownload(document)
    fresh = replace(fresh, source=replace(fresh.source, filename=document.source.filename))
    day = document.evidence.statement_date
    with database_connection(database) as connection:
        earlier = TransactionRepository(connection).create(parent, "2025-08-01", 100)
        checkpoint = ReconciliationCheckpointRepository(connection).create(
            parent,
            period_start=day,
            reconciled_through=day,
            closing_balance=100,
            net_change=0,
            transaction_count=0,
            source="manual",
        )
        before = tuple(connection.iterdump())
    result = analyse(database, parent, document, document, fresh)
    first, repeat, later = result.files
    assert first.batch_row_count == repeat.batch_row_count == 3
    assert later.batch_row_count == 0
    assert first.gic.closing_snapshot.account_id is None
    assert first.gic.closing_snapshot.amount_cents == 1_045_000
    assert first.accounts.child_creation_file_index == 0
    assert first.savings.closing_snapshot.account_id == parent
    assert first.savings.closing_snapshot.amount_cents == 10_750
    assert first.savings.rows[0].enters_reconciled_period
    assert first.savings.checkpoint_reviews == ((checkpoint.id, 750),)
    child_balance, selected_balance = first.balance_updates
    assert child_balance.child_creation_file_index == 0 and child_balance.updates == ()
    assert selected_balance.updates == ((earlier.id, 10_000),)
    assert repeat.gic is repeat.savings is None
    assert repeat.accounts.repeats_file_index == 0
    assert repeat.balance_updates == (selected_balance,)
    assert all(row.duplicate for row in (*later.gic.rows, *later.savings.rows))
    assert later.gic.closing_snapshot.replaces_file_index == 0
    assert later.savings.closing_snapshot.replaces_file_index == 0

    with database_connection(database) as connection:
        assert tuple(connection.iterdump()) == before
        for parsed, expected in zip((document, document, fresh), result.files, strict=True):
            applied = apply_history(connection, parent, parsed, allow_reconciled=True)
            TransactionService(connection).recalculate_balances(parent)
            actual_count = applied["duplicates"] if expected is repeat else applied["imported"]
            assert actual_count == expected.batch_row_count
        [child] = AccountRepository(connection).gic_children(parent)
        [gic_observation] = BalanceSnapshotRepository(connection).evidence_for_account(child.id)
        [savings_observation] = BalanceSnapshotRepository(connection).evidence_for_account(parent)
        assert gic_observation.amount_cents == later.gic.closing_snapshot.amount_cents
        assert savings_observation.amount_cents == later.savings.closing_snapshot.amount_cents
        assert TransactionRepository(connection).get(earlier.id).balance_after == 100
        refreshed = ReconciliationCheckpointRepository(connection).get(checkpoint.id)
        assert refreshed.difference_cents == 750
        assert refreshed.status == refreshed.NEEDS_REVIEW
    [stored] = analyse(database, child.id, document).files
    assert stored.accounts.existing_batch.account_id == child.id
    assert [effect.account_id for effect in stored.balance_updates] == [child.id]
    assert stored.gic is stored.savings is None


@pytest.mark.parametrize("savings_closing", (0, None))
def test_explicit_child_rebuilds_only_itself_and_preserves_cents(history_model, savings_closing):
    database, parent, document, _ = history_model
    day = document.evidence.statement_date
    with database_connection(database) as connection:
        accounts = AccountRepository(connection)
        child = accounts.create_gic_child(accounts.get(parent), "Existing", GicTerms("existing"))
        transactions = TransactionRepository(connection)
        unrelated = transactions.create(parent, "2025-08-01", 100)
        earlier = transactions.create(child, "2025-08-01", 100)
        snapshots = BalanceSnapshotRepository(connection)
        snapshots.add(
            child, day, 9000, source_sheet="RBC GIC PDF", source_address=document.source.filename
        )
        [gic_observation] = snapshots.evidence_for_account(child)

    # A synthetically large observation exposes cent loss through binary floats.
    precise_cents = 9_007_199_254_740_993
    row = replace(
        document.evidence.gic_rows[0],
        amount_cents=precise_cents,
        source_balance_cents=precise_cents,
    )
    document = replace(
        document,
        evidence=replace(
            document.evidence,
            gic_rows=(row,),
            savings_rows=tuple(
                replace(savings, row_number=2) for savings in document.evidence.savings_rows
            ),
            savings_closing_cents=savings_closing,
        ),
    )
    fresh = replace(
        document, source=replace(document.source, content=document.source.content + b"\n")
    )
    first, second = analyse(database, child, document, fresh).files
    assert first.gic.closing_snapshot.replaces_snapshot_id == gic_observation.id
    assert first.gic.new_transactions == ((1, earlier.id + 1),)
    assert first.balance_updates[0].updates == ((earlier.id, 0),)
    assert [effect.account_id for effect in first.balance_updates] == [child]
    assert second.gic.rows[0].duplicate
    assert (
        first.savings.closing_snapshot.amount_cents if first.savings.closing_snapshot else None
    ) == savings_closing
    with database_connection(database) as connection:
        for parsed, expected in ((document, first), (fresh, second)):
            writer = RbcGicHistoryImportService(
                connection, parser=lambda source, parsed=parsed: parsed
            )
            actual = writer.import_history(child, parsed.source.filename, parsed.source.content)
            assert actual["imported"] == expected.batch_row_count
        assert connection.execute(
            "SELECT amount_cents, balance_after_cents FROM transactions "
            "WHERE account_id = ? AND raw_transaction_id IS NOT NULL",
            (child,),
        ).fetchall() == [(precise_cents, precise_cents)]
        assert TransactionRepository(connection).get(earlier.id).balance_after == 0
        assert TransactionRepository(connection).get(unrelated.id).balance_after is None
        assert [
            s.amount_cents
            for s in BalanceSnapshotRepository(connection).evidence_for_account(parent)
        ] == ([savings_closing] if savings_closing is not None else [])


def test_ledger_fingerprint_uses_one_committed_snapshot_across_destinations(
    history_model, monkeypatch
):
    database, parent, document, _ = history_model
    with database_connection(database) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        accounts = AccountRepository(connection)
        child = accounts.create_gic_child(
            accounts.get(parent), "Existing", GicTerms("existing-900000001")
        )
    before = analyse(database, parent, document)
    original = GicHistoryAccountRepository._read_accounts

    def read_then_write(connection, account_id, files):
        destinations = original(connection, account_id, files)
        with database_connection(database) as writer:
            BalanceSnapshotRepository(writer).add(child, "2027-01-01", 123)
        return destinations

    with monkeypatch.context() as patch:
        patch.setattr(GicHistoryAccountRepository, "_read_accounts", staticmethod(read_then_write))
        assert analyse(database, parent, document) == before
    assert analyse(database, parent, document).state_fingerprint != before.state_fingerprint
