# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from ingestion.parsing.import_source import ImportSource
from ingestion.parsing.parsed_deposit_statement import ParsedDepositStatement
from ingestion.parsing.parser_identity import ParserIdentity
from ingestion.pdf_document import read_pdf_page_texts
from institutions.rbc.parser import parse_deposit_summary
from institutions.rbc.raw_sources import RBC_DEPOSIT_SNAPSHOT_SOURCE


class RbcDepositStatementParser:
    """Read a recognized RBC deposit PDF without depending on a ledger."""

    identity = ParserIdentity("rbc.deposit.pdf", "2026.12.01.1")

    def parse(self, source: ImportSource) -> ParsedDepositStatement:
        pages = read_pdf_page_texts(
            source.content, error_message="Could not read the RBC statement PDF"
        )
        return ParsedDepositStatement(
            source,
            self.identity,
            parse_deposit_summary("\n".join(pages), source.filename),
            RBC_DEPOSIT_SNAPSHOT_SOURCE,
        )
