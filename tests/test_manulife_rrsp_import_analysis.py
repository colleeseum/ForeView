# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import replace

import pytest

from devtools.synthetic.synthetic_documents import create_synthetic_manulife_statement
from ingestion.parsing.import_source import ImportSource
from ingestion.pdf_document import open_pdf
from ingestion.reconciled_period_change import ReconciledPeriodChange
from institutions.manulife import ManulifeImportService
from institutions.manulife.document_importers import import_manulife_rrsp_pdf
from institutions.manulife.parser import (
    ManulifeRrspParser,
    parse_rrsp_evidence,
    parse_rrsp_statement,
)
from institutions.manulife.raw_sources import MANULIFE_RRSP_PDF
from institutions.manulife.rrsp_import_analysis import ManulifeRrspAnalysis
from repositories.balance_snapshot_repository import BalanceSnapshotRepository
from repositories.import_batch_repository import ImportBatchRepository
from repositories.investment_holding_repository import InvestmentHoldingRepository
from repositories.manulife_analysis_repository import ManulifeAnalysisRepository
from repositories.raw_transaction_repository import RawTransactionRepository
from repositories.reconciliation_checkpoint_repository import ReconciliationCheckpointRepository
from repositories.transaction_repository import TransactionRepository
from services.transactions.transaction_service import TransactionService
from tests.support import create_account, ensure_domain_schema


@contextmanager
def independent_connection(database):
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        yield connection


@pytest.fixture
def manulife_model(tmp_path):
    database = tmp_path / "manulife.sqlite3"
    pdf = create_synthetic_manulife_statement(tmp_path / "statement.pdf")
    document = ManulifeRrspParser().parse(ImportSource(pdf.name, pdf.read_bytes()))
    with independent_connection(database) as connection:
        ensure_domain_schema(connection)
        account = create_account(
            connection,
            "Synthetic RRSP",
            "rrsp",
            account_number="999-000-111",
            institution="Manulife",
        )
        other = create_account(connection, "Other RRSP", "rrsp", account_number="000123")
    return database, account, other, document


def preview(database, account, *documents):
    return ManulifeRrspAnalysis(ManulifeAnalysisRepository(database)).analyse(account, documents)


def apply(connection, account, document, **options):
    return import_manulife_rrsp_pdf(
        connection, account, document.source.filename, document.source.content, **options
    )


def test_ordered_statement_preview_matches_direct_import(manulife_model):
    database, account, _, document = manulife_model
    renamed = replace(document, source=replace(document.source, filename="renamed.pdf"))
    fresh = ManulifeRrspParser().parse(
        replace(document.source, content=document.source.content + b"\n")
    )
    day = document.evidence.statement_end
    with independent_connection(database) as connection:
        batch = ImportBatchRepository(connection).create(account, "prior.pdf", "synthetic-prior")
        raw = RawTransactionRepository(connection).add_if_new(
            batch.id, 1, "source-row", json.dumps({"source": MANULIFE_RRSP_PDF, "balance": 55000})
        )
        transactions = TransactionRepository(connection)
        transactions.create(
            account,
            day,
            5000,
            description="Different contribution memo",
            balance_after=55000,
            raw_transaction_id=raw.id,
            transaction_type="contribution",
        )
        transactions.create(
            account,
            day,
            -1000,
            description="Manulife withdrawals",
            balance_after=54000,
            transaction_type="transfer",
        )
        checkpoint = ReconciliationCheckpointRepository(connection).create(
            account,
            period_start=day,
            reconciled_through=day,
            closing_balance=54000,
            net_change=4000,
            transaction_count=2,
            source="manual",
        )
        before = tuple(connection.iterdump())
    first, again, refreshed, redownloaded = preview(
        database, account, document, document, renamed, fresh
    ).files
    assert [row.duplicate for row in first.rows] == [True, False, False, False]
    assert first.batch_row_count == again.batch_row_count == refreshed.batch_row_count == 3
    assert first.checkpoint_reviews == ((checkpoint.id, 500_000),)
    assert "statement_subtotals" in first.rows[1].row.raw_data
    assert [effect.amount_cents for effect in first.balance_snapshots] == [5_000_000, 6_000_000]
    [holding] = first.holdings
    assert holding.holding.fund_code == "1234"
    assert holding.holding.unit_price == "100.0000"
    assert holding.holding.units == "600.00000"
    assert holding.holding.market_value_cents == 6_000_000
    assert again.repeats_file_index == refreshed.repeats_file_index == 0
    assert again.holdings[0].replaces_position == (0, 0)
    assert refreshed.holdings[0].source_filename == "renamed.pdf"
    assert refreshed.holdings[0].replaces_position is None
    assert not refreshed.balance_snapshots
    assert all(row.duplicate for row in redownloaded.rows)
    assert [effect.replaces_file_index for effect in redownloaded.balance_snapshots] == [0, 0]
    assert redownloaded.holdings[0].replaces_position == (1, 0)

    with independent_connection(database) as connection:
        assert tuple(connection.iterdump()) == before
        with pytest.raises(ReconciledPeriodChange):
            apply(connection, account, document)
        assert tuple(connection.iterdump()) == before
        for source, effect in zip(
            (document, document, renamed, fresh),
            (first, again, refreshed, redownloaded),
            strict=True,
        ):
            result = apply(connection, account, source, allow_reconciled=True)
            count = (
                result["duplicates"]
                if effect.repeats_file_index is not None
                else result["imported"]
            )
            assert count == effect.batch_row_count
        holdings = InvestmentHoldingRepository(connection).list_for_account(account)
        assert {position.source_filename for position in holdings} == {
            document.source.filename,
            renamed.source.filename,
        }
        balances = BalanceSnapshotRepository(connection).evidence_for_account(account)
        assert [balance.amount_cents for balance in balances] == [5_000_000, 6_000_000]
        assert (
            ReconciliationCheckpointRepository(connection).get(checkpoint.id).difference_cents
            == 500_000
        )


def test_stored_repeat_targets_original_account_and_fingerprints_its_holdings(manulife_model):
    database, account, selected, document = manulife_model
    day = document.evidence.statement_end
    renamed = replace(document, source=replace(document.source, filename="refresh.pdf"))
    with independent_connection(database) as connection:
        apply(connection, account, document)
    initial = preview(database, selected, renamed)
    with independent_connection(database) as connection:
        repo = InvestmentHoldingRepository(connection)
        before = repo.upsert(
            account,
            day,
            "Balanced",
            "1234",
            "Synthetic edited holding",
            1,
            1,
            1,
            100,
            renamed.source.filename,
        )
        repo.upsert(
            selected,
            day,
            "Balanced",
            "1234",
            "Different account",
            1,
            1,
            200,
            100,
            renamed.source.filename,
        )
        BalanceSnapshotRepository(connection).add(selected, day, 100)
        selected_row = TransactionRepository(connection).create(selected, day, 1)
        balance_count = len(BalanceSnapshotRepository(connection).evidence_for_account(account))
    refreshed = preview(database, selected, renamed)
    assert refreshed.state_fingerprint != initial.state_fingerprint
    [effect] = refreshed.files
    assert effect.account_id == account and effect.existing_batch.account_id == account
    assert effect.selected_balance_updates.account_id == selected
    assert effect.selected_balance_updates.updates == ((selected_row.id, 10_000),)
    assert effect.holdings[0].replaces_holding_id == before.id
    assert effect.balance_snapshots == () and effect.rows == ()
    with independent_connection(database) as connection:
        assert apply(connection, selected, renamed)["status"] == "already_imported"
        assert TransactionService(connection).recalculate_balances(selected) == 1
        assert TransactionRepository(connection).get(selected_row.id).balance_after == 100
        repo = InvestmentHoldingRepository(connection)
        [actual] = repo.evidence_for_scope(account, day, renamed.source.filename)
        assert actual.market_value_cents == effect.holdings[0].holding.market_value_cents
        [untouched] = repo.evidence_for_scope(selected, day, renamed.source.filename)
        assert untouched.market_value_cents == 20_000
        assert (
            len(BalanceSnapshotRepository(connection).evidence_for_account(account))
            == balance_count
        )


def test_repeat_without_link_and_invalid_new_selection(manulife_model):
    database, account, unmatched, document = manulife_model
    with pytest.raises(ValueError, match="belongs to a different account"):
        preview(database, unmatched, document)
    with pytest.raises(ValueError, match="Account not found"):
        preview(database, 9999, document)
    with pytest.raises(ValueError, match="Select at least one"):
        preview(database, account)
    with independent_connection(database) as connection:
        batch = ImportBatchRepository(connection).create(
            None, document.source.filename, document.source.content_hash, 7
        )
    [effect] = preview(database, 9999, document).files
    assert effect.existing_batch == batch
    assert effect.batch_row_count == 7
    assert effect.holdings == () and effect.selected_balance_updates is None
    with independent_connection(database) as connection:
        assert apply(connection, 9999, document)["duplicates"] == 7


def test_holding_read_preserves_one_committed_snapshot(manulife_model, monkeypatch):
    database, account, selected, document = manulife_model
    with independent_connection(database) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        apply(connection, account, document)
    initial = preview(database, selected, document)
    original = InvestmentHoldingRepository.evidence_for_scope

    def read_after_write(repository, account_id, day):
        with independent_connection(database) as connection:
            InvestmentHoldingRepository(connection).upsert(
                account_id,
                day,
                "Balanced",
                "1234",
                "Synthetic updated fund",
                1,
                1,
                1,
                100,
                document.source.filename,
            )
        return original(repository, account_id, day)

    with monkeypatch.context() as patch:
        patch.setattr(InvestmentHoldingRepository, "evidence_for_scope", read_after_write)
        assert preview(database, selected, document) == initial
    assert preview(database, selected, document).state_fingerprint != initial.state_fingerprint


def test_exact_statement_totals_and_holding_values_round_trip(manulife_model, monkeypatch):
    database, account, _, template = manulife_model
    page = """Annual report:
Manulife Financial Personal Plan
Your customer number: 999000111
January 1, 2025 to December 31, 2025
Personal Registered Savings Plan (RRSP)
What happened in your plan this period
Opening value $90,071,992,547,409.92
Plus money that went in $0.01
Value on December 31, 2025 $90,071,992,547,409.93
Your plan assets are not locked in.
Details of your investments
Balanced
1234 MLSynthetic Balanced Fund 0.12345 $100.2345 $90,071,992,547,409.93 100.00%
Your current investment instructions
"""
    evidence = parse_rrsp_evidence((page,), template.source.filename)
    document = replace(template, evidence=evidence)
    precise = 9_007_199_254_740_993
    [effect] = preview(database, account, document).files
    assert effect.rows[0].row.amount_cents == 1
    assert effect.rows[0].row.source_balance_cents == precise
    assert effect.holdings[0].holding.market_value_cents == precise
    monkeypatch.setattr(
        "institutions.manulife.import_service.parse_rrsp_evidence", lambda pages, name: evidence
    )
    with independent_connection(database) as connection:
        assert apply(connection, account, document)["imported"] == 1
        assert connection.execute("SELECT balance_after_cents FROM transactions").fetchone() == (
            precise,
        )
        raw = json.loads(connection.execute("SELECT raw_data FROM raw_transactions").fetchone()[0])
        assert raw["amount"] == "0.01"
        assert raw["balance"] == "90071992547409.93"
        assert raw["summary_label"] == "Plus money that went in"
        [position] = InvestmentHoldingRepository(connection).evidence_for_scope(
            account, evidence.statement_end, document.source.filename
        )
        assert position.market_value_cents == precise
        assert (position.units, position.unit_price) == (0.12345, 100.2345)
        daily = BalanceSnapshotRepository(connection).evidence_for_account(account)
        assert [balance.amount_cents for balance in daily] == [precise - 1, precise]


def test_exported_manulife_service_keeps_injected_parser_and_opener(manulife_model):
    database, account, _, document = manulife_model
    calls = []

    def parse(pages, filename):
        calls.append(filename)
        parsed = parse_rrsp_statement(pages, filename)
        for row in parsed["rows"]:
            row["custom_evidence"] = "synthetic"
        return parsed

    with independent_connection(database) as connection:
        writer = ManulifeImportService(connection, parser=parse, pdf_opener=open_pdf)
        assert (
            writer.import_rrsp(account, document.source.filename, document.source.content)[
                "imported"
            ]
            == 4
        )
        assert writer.import_rrsp(account, "repeat.pdf", document.source.content)["duplicates"] == 4
        assert calls == [document.source.filename, "repeat.pdf"]
        raw = json.loads(
            connection.execute("SELECT raw_data FROM raw_transactions LIMIT 1").fetchone()[0]
        )
        assert raw["custom_evidence"] == "synthetic"
        assert len(InvestmentHoldingRepository(connection).list_for_account(account)) == 2


@pytest.mark.parametrize(
    ("contributions", "label"),
    [
        ("Plus money that went in $50.00", "Plus money that went in"),
        (
            "Plus contributions for:\nJan1,2025toJun30,2025 $20.00 $20.00\n"
            "Jul1,2025toDec31,2025 $30.00 $30.00",
            "Plus contributions for",
        ),
    ],
)
def test_contribution_evidence_retains_statement_layout_label(contributions, label):
    page = f"""Manulife Financial Personal Plan
Your customer number: 999000111
January 1, 2025 to December 31, 2025
Personal Registered Savings Plan (RRSP)
What happened in your plan this period
Opening value $100.00
{contributions}
Plus savings bonus $0.00
Value on December 31, 2025 $150.00
Your plan assets are not locked in.
"""
    evidence = parse_rrsp_evidence((page,), "synthetic.pdf")
    [contribution] = evidence.rows
    assert contribution.amount_cents == 5000
    assert contribution.source_balance_cents == 15000
    assert json.loads(contribution.raw_data)["summary_label"] == label


def test_fingerprint_tracks_unrelated_funds_at_the_affected_date(manulife_model):
    database, account, selected, document = manulife_model
    day = document.evidence.statement_end
    renamed = replace(document, source=replace(document.source, filename="renamed.pdf"))
    with independent_connection(database) as connection:
        apply(connection, account, document)
    initial = preview(database, selected, renamed)
    with independent_connection(database) as connection:
        repo = InvestmentHoldingRepository(connection)
        repo.upsert(account, day, "Balanced", "5678", "Other fund", 1, 1, 1, 100, "another.pdf")
    added = preview(database, selected, renamed)
    assert added.state_fingerprint != initial.state_fingerprint
    assert added.files == initial.files

    with independent_connection(database) as connection:
        holding = InvestmentHoldingRepository(connection).upsert(
            account, day, "Balanced", "5678", "Other fund", 1, 2, 2, 100, "another.pdf"
        )
    edited = preview(database, selected, renamed)
    assert edited.state_fingerprint != added.state_fingerprint

    with independent_connection(database) as connection:
        connection.execute("DELETE FROM investment_holdings WHERE id = ?", (holding.id,))
        InvestmentHoldingRepository(connection).upsert(
            account, "2026-06-30", "Balanced", "5678", "Other date", 1, 2, 2, 100, "another.pdf"
        )
    assert preview(database, selected, renamed) == initial
