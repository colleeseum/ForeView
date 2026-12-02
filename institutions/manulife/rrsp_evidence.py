# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

import json
from dataclasses import dataclass, field

from domain.account import Account
from domain.money import from_cents, optional_decimal_from_cents
from ingestion.parsing.import_source import ImportSource
from ingestion.parsing.parsed_transaction import ParsedTransaction
from ingestion.parsing.parser_identity import ParserIdentity
from ingestion.statement_import import account_digits


@dataclass(frozen=True, slots=True)
class ManulifeHolding:
    valuation_date: str
    asset_class: str
    fund_code: str
    fund_name: str = field(repr=False)
    units: str
    unit_price: str
    market_value_cents: int
    allocation_pct: str
    source_text: str = field(repr=False)

    def legacy_values(self) -> dict[str, object]:
        return {
            "valuation_date": self.valuation_date,
            "asset_class": self.asset_class,
            "fund_code": self.fund_code,
            "fund_name": self.fund_name,
            "units": float(self.units),
            "unit_price": float(self.unit_price),
            "market_value": float(from_cents(self.market_value_cents)),
            "allocation_pct": float(self.allocation_pct),
        }


@dataclass(frozen=True, slots=True)
class ManulifeStatementDetails:
    account_number: str = field(repr=False)
    statement_start: str
    statement_end: str
    opening_value_cents: int
    closing_value_cents: int


@dataclass(frozen=True, slots=True)
class ManulifeRrspEvidence(ManulifeStatementDetails):
    # Activity and its running subtotals come from the statement's summary.
    rows: tuple[ParsedTransaction, ...] = field(repr=False)
    holdings: tuple[ManulifeHolding, ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class ParsedManulifeRrsp:
    source: ImportSource = field(repr=False)
    identity: ParserIdentity
    evidence: ManulifeRrspEvidence = field(repr=False)


def _activity_fields(row: ParsedTransaction) -> dict[str, object]:
    return {
        "date": row.transaction_date,
        "description": row.description,
        "category": row.category,
        "transaction_type": row.transaction_type,
    }


def legacy_activity_row(row: ParsedTransaction) -> dict[str, object]:
    subtotal = optional_decimal_from_cents(row.source_balance_cents)
    return {
        **_activity_fields(row),
        "amount": float(from_cents(row.amount_cents)),
        "balance": float(subtotal) if subtotal is not None else None,
    }


def retained_activity_row(row: ParsedTransaction) -> dict[str, object]:
    """Retain the statement's subtotal provenance and exact decimal amount."""
    return {
        **_activity_fields(row),
        **json.loads(row.raw_data),
        "amount": str(from_cents(row.amount_cents)),
    }


def validate_manulife_account(
    account: Account | None, evidence: ManulifeStatementDetails, filename: str
) -> None:
    if account is None:
        raise ValueError("Account not found")
    if account_digits(account.account_number) != account_digits(evidence.account_number):
        raise ValueError(f"{filename} belongs to a different account")
