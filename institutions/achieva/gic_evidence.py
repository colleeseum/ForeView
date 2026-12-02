# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field

from domain.money import optional_decimal_from_cents
from ingestion.parsing.import_source import ImportSource
from ingestion.parsing.parsed_transaction import ParsedTransaction
from ingestion.parsing.parser_identity import ParserIdentity


@dataclass(frozen=True, slots=True)
class AchievaGicDetails:
    name: str = field(repr=False)
    closing_value_cents: int
    statement_date: str
    principal_cents: int | None
    start_date: str


@dataclass(frozen=True, slots=True)
class AchievaGicEvidence(AchievaGicDetails):
    rows: tuple[ParsedTransaction, ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class ParsedAchievaGic:
    source: ImportSource = field(repr=False)
    identity: ParserIdentity
    evidence: AchievaGicEvidence = field(repr=False)


def legacy_dollars(cents: int | None) -> float | None:
    amount = optional_decimal_from_cents(cents)
    return float(amount) if amount is not None else None


def legacy_activity_row(row: ParsedTransaction) -> dict[str, object]:
    return {
        "date": row.transaction_date,
        "amount": legacy_dollars(row.amount_cents),
        "balance": legacy_dollars(row.source_balance_cents),
        "description": row.description,
        "category": row.category,
        "transaction_type": row.transaction_type,
    }
