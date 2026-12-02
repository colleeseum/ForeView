# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field
from typing import Literal

from domain.account import Account
from domain.gic_terms import GicTerms
from domain.money import from_cents, optional_decimal_from_cents
from ingestion.parsing.import_source import ImportSource
from ingestion.parsing.parsed_transaction import ParsedTransaction
from ingestion.parsing.parser_identity import ParserIdentity
from ingestion.statement_import import account_digits


def legacy_dollars(cents: int | None) -> float | None:
    return float(from_cents(cents)) if cents is not None else None


@dataclass(frozen=True, slots=True)
class RbcTfsaGicEvidence:
    certificate: str = field(repr=False)
    start_date: str
    principal_cents: int
    interest_rate: float
    value_at_statement_cents: int | None
    maturity_date: str
    maturity_value_cents: int | None
    redeemable: bool

    @property
    def name(self) -> str:
        return f"RBC CPG {self.certificate}"

    def account_number(self, parent_id: int) -> str:
        return f"gic:{parent_id}:{self.certificate}"

    def terms(self, parent_id: int) -> GicTerms:
        return GicTerms(
            account_number=self.account_number(parent_id),
            interest_rate=self.interest_rate,
            start_date=self.start_date,
            maturity_date=self.maturity_date,
            maturity_value=optional_decimal_from_cents(self.maturity_value_cents),
            principal=from_cents(self.principal_cents),
            redeemable=self.redeemable,
        )


@dataclass(frozen=True, slots=True)
class RbcTfsaSavingsEvent:
    transaction: ParsedTransaction = field(repr=False)
    printed_balance_cents: int
    raw_line: str = field(repr=False)

    def legacy_row(self) -> dict[str, object]:
        return {
            "date": self.transaction.transaction_date,
            "description": self.transaction.description,
            "amount": legacy_dollars(self.transaction.amount_cents),
            "balance": legacy_dollars(self.printed_balance_cents),
        }


@dataclass(frozen=True, slots=True)
class RbcTfsaEvidence:
    account_number: str = field(repr=False)
    document_type: Literal["statement", "maturity_notice"]
    statement_start: str | None
    statement_end: str | None
    opening_value_cents: int | None
    closing_value_cents: int | None
    savings_closing_cents: int | None
    savings: tuple[RbcTfsaSavingsEvent, ...] = field(repr=False)
    gics: tuple[RbcTfsaGicEvidence, ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class ParsedRbcTfsaDocument:
    source: ImportSource = field(repr=False)
    identity: ParserIdentity
    evidence: RbcTfsaEvidence = field(repr=False)


def validate_tfsa_account(account: Account, document: ParsedRbcTfsaDocument) -> None:
    if account_digits(document.evidence.account_number) != account_digits(account.account_number):
        raise ValueError(f"{document.source.filename} belongs to a different account")
