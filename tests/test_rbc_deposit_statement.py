# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

import sqlite3
from contextlib import closing
from io import BytesIO

import pytest
from reportlab.pdfgen.canvas import Canvas

from domain.deposit_statement_summary import DepositStatementSummary
from domain.statement_balance_comparison import StatementBalanceComparison
from ingestion.parsing.import_source import ImportSource
from institution_support.document_detection import detect_importer
from institutions.rbc.deposit_statement_parser import RbcDepositStatementParser
from institutions.rbc.document_importers import import_rbc_statement_pdf
from repositories.statement_reconciliation_repository import StatementReconciliationRepository
from repositories.transaction_repository import TransactionRepository
from services.transactions.reconciliation_checkpoint_service import ReconciliationCheckpointService
from tests.support import create_account, ensure_domain_schema

ENGLISH_LINES = (
    "Personal Deposit Account",
    "For Aug 14, 2026 - September 14, 2026",
    "Transit Number: 00123 Account Number: 0045678",
    "Account Summary",
    "Opening Balance $90,071,992,547,409.93",
    "Total deposits Total withdrawals + $0.01 - $0.00",
    "Closing Balance $90,071,992,547,409.94",
)
FRENCH_LINES = (
    "Compte de dépôt de particulier | 14 août 2026 - 14 sept. 2026",
    "Sommaire du compte",
    "Numéro de transit : 00123 Numéro de compte : 0045678",
    "Solde d’ouverture 90 071 992 547 409,93 $",
    "Solde de clôture 90 071 992 547 409,94 $",
)


def statement(lines):
    output = BytesIO()
    pdf = Canvas(output)
    for index, line in enumerate(("Synthetic statement", *lines)):
        pdf.drawString(36, 756 - 15 * index, line)
    pdf.save()
    return ImportSource("synthetic.pdf", output.getvalue())


@pytest.mark.parametrize(
    "lines,deposits,withdrawals",
    [(ENGLISH_LINES, 1, 0), (FRENCH_LINES, None, None)],
)
def test_parses_supported_pdf_layouts_with_exact_amounts(lines, deposits, withdrawals):
    source = statement(lines)
    detected = detect_importer(source.content)
    assert detected is not None and detected.spec.name == "RBC deposit statement"
    parser = RbcDepositStatementParser()
    parsed = parser.parse(source)
    assert parsed.source is source and parsed.parser == parser.identity
    assert parsed == parser.parse(source)
    assert parsed.summary == DepositStatementSummary(
        "00123-0045678",
        "2026-08-14",
        "2026-09-14",
        9_007_199_254_740_993,
        9_007_199_254_740_994,
        deposits,
        withdrawals,
    )


@pytest.mark.parametrize(
    "source,message",
    [
        (ImportSource("broken.pdf", b"broken"), "Could not read the RBC statement PDF"),
        (statement(("Other statement",)), "does not look like"),
        (statement(ENGLISH_LINES[:-1]), "Could not read the RBC statement summary"),
        (
            statement((*ENGLISH_LINES[:1], "For July 1, 2026 - June 1, 2026", *ENGLISH_LINES[2:])),
            "period ends before it starts",
        ),
        (
            statement((FRENCH_LINES[0].replace("sept.", "invalid"), *FRENCH_LINES[1:])),
            "Unsupported RBC statement date",
        ),
        (
            statement((*ENGLISH_LINES[:1], "For Aug 32, 2026 - Sep 14, 2026", *ENGLISH_LINES[2:])),
            "Unsupported RBC statement date",
        ),
    ],
)
def test_rejects_invalid_statement_evidence(source, message):
    with pytest.raises(ValueError, match=message):
        RbcDepositStatementParser().parse(source)


@pytest.mark.parametrize(
    "net_change,count,difference,status",
    [
        (0, 0, -1, "no_matching_transactions"),
        (0, 2, -1, "reconciled"),
        (1, 1, 0, "reconciled"),
        (2, 1, 1, "reconciled"),
        (3, 1, 2, "difference"),
        (-1, 1, -2, "difference"),
    ],
)
def test_statement_comparison_keeps_one_cent_tolerance(net_change, count, difference, status):
    summary = DepositStatementSummary(
        "00123-0045678",
        "2026-08-14",
        "2026-09-14",
        9_007_199_254_740_993,
        9_007_199_254_740_994,
    )
    assert StatementBalanceComparison.compare(summary, net_change, count) == (
        StatementBalanceComparison(count, net_change, difference, status)
    )


def test_import_and_cross_account_repeat_keep_exact_stored_snapshot():
    source = statement(
        line.replace("409.93", "409.92").replace("409.94", "409.93") for line in ENGLISH_LINES
    )
    with closing(sqlite3.connect(":memory:")) as connection, connection:
        ensure_domain_schema(connection)
        account = create_account(
            connection, "Synthetic RBC", "non_registered", account_number="00123-0045678"
        )
        other = create_account(
            connection, "Other synthetic", "non_registered", account_number="00000-0000000"
        )
        transactions = TransactionRepository(connection)
        transactions.create(account, "2026-08-13", "1.00")
        transactions.create(account, "2026-08-14", "0.01")
        transactions.create(account, "2026-09-14", "0.02")
        transactions.create(account, "2026-09-15", "1.00")
        with pytest.raises(ValueError, match="belongs to a different account"):
            import_rbc_statement_pdf(connection, other, source.filename, source.content)
        result = import_rbc_statement_pdf(connection, account, source.filename, source.content)
        assert result["reconciliation_status"] == "difference"
        assert result["difference"] == 0.02 and result["csv_transaction_count"] == 2
        reconciliations = StatementReconciliationRepository(connection)
        [stored] = reconciliations.list_for_account(account)
        assert stored.opening_balance_cents == 9_007_199_254_740_992
        assert stored.closing_balance_cents == 9_007_199_254_740_993
        assert stored.csv_net_change_cents == 3 and stored.difference_cents == 2
        assert stored.statement_deposits == 0.01 and stored.statement_withdrawals == 0
        assert stored.csv_net_change == 0.03 and stored.difference == 0.02
        assert ReconciliationCheckpointService(connection).active(account) == []

        repeated = import_rbc_statement_pdf(connection, other, "renamed.pdf", source.content)
        assert repeated["status"] == "already_reconciled" and repeated["duplicates"] == 2
        assert (
            import_rbc_statement_pdf(connection, other, "renamed.pdf", source.content) == repeated
        )
        assert reconciliations.list_for_account(account) == [stored]
        assert reconciliations.list_for_account(other) == []
        assert connection.execute(
            "SELECT account_id, amount_cents, source_address FROM balance_snapshots ORDER BY id"
        ).fetchall() == [
            (account, 9_007_199_254_740_993, "synthetic.pdf"),
            (account, 9_007_199_254_740_993, "renamed.pdf"),
        ]
