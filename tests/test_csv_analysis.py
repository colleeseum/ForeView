# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

import sqlite3
from contextlib import closing, contextmanager
from dataclasses import FrozenInstanceError, replace

import pytest

from domain.reconciliation_checkpoint import ReconciliationCheckpoint
from domain.validation_error import ValidationError
from ingestion.parsing.generic_csv_parser import GenericCsvParser
from ingestion.parsing.import_source import ImportSource
from ingestion.parsing.parse_context import ParseContext
from institution_support.registry import institution_registry
from repositories.account_repository import AccountRepository
from repositories.balance_snapshot_repository import BalanceSnapshotRepository
from repositories.import_batch_repository import ImportBatchRepository
from repositories.reconciliation_checkpoint_repository import ReconciliationCheckpointRepository
from repositories.transaction_analysis_repository import TransactionAnalysisRepository
from repositories.transaction_repository import TransactionRepository
from services.imports.csv_import_service import CsvImportService
from services.imports.transaction_analysis_service import TransactionAnalysisService
from services.transactions.transaction_service import TransactionService
from tests.support import create_account, ensure_domain_schema


@contextmanager
def edit(database):
    with closing(sqlite3.connect(database)) as connection, connection:
        yield connection


@pytest.fixture
def model(tmp_path):
    database = tmp_path / "synthetic.sqlite3"
    with edit(database) as connection:
        ensure_domain_schema(connection)
        account = create_account(connection, "Synthetic", "tfsa", account_number="000001")
    return database, account


def document(*rows, header="Date,Amount,Description"):
    source = ImportSource("synthetic.csv", (header + "\n" + "\n".join(rows) + "\n").encode())
    return GenericCsvParser().parse(source, context=ParseContext())


def dump(database):
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
        return tuple(connection.iterdump())


def analyse(model, parsed):
    database, account = model
    before = dump(database)
    try:
        return TransactionAnalysisService(TransactionAnalysisRepository(database)).analyse(
            account, parsed
        )
    finally:
        assert dump(database) == before


def analyse_selection(model, *documents):
    database, account = model
    before = dump(database)
    try:
        return TransactionAnalysisService(
            TransactionAnalysisRepository(database)
        ).analyse_selection(account, documents)
    finally:
        assert dump(database) == before


def test_ordered_analysis_matches_confirmed_imports_and_carries_recalculated_balances(model):
    database, account = model
    with edit(database) as connection:
        BalanceSnapshotRepository(connection).add(account, "2026-01-31", 100)
        locked = checkpoint(connection, account, "2026-01-31")

    first = document("2026-01-20,10,Deposit")
    second = document(
        "2026-01-20,10,Deposit,100",
        "2026-01-19,-3,Purchase,",
        header="Date,Amount,Description,Balance",
    )
    third = replace(second, source=replace(second.source, filename="renamed.csv"))
    ordered = analyse_selection(model, first, second, third)
    assert ordered == analyse_selection(model, first, second, third)
    assert [file.duplicate_count for file in ordered.files] == [0, 1, 1]
    assert [file.analysis.reconciled_period_count for file in ordered.files] == [1, 1, 0]
    assert ordered.files[2].repeats_file_index == 1
    assert ordered.files[2].status == "already_imported"
    assert ordered.files[2].new_transactions == ()
    assert ordered.files[2].checkpoint_reviews == ()
    assert not ordered.files[1].analysis.rows[1].duplicate
    assert ordered.files[1].analysis.rows[1].row.source_balance_cents is None

    reversed_order = analyse_selection(model, second, first)
    assert reversed_order.state_fingerprint == ordered.state_fingerprint
    assert [file.analysis.new_count for file in reversed_order.files] == [2, 0]

    with edit(database) as connection:
        for parsed, file in zip((first, second, third), ordered.files, strict=True):
            applied = CsvImportService(connection).import_transactions(
                account, parsed.source.filename, parsed.source.content, allow_reconciled=True
            )
            assert applied["imported"] == len(file.new_transactions)
            assert applied["duplicates"] == file.duplicate_count
            TransactionService(connection).recalculate_balances(account)
            assert dict(
                connection.execute("SELECT id, balance_after_cents FROM transactions")
            ) == dict(file.balance_updates)
            for checkpoint_id, difference in file.checkpoint_reviews:
                assert checkpoint_id == locked.id
                saved = ReconciliationCheckpointRepository(connection).get(checkpoint_id)
                assert saved is not None
                assert saved.status == ReconciliationCheckpoint.NEEDS_REVIEW
                assert saved.difference_cents == difference
    assert [file.checkpoint_reviews for file in ordered.files] == [
        ((locked.id, 1000),),
        ((locked.id, 700),),
        (),
    ]


def test_committed_batch_repeat_keeps_provenance_and_can_rebuild_balance(model):
    database, account = model
    first = document("2026-01-20,10,Deposit")
    next_file = document("2026-01-20,10,Deposit,100", header="Date,Amount,Description,Balance")
    with edit(database) as connection:
        other = create_account(connection, "Other", "tfsa", account_number="000002")
        batch = ImportBatchRepository(connection).create(
            other, "original.csv", first.source.content_hash, row_count=7
        )
        row = TransactionRepository(connection).create(
            account, "2026-01-20", 10, description="Deposit"
        )
        BalanceSnapshotRepository(connection).add(account, "2026-01-31", 100)
    result = analyse_selection(model, first, next_file)
    duplicate, following = result.files
    assert duplicate.analysis.existing_batch == batch
    assert duplicate.duplicate_count == 7
    assert duplicate.status == "already_imported"
    assert duplicate.balance_updates == ((row.id, 10_000),)
    assert following.analysis.rows[0].duplicate


def test_ordered_analysis_uses_provider_balance_exclusions(model):
    database, account = model
    with edit(database) as connection:
        BalanceSnapshotRepository(connection).add(account, "2026-01-31", 100)
    excluded = document(
        "2026-01-19,2,Excluded,rbc_tfsa_pdf", header="Date,Amount,Description,source"
    )
    included = document("2026-01-20,10,Deposit")
    initial, following = analyse_selection(model, excluded, included).files
    [(source_row_number, excluded_id)] = initial.new_transactions
    assert source_row_number == 2
    assert initial.balance_updates == ()
    assert excluded_id not in dict(following.balance_updates)
    assert list(dict(following.balance_updates).values()) == [10_000]


@pytest.mark.parametrize("change", ["account", "ledger", "anchor", "checkpoint", "batch"])
def test_selection_fingerprint_covers_committed_analysis_inputs(model, change):
    database, account = model
    parsed = document("2026-01-20,1,Deposit")
    before = analyse_selection(model, parsed).state_fingerprint
    with edit(database) as connection:
        if change == "account":
            connection.execute(
                "UPDATE accounts SET account_number = ? WHERE id = ?", ("2", account)
            )
        elif change == "ledger":
            TransactionRepository(connection).create(account, "2026-01-20", 1)
        elif change == "anchor":
            BalanceSnapshotRepository(connection).add(account, "2026-01-31", 100)
        elif change == "checkpoint":
            checkpoint(connection, account, "2026-01-31")
        else:
            ImportBatchRepository(connection).create(
                account, "first.csv", parsed.source.content_hash
            )
    assert analyse_selection(model, parsed).state_fingerprint != before


def test_later_invalid_file_and_empty_selection_leave_database_unchanged(model):
    first = document("2026-01-20,10,Deposit")
    with pytest.raises(ValueError, match="at least one"):
        analyse_selection(model)
    for later in (
        replace(first, account_number="000002"),
        replace(document("2026-01-21,20,Deposit"), account_number="000002"),
    ):
        with pytest.raises(ValueError, match="does not match"):
            analyse_selection(model, first, later)


def checkpoint(connection, account, through, status=ReconciliationCheckpoint.RECONCILED):
    repository = ReconciliationCheckpointRepository(connection)
    result = repository.create(
        account,
        period_start=None,
        reconciled_through=through,
        closing_balance=0,
        net_change=0,
        transaction_count=0,
        source="synthetic",
    )
    if status != result.status:
        repository.set_status(result.id, status, None)
    return result


def test_occurrences_match_starting_ledger_without_collapsing_new_repeats(model):
    database, account = model
    with edit(database) as connection:
        TransactionRepository(connection).create(account, "2026-01-20", 1.23, description="Credit")
    parsed = document(*["2026-01-20,1.23,Credit"] * 3)
    result = analyse(model, parsed)
    assert result.status == "analysed"
    assert (result.new_count, result.duplicate_count, result.reconciled_period_count) == (2, 1, 0)
    assert [r.duplicate for r in result.rows] == [True, False, False]
    assert [r.row for r in result.rows] == list(parsed.rows)
    assert result.locked_through is None


def test_matching_uses_descriptions_and_optional_printed_balances(model):
    database, account = model
    with edit(database) as connection:
        transactions = TransactionRepository(connection)
        transactions.create(account, "2026-01-20", 1, description="Credit", balance_after=0)
        transactions.create(account, "2026-01-20", 1, description="Credit", balance_after=10)
    parsed = document(
        "2026-01-20,1,Credit,0",
        "2026-01-20,1,Credit,5",
        "2026-01-20,1,Credit,",
        "2026-01-20,1,Other,0",
        header="Date,Amount,Description,Balance",
    )
    result = analyse(model, parsed)
    # A missing balance uses the independent base key, just like the legacy matcher.
    assert [r.duplicate for r in result.rows] == [True, False, True, False]
    assert result.duplicate_count == result.new_count == 2


def test_missing_and_empty_descriptions_are_distinct(model):
    database, account = model
    with edit(database) as connection:
        TransactionRepository(connection).create(account, "2026-01-20", 1, description=None)
    missing = analyse(model, document("2026-01-20,1", header="Date,Amount"))
    empty = analyse(model, document("2026-01-20,1,"))
    assert missing.duplicate_count == 1
    assert empty.new_count == 1


@pytest.mark.parametrize("stored_date", ["20260120", "2026-W04-2"])
def test_equivalent_legacy_iso_dates_match_without_rewriting_the_ledger(model, stored_date):
    database, account = model
    with edit(database) as connection:
        TransactionRepository(connection).create(account, stored_date, 1, description="Credit")
    assert analyse(model, document("2026-01-20,1,Credit")).duplicate_count == 1


def test_reading_integer_cent_ledger_does_not_round_through_float_money(model):
    database, account = model
    with edit(database) as connection:
        transaction = TransactionRepository(connection).create(account, "2026-01-20", 1)
        connection.execute(
            "UPDATE transactions SET amount_cents = ?, balance_after_cents = ? WHERE id = ?",
            (100000000000000001, 100000000000000001, transaction.id),
        )
    result = analyse(
        model,
        document(
            "2026-01-20,1000000000000000.01,1000000000000000.01", header="Date,Amount,Balance"
        ),
    )
    assert result.duplicate_count == 1


def test_exact_file_duplicate_retains_original_account_and_imported_row_count(model):
    database, account = model
    parsed = document("2026-01-20,1,Credit", "2026-01-20,1,Credit")
    with edit(database) as connection:
        other = create_account(connection, "Other", "tfsa", account_number="000002")
        batch = ImportBatchRepository(connection).create(
            other, "original.csv", parsed.source.content_hash, row_count=1
        )
        checkpoint(connection, account, "2026-12-31")
    result = analyse(model, parsed)
    assert result.status == "already_imported"
    assert result.existing_batch == batch
    assert result.existing_batch.account_id == other
    assert result.account.id == account
    assert (result.new_count, result.duplicate_count, result.reconciled_period_count) == (0, 1, 0)
    assert result.rows == ()
    assert result.locked_through is None


@pytest.mark.parametrize("through", ["20260131", "2026-W05-6", "2026-01-31"])
def test_only_new_transactions_entering_an_active_lock_need_approval(model, through):
    database, account = model
    with edit(database) as connection:
        checkpoint(connection, account, through, ReconciliationCheckpoint.NEEDS_REVIEW)
        checkpoint(connection, account, "bad-date")
        checkpoint(connection, account, "2027-12-31", ReconciliationCheckpoint.SUPERSEDED)
        TransactionRepository(connection).create(account, "2026-01-20", 1, description="Existing")
    result = analyse(
        model, document("2026-01-20,1,Existing", "2026-01-01,1,New", "2026-02-20,1,Later")
    )
    assert result.locked_through == "2026-01-31"
    assert [r.enters_reconciled_period for r in result.rows] == [False, True, False]
    assert result.reconciled_period_count == 1


def test_only_malformed_or_superseded_checkpoints_do_not_lock_the_account(model):
    database, account = model
    with edit(database) as connection:
        checkpoint(connection, account, "not-a-date")
        checkpoint(connection, account, "2027-12-31", ReconciliationCheckpoint.SUPERSEDED)
    assert analyse(model, document("2026-01-20,1,New")).locked_through is None


@pytest.mark.parametrize("source_account", ["", "---", "000002"])
def test_source_account_mismatch_does_not_change_any_tables(model, source_account):
    with pytest.raises(ValueError, match="does not match"):
        analyse(model, replace(document("2026-01-20,1,Credit"), account_number=source_account))


def test_formatted_source_account_matches_the_selected_account(model):
    result = analyse(model, replace(document("2026-01-20,1,Credit"), account_number="000-001"))
    assert result.new_count == 1


def test_unknown_account_is_rejected_and_missing_database_is_not_created(model, tmp_path):
    database, _ = model
    with pytest.raises(ValidationError, match="Account not found"):
        analyse((database, 99999), document("2026-01-20,1,Credit"))
    absent = tmp_path / "absent.sqlite3"
    with pytest.raises(sqlite3.OperationalError):
        TransactionAnalysisRepository(absent).read(1, "missing")
    assert not absent.exists()


def test_empty_document_and_result_values_remain_immutable(model):
    result = analyse(model, document())
    assert result.status == "analysed"
    assert (result.new_count, result.duplicate_count, result.reconciled_period_count) == (0, 0, 0)
    with pytest.raises(FrozenInstanceError):
        result.locked_through = "2026-01-01"
    populated = analyse(model, document("2026-01-20,1,Credit"))
    with pytest.raises(FrozenInstanceError):
        populated.rows[0].duplicate = True


def test_snapshot_connection_is_read_only_and_closed_even_on_errors(model, monkeypatch):
    database, account = model
    original_connect = sqlite3.connect
    connections = []

    def connect(database_uri, **kwargs):
        assert database_uri.endswith("?mode=ro") and kwargs["uri"] is True
        connection = original_connect(database_uri, **kwargs)
        connections.append(connection)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            connection.execute("CREATE TABLE forbidden(value TEXT)")
        return connection

    monkeypatch.setattr(sqlite3, "connect", connect)
    TransactionAnalysisRepository(database).read(account, "missing")
    with pytest.raises(ValidationError):
        TransactionAnalysisRepository(database).read(99999, "missing")
    for connection in connections:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connection.execute("SELECT 1")


@pytest.mark.parametrize("ordered", [False, True])
def test_account_batch_ledger_and_checkpoints_share_one_read_snapshot(model, monkeypatch, ordered):
    database, account = model
    parsed = document("2026-01-20,1,Credit")
    with edit(database) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
    original_get = AccountRepository.get

    def read_then_change(self, account_id):
        result = original_get(self, account_id)  # Establish the SQLite read snapshot.
        with edit(database) as writer:
            TransactionRepository(writer).create(account, "2026-01-20", 1, description="Credit")
            BalanceSnapshotRepository(writer).add(account, "2026-01-31", 100)
            checkpoint(writer, account, "2026-01-31")
            ImportBatchRepository(writer).create(
                account, "concurrent.csv", parsed.source.content_hash
            )
        return result

    monkeypatch.setattr(AccountRepository, "get", read_then_change)
    repository = TransactionAnalysisRepository(database)
    file_hash = parsed.source.content_hash
    if ordered:
        state = repository.read_selection(account, (file_hash,), institution_registry())
        assert state.batches == ((file_hash, None),)
        assert state.selected.balance_rows == () and state.selected.anchor is None
        assert state.selected.ledger == () and state.selected.checkpoints == ()
    else:
        state = repository.read(account, file_hash)
        assert state.existing_batch is None
        assert state.ledger == () and state.checkpoints == ()
    monkeypatch.setattr(AccountRepository, "get", original_get)
    if ordered:
        current = repository.read_selection(account, (file_hash,), institution_registry())
        assert dict(current.batches)[file_hash] is not None
        assert len(current.selected.balance_rows) == 1 and current.selected.anchor is not None
        assert len(current.selected.ledger) == len(current.selected.checkpoints) == 1
    else:
        current = repository.read(account, file_hash)
        assert current.existing_batch is not None
        assert len(current.ledger) == len(current.checkpoints) == 1
