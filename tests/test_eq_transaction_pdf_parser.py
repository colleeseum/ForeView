# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

import json
import sqlite3
from contextlib import closing
from io import BytesIO

import pytest
from reportlab.pdfgen.canvas import Canvas

from ingestion.parsing.import_source import ImportSource
from ingestion.parsing.parse_context import ParseContext
from institutions.eq.transaction_pdf_parser import EqTransactionPdfParser
from repositories.transaction_analysis_repository import TransactionAnalysisRepository
from services.imports.transaction_analysis_service import TransactionAnalysisService
from tests.support import create_account, ensure_domain_schema


def statement(*pages):
    buffer = BytesIO()
    pdf = Canvas(buffer)
    for page in pages:
        for line, text in enumerate(page):
            pdf.drawString(35, 760 - 15 * line, text)
        pdf.showPage()
    pdf.save()
    return ImportSource("synthetic.pdf", buffer.getvalue())


def test_eq_parser_preserves_exact_money_and_page_evidence():
    source = statement(
        ["January 2026 Statement", "Saving Account # 999-888-777"],
        ["Jan 12 Épicerie - $90,071,992,547,409.93 $0.00"],
    )
    parser = EqTransactionPdfParser()
    document = parser.parse(source, context=ParseContext())
    assert document is not None
    assert document.source is source and document.parser == parser.identity
    assert document.account_number == "999888777"
    [row] = document.rows
    assert row.row_number == 1 and row.transaction_date == "2026-01-12"
    assert row.description == "Épicerie"
    assert row.amount_cents == -9_007_199_254_740_993
    assert row.source_balance_cents == 0
    raw = json.loads(row.raw_data)
    assert (raw["source"], raw["page"], raw["line"]) == ("eq_pdf", 2, 1)
    assert raw["raw_line"] == "Jan 12 Épicerie - $90,071,992,547,409.93 $0.00"


@pytest.mark.parametrize(
    "lines,error",
    [
        (["January 2026 Statement"], "No transaction rows"),
        (["January 2026 Statement", "Jan 12 Deposit $1.00"], "Could not parse 1"),
        (["January 2026 Statement", "Jan 45 Deposit $1.00 $2.00"], "Could not parse 1"),
    ],
)
def test_eq_parser_rejects_recognized_malformed_statements(lines, error):
    with pytest.raises(ValueError, match=error):
        EqTransactionPdfParser().parse(statement(lines), context=ParseContext())


def test_valid_other_layout_and_unreadable_pdf_have_distinct_results():
    parser = EqTransactionPdfParser()
    assert parser.parse(statement(["Synthetic other layout"]), context=ParseContext()) is None
    with pytest.raises(ValueError, match="Could not read the statement PDF"):
        parser.parse(ImportSource("broken.pdf", b"not a PDF"), context=ParseContext())


@pytest.mark.parametrize(
    "selected_number,statement_number,can_match",
    [
        ("999-888-777", "999-888-777", True),
        ("unassigned", "999-888-777", True),
        ("999-888-777", None, True),
        ("999-888-778", "999-888-777", False),
    ],
)
def test_eq_checks_committed_selected_account_digits_when_available(
    tmp_path, selected_number, statement_number, can_match
):
    database = tmp_path / "synthetic.sqlite3"
    with closing(sqlite3.connect(database)) as writer, writer:
        ensure_domain_schema(writer)
        account = create_account(
            writer, "Synthetic", "non_registered", account_number=selected_number
        )
    lines = ["January 2026 Statement"]
    if statement_number is not None:
        lines.append(f"Saving Account # {statement_number}")
    lines.append("Jan 12 Deposit $1.00 $2.00")
    parsed = EqTransactionPdfParser().parse(
        statement(lines),
        context=ParseContext("EQ", "999-888-777"),
    )
    assert parsed is not None
    repository = TransactionAnalysisRepository(database)
    service = TransactionAnalysisService(repository)
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as reader:
        before = tuple(reader.iterdump())
        if can_match:
            [result] = service.analyse_selection(account, (parsed,)).files
            assert result.analysis.new_count == 1
        else:
            with pytest.raises(ValueError, match="does not match"):
                service.analyse_selection(account, (parsed,))
        assert tuple(reader.iterdump()) == before
