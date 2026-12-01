# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field

from domain.deposit_statement_summary import DepositStatementSummary
from ingestion.parsing.import_source import ImportSource
from ingestion.parsing.parser_identity import ParserIdentity
from ingestion.pdf_document import read_pdf_page_texts
from institutions.rbc.parser import parse_deposit_summary


@dataclass(frozen=True, slots=True)
class ParsedRbcDepositStatement:
    """Request-local original PDF and its reported statement summary."""

    source: ImportSource = field(repr=False)
    parser: ParserIdentity
    summary: DepositStatementSummary = field(repr=False)


class RbcDepositStatementParser:
    """Read a recognized RBC deposit PDF without depending on a ledger."""

    identity = ParserIdentity("rbc.deposit.pdf", "2026.12.01.1")

    def parse(self, source: ImportSource) -> ParsedRbcDepositStatement:
        pages = read_pdf_page_texts(
            source.content, error_message="Could not read the RBC statement PDF"
        )
        return ParsedRbcDepositStatement(
            source, self.identity, parse_deposit_summary("\n".join(pages), source.filename)
        )
