# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field

from domain.deposit_statement_summary import DepositStatementSummary
from ingestion.parsing.import_source import ImportSource
from ingestion.parsing.parser_identity import ParserIdentity


@dataclass(frozen=True, slots=True)
class ParsedDepositStatement:
    """Request-local evidence for a deposit statement that reconciles ledger activity."""

    source: ImportSource = field(repr=False)
    parser: ParserIdentity
    summary: DepositStatementSummary = field(repr=False)
    snapshot_source: str
