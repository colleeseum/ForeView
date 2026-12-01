# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Re-importing data the application already holds must not duplicate transactions."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from devtools.synthetic.synthetic_documents import (
    create_synthetic_eq_statement,
    create_synthetic_fixture_set,
    create_synthetic_rbc_deposit_statement,
)
from domain.money import optional_cents, to_cents
from domain.reconciliation_checkpoint import ReconciliationCheckpoint
from infrastructure.runtime_config import RuntimeConfig
from ingestion.parsing.generic_csv_parser import GenericCsvParser
from ingestion.parsing.import_source import ImportSource
from ingestion.parsing.parse_context import ParseContext
from institution_support.document_detection import detect_importer
from institutions.eq.transaction_pdf_parser import EqTransactionPdfParser
from institutions.questrade.sync import sync_questrade_connection
from institutions.rbc.deposit_statement_parser import RbcDepositStatementParser
from institutions.rbc.document_importers import import_rbc_statement_pdf
from institutions.rbc.transaction_csv_parser import RbcTransactionCsvParser
from repositories.balance_snapshot_repository import BalanceSnapshotRepository
from repositories.import_batch_repository import ImportBatchRepository
from repositories.questrade_authorization_repository import QuestradeAuthorizationRepository
from repositories.raw_transaction_repository import RawTransactionRepository
from repositories.reconciliation_checkpoint_repository import ReconciliationCheckpointRepository
from repositories.statement_reconciliation_repository import StatementReconciliationRepository
from repositories.transaction_analysis_repository import TransactionAnalysisRepository
from repositories.transaction_repository import TransactionRepository
from services.imports.csv_import_service import CsvImportService
from services.imports.transaction_analysis_service import TransactionAnalysisService
from services.transactions.transaction_service import TransactionService
from tests.support import (
    create_account,
    create_person,
    ensure_domain_schema,
    import_csv_transactions,
    import_pdf_transactions,
    resolve_import_account,
    set_account_owners,
)

# Appending a PDF comment changes the file hash without changing its content,
# as happens when a statement is downloaded again.
REDOWNLOADED = b"\n% downloaded again\n"


@pytest.fixture
def deposit_preview(tmp_path):
    database = tmp_path / "preview.sqlite3"
    pdf = create_synthetic_rbc_deposit_statement(tmp_path / "monthly.pdf")
    statement = RbcDepositStatementParser().parse(ImportSource(pdf.name, pdf.read_bytes()))
    with closing(sqlite3.connect(database)) as connection, connection:
        ensure_domain_schema(connection)
        account = create_account(
            connection,
            "Synthetic RBC",
            "non_registered",
            institution="RBC",
            account_number=statement.summary.account_number,
        )
    return database, account, statement


def _preview(database, account, *documents):
    service = TransactionAnalysisService(TransactionAnalysisRepository(database))
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
        before = tuple(connection.iterdump())
        try:
            return service.analyse_selection(account, documents)
        finally:
            assert tuple(connection.iterdump()) == before


def test_rbc_deposit_preview_matches_ordered_csv_import_and_checkpoint_effects(deposit_preview):
    database, account, statement = deposit_preview
    with closing(sqlite3.connect(database)) as connection, connection:
        existing = ReconciliationCheckpointRepository(connection).create(
            account,
            period_start="2026-08-15",
            reconciled_through="2026-08-19",
            closing_balance=1000,
            net_change=0,
            transaction_count=0,
            source="manual",
        )
    first_csv = GenericCsvParser().parse(
        ImportSource(
            "first.csv",
            b"Date,Amount,Description\n2026-08-19,100,Credit\n2026-08-25,-25,Purchase\n",
        ),
        context=ParseContext(),
    )
    after_csv = GenericCsvParser().parse(
        ImportSource(
            "later.csv",
            b"Date,Amount,Description,Balance\n2026-08-25,-25,Purchase,1075\n"
            b"2026-09-03,1,Interest,\n",
        ),
        context=ParseContext(),
    )
    renamed = replace(statement, source=replace(statement.source, filename="copy.pdf"))
    empty = _preview(database, account, statement).files[0]
    assert empty.reconciliation_status == "no_matching_transactions"
    assert empty.checkpoint_id is None

    files = _preview(
        database,
        account,
        first_csv,
        statement,
        after_csv,
        renamed,
        statement,
    ).files
    initial, proposed, later, repeat, same_name = files
    assert initial.checkpoint_reviews == ((existing.id, 10_000),)
    assert proposed.batch_row_count == 2
    assert proposed.reconciliation_status == "reconciled"
    assert proposed.comparison.net_change_cents == 7500
    assert proposed.comparison.difference_cents == 0
    assert proposed.superseded_checkpoint_ids == (existing.id,)
    assert proposed.closing_snapshot.amount_cents == 107_500
    assert later.duplicate_count == 1
    assert later.checkpoint_reviews == ((proposed.checkpoint_id, 100),)
    assert repeat.duplicate_count == 2 and repeat.repeats_file_index == 1
    assert repeat.closing_snapshot.source_address == "copy.pdf"
    assert repeat.closing_snapshot.replaces_file_index is None
    assert same_name.closing_snapshot.replaces_file_index == 1
    assert same_name.status == "already_reconciled"

    with closing(sqlite3.connect(database)) as connection:
        checkpoints = ReconciliationCheckpointRepository(connection)
        for parsed, effect in zip(
            (first_csv, statement, after_csv, renamed, statement), files, strict=True
        ):
            if parsed in (first_csv, after_csv):
                result = CsvImportService(connection).import_transactions(
                    account, parsed.source.filename, parsed.source.content, allow_reconciled=True
                )
                balances = effect.balance_updates
            else:
                result = import_rbc_statement_pdf(
                    connection, account, parsed.source.filename, parsed.source.content
                )
                assert result["status"] == effect.status
                assert result["reconciliation_status"] == effect.reconciliation_status
                balances = effect.balance_updates[0].updates
            assert result["duplicates"] == effect.duplicate_count
            TransactionService(connection).recalculate_balances(account)
            connection.commit()
            for transaction_id, value in balances:
                assert connection.execute(
                    "SELECT balance_after_cents FROM transactions WHERE id = ?", (transaction_id,)
                ).fetchone() == (value,)
        assert checkpoints.get(existing.id).status == ReconciliationCheckpoint.SUPERSEDED
        [active] = checkpoints.active_for_account(account)
        assert active.status == ReconciliationCheckpoint.NEEDS_REVIEW
        assert active.difference_cents == 100
        [saved] = StatementReconciliationRepository(connection).list_for_account(account)
        assert saved.csv_transaction_count == proposed.batch_row_count
        assert saved.csv_net_change_cents == proposed.comparison.net_change_cents
        assert saved.difference_cents == proposed.comparison.difference_cents
        assert [
            (row.source_address, row.amount_cents)
            for row in BalanceSnapshotRepository(connection).evidence_for_account(account)
        ] == [("copy.pdf", 107_500), ("monthly.pdf", 107_500)]


def test_stored_rbc_repeat_previews_both_account_rebuilds_and_fingerprints_provenance(
    deposit_preview,
):
    database, account, statement = deposit_preview
    with closing(sqlite3.connect(database)) as connection, connection:
        other = create_account(connection, "Other", "non_registered", account_number="000000")
        original_row = TransactionRepository(connection).create(account, "2026-08-20", 75)
        other_row = TransactionRepository(connection).create(other, "2026-08-20", 10)
        BalanceSnapshotRepository(connection).add(other, "2026-08-30", 20)
        import_rbc_statement_pdf(
            connection, account, statement.source.filename, statement.source.content
        )
        TransactionRepository(connection).set_balance_cents(original_row.id, 1)
        [original] = BalanceSnapshotRepository(connection).evidence_for_account(account)

    before = _preview(database, other, statement)
    [repeat] = before.files
    assert repeat.duplicate_count == 1 and repeat.comparison is None
    assert repeat.existing_batch.account_id == repeat.account_id == account
    assert repeat.existing_reconciliation.status == "reconciled"
    assert repeat.closing_snapshot.replaces_snapshot_id == original.id
    assert [(item.account_id, dict(item.updates)) for item in repeat.balance_updates] == [
        (account, {original_row.id: 107_500}),
        (other, {other_row.id: 2000}),
    ]
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            "UPDATE balance_snapshots SET contribution_cents = 123 WHERE id = ?", (original.id,)
        )
    modified = _preview(database, other, statement)
    assert modified.files == before.files
    assert modified.state_fingerprint != before.state_fingerprint
    with closing(sqlite3.connect(database)) as connection, connection:
        import_rbc_statement_pdf(
            connection, other, statement.source.filename, statement.source.content
        )
        TransactionService(connection).recalculate_balances(other)
        assert dict(connection.execute("SELECT id, balance_after_cents FROM transactions")) == {
            original_row.id: 107_500,
            other_row.id: 2000,
        }


def test_rbc_preview_rejects_conflicting_periods_and_retains_repeat_without_record(deposit_preview):
    database, account, statement = deposit_preview
    redownload = RbcDepositStatementParser().parse(
        replace(statement.source, content=statement.source.content + REDOWNLOADED)
    )
    with pytest.raises(ValueError, match="already exists"):
        _preview(database, account, statement, redownload)
    with closing(sqlite3.connect(database)) as connection, connection:
        other = create_account(connection, "Other", "non_registered", account_number="000000")
    with pytest.raises(ValueError, match="does not match"):
        _preview(database, other, statement)
    with closing(sqlite3.connect(database)) as connection, connection:
        hash_only_batch = ImportBatchRepository(connection).create(
            account, "prior.pdf", statement.source.content_hash, 6
        )
    before = _preview(database, account, statement)
    [effect] = before.files
    assert effect.existing_batch == hash_only_batch
    assert effect.duplicate_count == 6
    assert effect.status == "already_reconciled"
    assert effect.reconciliation_status is None and effect.closing_snapshot is None
    with closing(sqlite3.connect(database)) as connection, connection:
        import_rbc_statement_pdf(
            connection,
            account,
            redownload.source.filename,
            redownload.source.content,
        )
    third = RbcDepositStatementParser().parse(
        replace(statement.source, content=statement.source.content + REDOWNLOADED * 2)
    )
    with pytest.raises(ValueError, match="already exists"):
        _preview(database, account, third)


def test_rbc_preview_keeps_a_newer_anchor_and_models_a_repeat_without_closing_cents(
    deposit_preview,
):
    database, account, statement = deposit_preview
    with closing(sqlite3.connect(database)) as connection, connection:
        row = TransactionRepository(connection).create(account, "2026-08-16", 80)
        BalanceSnapshotRepository(connection).add(account, "2026-09-15", 2000)
    [proposal] = _preview(database, account, statement).files
    assert proposal.reconciliation_status == "difference"
    assert proposal.checkpoint_id is None
    assert proposal.closing_snapshot.amount_cents == 107_500
    assert proposal.balance_updates[0].updates == ((row.id, 200_000),)
    with closing(sqlite3.connect(database)) as connection, connection:
        result = import_rbc_statement_pdf(
            connection, account, statement.source.filename, statement.source.content
        )
        assert result["reconciliation_status"] == proposal.reconciliation_status
        assert connection.execute(
            "SELECT balance_after_cents FROM transactions WHERE id = ?", (row.id,)
        ).fetchone() == (200_000,)
        connection.execute(
            "UPDATE statement_reconciliations SET closing_balance_cents = NULL WHERE id = ?",
            (result["reconciliation_id"],),
        )
    [repeat] = _preview(database, account, statement).files
    assert repeat.existing_reconciliation.closing_balance_cents is None
    assert repeat.closing_snapshot is None
    assert repeat.balance_updates == proposal.balance_updates


@pytest.mark.parametrize("rbc", [False, True])
def test_immutable_csv_parsing_is_read_only_and_matches_current_import(tmp_path, rbc):
    database = tmp_path / "synthetic.sqlite3"
    with closing(sqlite3.connect(database)) as connection, connection:
        ensure_domain_schema(connection)
        account = create_account(
            connection,
            "Synthetic",
            "non_registered",
            account_number="000001",
            institution="RBC" if rbc else "Synthetic",
        )
    source = ImportSource(
        "synthetic.csv",
        (
            "Date de l'opération,Numéro du compte,CAD$,Description 1,Description 2\n"
            "01/20/2026,000001,-12.34,Épicerie,\n"
            "01/20/2026,000001,-12.34,Épicerie,\n"
            if rbc
            else "Date,Amount,Description,Balance\n2026-01-20,-12.34,Épicerie,\n"
            "2026-01-20,-12.34,Épicerie,0\n"
        ).encode(),
    )
    context = ParseContext("RBC" if rbc else "Synthetic", "000001")
    parser = RbcTransactionCsvParser() if rbc else GenericCsvParser()
    readonly = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    try:
        before = tuple(readonly.iterdump())
        document = parser.parse(source, context=context)
        assert parser.parse(source, context=context) == document
        assert tuple(readonly.iterdump()) == before
        assert not readonly.in_transaction
    finally:
        readonly.close()
    assert document is not None
    analysis_service = TransactionAnalysisService(TransactionAnalysisRepository(database))
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as reader:
        dump_before_analysis = tuple(reader.iterdump())
    analysis = analysis_service.analyse(account, document)
    assert analysis.status == "analysed"
    assert analysis.new_count == 2 and analysis.duplicate_count == 0
    assert analysis.reconciled_period_count == 0
    redownloaded = parser.parse(
        ImportSource("redownloaded.csv", source.content + b"\n"), context=context
    )
    assert redownloaded is not None
    ordered = analysis_service.analyse_selection(account, (document, redownloaded))
    assert ordered.files[0].analysis == analysis
    assert ordered.files[1].new_transactions == ()
    assert ordered.files[1].duplicate_count == 2
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as reader:
        assert tuple(reader.iterdump()) == dump_before_analysis
    with closing(sqlite3.connect(database)) as connection, connection:
        result = CsvImportService(connection).import_transactions(
            account, source.filename, source.content
        )
        assert result["imported"] == len(document.rows) == 2
        stored = TransactionRepository(connection).list_for_account(account)
        for parsed, transaction in zip(document.rows, stored, strict=True):
            assert parsed.transaction_date == transaction.transaction_date
            assert parsed.description == transaction.description
            assert parsed.amount_cents == to_cents(transaction.amount)
            assert parsed.source_balance_cents == optional_cents(transaction.balance_after)
        overlapping = analysis_service.analyse(account, redownloaded)
        assert overlapping.status == "analysed"
        assert overlapping.duplicate_count == 2 and overlapping.new_count == 0
        applied_overlap = CsvImportService(connection).import_transactions(
            account, redownloaded.source.filename, redownloaded.source.content
        )
        assert applied_overlap["imported"] == len(ordered.files[1].new_transactions)
        assert applied_overlap["duplicates"] == ordered.files[1].duplicate_count
    repeated = analysis_service.analyse(account, document)
    assert repeated.status == "already_imported"
    assert repeated.duplicate_count == 2 and repeated.new_count == 0


def test_csv_followed_by_eq_statement_proposes_the_same_effects_as_import(tmp_path):
    database = tmp_path / "eq-preview.sqlite3"
    with closing(sqlite3.connect(database)) as connection, connection:
        ensure_domain_schema(connection)
        account = create_account(
            connection,
            "Synthetic EQ",
            "non_registered",
            account_number="999-888-777",
            institution="EQ",
        )
        BalanceSnapshotRepository(connection).add(account, "2026-01-31", 1100)
        locked = ReconciliationCheckpointRepository(connection).create(
            account,
            period_start=None,
            reconciled_through="2026-01-31",
            closing_balance=0,
            net_change=0,
            transaction_count=0,
            source="synthetic",
        )

    context = ParseContext("EQ", "999-888-777")
    csv = GenericCsvParser().parse(
        ImportSource(
            "synthetic.csv", b"Date,Amount,Description\n2026-01-12,100,Synthetic deposit\n"
        ),
        context=context,
    )
    statement = create_synthetic_eq_statement(tmp_path / "synthetic.pdf")
    source = ImportSource(statement.name, statement.read_bytes())
    parser = EqTransactionPdfParser()
    pdf = parser.parse(source, context=context)
    redownload = parser.parse(
        ImportSource("downloaded-again.pdf", source.content + b"\n"), context=context
    )
    assert pdf is not None and redownload is not None
    assert detect_importer(source.content) is None
    service = TransactionAnalysisService(TransactionAnalysisRepository(database))
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as reader:
        before = tuple(reader.iterdump())
        result = service.analyse_selection(account, (csv, pdf, pdf, redownload))
        assert tuple(reader.iterdump()) == before

    csv_effects, pdf_effects, repeated, overlapping = result.files
    assert [row.duplicate for row in pdf_effects.analysis.rows] == [True, False, False]
    assert [row.row.source_balance_cents for row in pdf_effects.analysis.rows] == [
        110_000,
        107_500,
        107_750,
    ]
    assert csv_effects.checkpoint_reviews == ((locked.id, 10_000),)
    assert pdf_effects.checkpoint_reviews == ((locked.id, 7750),)
    assert repeated.repeats_file_index == 1 and repeated.duplicate_count == 2
    assert repeated.new_transactions == ()
    assert overlapping.duplicate_count == 3 and overlapping.new_transactions == ()

    with closing(sqlite3.connect(database)) as connection, connection:
        importer = CsvImportService(connection)
        raw_rows = RawTransactionRepository(connection)
        checkpoints = ReconciliationCheckpointRepository(connection)
        for index, file in enumerate(result.files):
            current = file.analysis.document.source
            if index == 0:
                applied = importer.import_transactions(
                    account, current.filename, current.content, allow_reconciled=True
                )
            else:
                applied = import_pdf_transactions(
                    connection,
                    account,
                    current.filename,
                    current.content,
                    allow_reconciled=True,
                )
            assert (applied["imported"], applied["duplicates"]) == (
                len(file.new_transactions),
                file.duplicate_count,
            )
            if file.analysis.rows:
                assert [row.raw_data for row in raw_rows.list_for_batch(applied["batch_id"])] == [
                    row.row.raw_data for row in file.analysis.rows
                ]
            TransactionService(connection).recalculate_balances(account)
            balances = dict(connection.execute("SELECT id, balance_after_cents FROM transactions"))
            assert all(balances[row_id] == cents for row_id, cents in file.balance_updates)
            for checkpoint_id, difference in file.checkpoint_reviews:
                checkpoint = checkpoints.get(checkpoint_id)
                assert checkpoint is not None
                assert checkpoint.status == ReconciliationCheckpoint.NEEDS_REVIEW
                assert checkpoint.difference_cents == difference
        assert sorted(balances.values()) == [107_500, 107_750, 110_000]
    stored = service.analyse_selection(account, (pdf,)).files[0]
    assert stored.status == "already_imported"
    assert stored.analysis.existing_batch is not None
    assert stored.analysis.existing_batch.filename == source.filename
    assert stored.analysis.existing_batch.account_id == account
    assert stored.duplicate_count == 2


def _count(connection: sqlite3.Connection) -> int:
    return connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]


@pytest.mark.parametrize("balances", [("0", ""), ("", "0")])
def test_mixed_printed_balance_rows_match_only_the_imports_starting_ledger(tmp_path, balances):
    database = tmp_path / "mixed-balances.sqlite3"
    with closing(sqlite3.connect(database)) as connection, connection:
        ensure_domain_schema(connection)
        account = create_account(connection, "Synthetic", "tfsa", account_number="000001")
    content = (
        "Date,Amount,Description,Balance\n"
        + "".join(f"2026-01-20,1,Credit,{balance}\n" for balance in balances)
    ).encode()
    source = ImportSource("mixed.csv", content)
    parsed = GenericCsvParser().parse(source, context=ParseContext())
    service = TransactionAnalysisService(TransactionAnalysisRepository(database))
    analysis = service.analyse(account, parsed)
    assert (analysis.new_count, analysis.duplicate_count) == (2, 0)
    with closing(sqlite3.connect(database)) as connection, connection:
        imported = CsvImportService(connection).import_transactions(
            account, source.filename, content
        )
        assert (imported["imported"], imported["duplicates"]) == (2, 0)
    # A new file/hash still matches the rows that predate that import.
    with closing(sqlite3.connect(database)) as connection, connection:
        repeated = CsvImportService(connection).import_transactions(
            account, "again.csv", content + b"\n"
        )
        assert (repeated["imported"], repeated["duplicates"]) == (0, 2)


class DocumentReimportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.fixtures = create_synthetic_fixture_set(Path(cls.directory.name))

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def setUp(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        ensure_domain_schema(self.connection)
        self.addCleanup(self.connection.close)

    def _account_and_importer(self, key: str, content: bytes):
        if key == "eq_pdf":
            account = create_account(
                self.connection,
                "EQ",
                "non_registered",
                account_number="999-888-777",
                institution="EQ Bank",
            )
            return account, import_pdf_transactions
        detected = detect_importer(content)
        self.assertIsNotNone(detected)
        if key == "achieva_gic_pdf":
            owner = create_person(self.connection, "Owner")
            account = create_account(
                self.connection,
                "Achieva",
                "tfsa",
                account_number="SYN-ACH-001",
                institution="Achieva",
            )
            set_account_owners(self.connection, account, [(owner, 1.0)])
            return account, detected.importer
        account = resolve_import_account(
            self.connection, detected.spec.importer_name, content, "statement.pdf"
        )
        return account, detected.importer

    def test_redownloaded_statement_adds_no_transactions(self):
        for key in (
            "eq_pdf",
            "achieva_gic_pdf",
            "rbc_gic_pdf",
            "rbc_resp_pdf",
            "rbc_tfsa_pdf",
            "manulife_pdf",
            "sunlife_history_pdf",
        ):
            with self.subTest(key):
                self.setUp()
                content = self.fixtures[key].read_bytes()
                account, importer = self._account_and_importer(key, content)
                importer(self.connection, account, "first.pdf", content)
                imported = _count(self.connection)
                self.assertGreater(imported, 0)

                importer(self.connection, account, "again.pdf", content + REDOWNLOADED)

                self.assertEqual(_count(self.connection), imported)


class CsvReimportTests(unittest.TestCase):
    HEADER = "Date,Description,Amount\n"

    def setUp(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        ensure_domain_schema(self.connection)
        self.addCleanup(self.connection.close)
        self.account = create_account(
            self.connection, "CSV", "non_registered", account_number="CSV-1", institution="Test"
        )

    def _import(self, name: str, rows: str, newline: str = "\n"):
        content = (self.HEADER + rows).replace("\n", newline).encode()
        return import_csv_transactions(self.connection, self.account, name, content)

    def test_reexport_with_different_bytes_adds_nothing(self):
        rows = "2026-01-10,Pay,100\n2026-02-10,Pay,100\n2026-03-10,Pay,100\n"
        self._import("jan-mar.csv", rows)

        result = self._import("jan-mar-windows.csv", rows, newline="\r\n")

        self.assertEqual(_count(self.connection), 3)
        self.assertEqual((result["imported"], result["duplicates"]), (0, 3))

    def test_overlapping_period_imports_only_new_rows(self):
        self._import("jan-mar.csv", "2026-01-10,Pay,100\n2026-02-10,Pay,100\n2026-03-10,Pay,100\n")

        result = self._import(
            "feb-apr.csv", "2026-02-10,Pay,100\n2026-03-10,Pay,100\n2026-04-10,Pay,100\n"
        )

        self.assertEqual(_count(self.connection), 4)
        self.assertEqual((result["imported"], result["duplicates"]), (1, 2))

    def test_identical_transactions_on_one_day_are_kept_and_not_reimported(self):
        repeated = "2026-01-10,Coffee,-5\n2026-01-10,Coffee,-5\n"
        first = self._import("january.csv", repeated)
        self.assertEqual(first["imported"], 2)

        self._import("january-again.csv", "2026-01-09,Pay,100\n" + repeated)

        self.assertEqual(_count(self.connection), 3)

    def test_a_third_repeat_in_a_later_export_is_imported(self):
        self._import("first.csv", "2026-01-10,Coffee,-5\n")

        self._import("second.csv", "2026-01-10,Coffee,-5\n2026-01-10,Coffee,-5\n")

        self.assertEqual(_count(self.connection), 2)

    def test_printed_balance_separates_identical_purchases_across_partial_days(self):
        header = "Date,Description,Amount,Balance\n"
        morning = header + "2026-01-09,Pay,100,100\n2026-01-10,Coffee,-5,95\n"
        afternoon = header + "2026-01-10,Coffee,-5,90\n2026-01-11,Pay,100,190\n"
        import_csv_transactions(self.connection, self.account, "morning.csv", morning.encode())

        result = import_csv_transactions(
            self.connection, self.account, "afternoon.csv", afternoon.encode()
        )

        self.assertEqual((result["imported"], result["duplicates"]), (2, 0))
        self.assertEqual(_count(self.connection), 4)

    def test_printed_balance_still_matches_a_true_overlap(self):
        header = "Date,Description,Amount,Balance\n"
        rows = "2026-01-10,Coffee,-5,95\n2026-01-10,Coffee,-5,90\n"
        import_csv_transactions(self.connection, self.account, "a.csv", (header + rows).encode())

        result = import_csv_transactions(
            self.connection,
            self.account,
            "b.csv",
            (header + rows + "2026-01-11,Pay,100,190\n").encode(),
        )

        self.assertEqual((result["imported"], result["duplicates"]), (1, 2))

    def test_same_row_in_another_account_is_not_a_duplicate(self):
        other = create_account(
            self.connection, "Other", "non_registered", account_number="CSV-2", institution="Test"
        )
        self._import("mine.csv", "2026-01-10,Pay,100\n")

        theirs = self.HEADER + "2026-01-10,Pay,100\n2026-01-11,Other,1\n"
        import_csv_transactions(self.connection, other, "theirs.csv", theirs.encode())

        self.assertEqual(_count(self.connection), 3)


class QuestradeReimportTests(unittest.TestCase):
    ACCOUNT = {"number": "SYN-QT-1", "type": "TFSA"}
    ACTIVITY = {
        "transactionDate": "2026-09-01T12:00:00Z",
        "netAmount": 25.0,
        "type": "Dividend",
        "symbol": "SYN",
        "description": "Synthetic dividend",
    }

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.runtime = RuntimeConfig(Path(directory.name))
        with self.runtime.connect() as connection:
            ensure_domain_schema(connection)

    def _api(self, _authorization, path: str):
        if path == "/v1/accounts":
            return {"accounts": [self.ACCOUNT]}
        if "/activities?" in path and path not in self.served:
            self.served.add(path)
            activities = getattr(self, "activities", [self.ACTIVITY])
            return {"activities": activities} if not self.activity_sent else {"activities": []}
        return {}

    def _sync(self, login: str):
        self.served: set[str] = set()
        self.activity_sent = False

        def api(authorization, path):
            response = self._api(authorization, path)
            if response.get("activities"):
                self.activity_sent = True
            return response

        with self.runtime.connect() as connection:
            QuestradeAuthorizationRepository(connection).add_if_absent(
                login,
                access_token="unused",
                refresh_token="unused",
                api_server="https://api01.iq.questrade.com/",
            )
        return sync_questrade_connection(
            self.runtime.connect,
            login,
            api_getter=api,
            refresh_expiring=lambda _connection: None,
            refresh_authorization=lambda _connection, _authorization: None,
        )

    def _transactions(self) -> int:
        with self.runtime.connect() as connection:
            return _count(connection)

    def test_same_login_resync_is_idempotent(self):
        self._sync("alex")
        self._sync("alex")

        self.assertEqual(self._transactions(), 1)

    def test_same_day_activities_with_different_timestamps_are_both_kept(self):
        later = {**self.ACTIVITY, "transactionDate": "2026-09-01T15:30:00Z"}
        self.activities = [self.ACTIVITY, later]

        self._sync("alex")
        self._sync("alex")

        self.assertEqual(self._transactions(), 2)

    def test_renamed_login_does_not_duplicate_account_activity(self):
        self._sync("alex")

        self._sync("alex-renamed")

        self.assertEqual(self._transactions(), 1)


if __name__ == "__main__":
    unittest.main()
