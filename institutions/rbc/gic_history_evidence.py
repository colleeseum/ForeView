# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field

from ingestion.parsing.parsed_transaction import ParsedTransaction


@dataclass(frozen=True, slots=True)
class RbcGicHistoryEvidence:
    """Evidence for the term deposit and its associated savings account."""

    account_type: str
    account_number: str = field(repr=False)
    certificate: str = field(repr=False)
    gic_name: str = field(repr=False)
    redeemable: bool
    statement_date: str
    closing_value_cents: int
    savings_closing_cents: int | None
    gic_rows: tuple[ParsedTransaction, ...] = field(repr=False)
    savings_rows: tuple[ParsedTransaction, ...] = field(repr=False)
