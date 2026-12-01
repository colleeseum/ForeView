# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Parse RBC Online Banking term deposit history for TFSA and RESP accounts."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from domain.money import from_cents, to_cents
from ingestion.parsing.import_source import ImportSource
from ingestion.parsing.parsed_transaction import ParsedTransaction
from ingestion.parsing.parser_identity import ParserIdentity
from ingestion.pdf_document import read_pdf_page_texts
from institutions.rbc.gic_history_evidence import RbcGicHistoryEvidence
from institutions.rbc.raw_sources import RBC_GIC_PDF, RBC_GIC_PDF_CASH

_ACTIVITY = re.compile(
    r"^(\d{1,2} [A-Z][a-z]{2} \d{4})\s+(.+?)\s+([\d,]+\.\d{2})(?:\s+([\d,]+\.\d{2}))?$"
)


@dataclass(frozen=True, slots=True)
class ParsedRbcGicHistory:
    """Original request-local PDF and immutable evidence from both sections."""

    source: ImportSource = field(repr=False)
    parser: ParserIdentity
    evidence: RbcGicHistoryEvidence = field(repr=False)


class RbcGicHistoryParser:
    """Read GIC history without a ledger or resolved destination accounts."""

    identity = ParserIdentity("rbc.gic-history.pdf", "2026.12.01.1")

    def parse(self, source: ImportSource) -> ParsedRbcGicHistory:
        pages = read_pdf_page_texts(source.content)
        return ParsedRbcGicHistory(source, self.identity, parse_gic_history(pages, source.filename))


def parse_gic_history(page_texts: Iterable[str], filename: str) -> RbcGicHistoryEvidence:
    text = "\n".join(page_texts).replace("\xa0", " ")
    account = re.search(r"Account Transaction History.*?(TFSA|RESP)\.\.\s*(\d+)", text, re.S)
    gic, separator, savings = text.partition("RBC Savings Deposit")
    if account is None or not separator:
        raise ValueError(f"{filename} does not look like an RBC GIC transaction history")
    title = re.search(r"\n([^\n]+#(\d+))\s*\nTotal\s*\nDate Description Value", gic)
    if title is None:
        raise ValueError(f"Could not read the RBC GIC section in {filename}")
    gic_rows, closing = _section_activity(gic, RBC_GIC_PDF)
    if closing is None or not gic_rows:
        raise ValueError(f"Could not read RBC GIC transactions in {filename}")
    savings_rows, _ = _section_activity(savings, RBC_GIC_PDF_CASH, row_offset=len(gic_rows))
    savings_balance = re.search(r"Closing Balance\s+([\d,]+\.\d{2})", savings)
    return RbcGicHistoryEvidence(
        account_type=account[1].lower(),
        account_number=account[2],
        certificate=title[2],
        gic_name=title[1].strip(),
        redeemable="redeemable" in title[1].lower(),
        statement_date=closing[0],
        closing_value_cents=closing[1],
        savings_closing_cents=_printed_cents(savings_balance[1]) if savings_balance else None,
        gic_rows=gic_rows,
        savings_rows=savings_rows,
    )


def _section_activity(
    section: str, source: str, *, row_offset: int = 0
) -> tuple[tuple[ParsedTransaction, ...], tuple[str, int] | None]:
    closing = None
    rows: list[ParsedTransaction] = []
    for line in section.splitlines():
        raw_line = line.strip()
        match = _ACTIVITY.fullmatch(raw_line)
        if match is None:
            continue
        description = match[2].strip()
        if description == "Opening Balance" or (
            source == RBC_GIC_PDF_CASH and description == "Closing Balance"
        ):
            continue
        day = datetime.strptime(match[1], "%d %b %Y").date().isoformat()
        amount = _printed_cents(match[3])
        balance = _printed_cents(match[4]) if match[4] is not None else None
        if description == "Closing Balance":
            closing = day, amount if balance is None else balance
            continue
        transfer = source == RBC_GIC_PDF and "Maturity Value Reinvested" in description
        rows.append(
            ParsedTransaction(
                row_number=row_offset + len(rows) + 1,
                transaction_date=day,
                amount_cents=amount,
                raw_data=json.dumps({"source": source, "raw_line": raw_line}, sort_keys=True),
                description=description,
                source_balance_cents=balance,
                category="Transfer" if transfer else "Interest",
                transaction_type="transfer" if transfer else "interest",
            )
        )
    return tuple(rows), closing


def _printed_cents(text: str) -> int:
    return to_cents(text.replace(",", ""))


def parse_gic_transaction_history(
    page_texts: Iterable[str], filename: str = "statement.pdf"
) -> dict[str, object]:
    """Provide the established dictionary and dollar values to the direct importer."""
    evidence = parse_gic_history(page_texts, filename)
    return {
        "account_type": evidence.account_type,
        "account_number": evidence.account_number,
        "certificate": evidence.certificate,
        "gic_name": evidence.gic_name,
        "redeemable": evidence.redeemable,
        "closing_value": _dollars(evidence.closing_value_cents),
        "statement_date": evidence.statement_date,
        "savings_closing": _dollars(evidence.savings_closing_cents),
        "rows": [legacy_activity_row(row) for row in evidence.gic_rows],
        "savings_rows": [legacy_activity_row(row) for row in evidence.savings_rows],
    }


def legacy_activity_row(row: ParsedTransaction) -> dict[str, object]:
    return {
        "date": row.transaction_date,
        "amount": _dollars(row.amount_cents),
        "balance": _dollars(row.source_balance_cents),
        "description": row.description,
        "category": row.category,
        "transaction_type": row.transaction_type,
    }


def _dollars(cents: int | None) -> float | None:
    return float(from_cents(cents)) if cents is not None else None
