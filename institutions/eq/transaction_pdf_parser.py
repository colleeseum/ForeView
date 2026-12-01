# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import json

from pdfplumber.utils.exceptions import PdfminerException

from domain.money import to_cents
from ingestion.parsing.import_source import ImportSource
from ingestion.parsing.parse_context import ParseContext
from ingestion.parsing.parsed_transaction import ParsedTransaction
from ingestion.parsing.parsed_transaction_document import ParsedTransactionDocument
from ingestion.parsing.parser_identity import ParserIdentity
from ingestion.pdf_document import open_pdf, pdf_page_texts
from institutions.eq.parser import parse_eq_statement_rows
from institutions.eq.raw_sources import EQ_PDF


class EqTransactionPdfParser:
    """Parse the EQ fallback layout for an explicitly selected existing account."""

    identity = ParserIdentity("eq.transactions.pdf", "2026.12.01.1")

    def parse(
        self, source: ImportSource, *, context: ParseContext
    ) -> ParsedTransactionDocument | None:
        try:
            pages = pdf_page_texts(open_pdf, source.content)
        except PdfminerException as error:
            raise ValueError("Could not read the statement PDF") from error
        statement = parse_eq_statement_rows(pages, source.filename)
        if statement is None:
            return None
        statement_account, rows = statement
        return ParsedTransactionDocument(
            source=source,
            parser=self.identity,
            rows=tuple(
                ParsedTransaction(
                    row_number=index,
                    transaction_date=row.transaction_date,
                    amount_cents=to_cents(row.amount_text),
                    raw_data=json.dumps({"source": EQ_PDF, **row.legacy_fields()}, sort_keys=True),
                    description=row.description,
                    source_balance_cents=to_cents(row.balance_text),
                )
                for index, row in enumerate(rows, start=1)
            ),
            account_number=statement_account or None,
            allow_missing_selected_account_number=True,
        )
