# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Parser for Achieva GIC transaction-history PDFs."""

import io
import json
import re
from collections.abc import Iterable
from datetime import datetime

import pdfplumber

from domain.money import to_cents
from ingestion.parsing.import_source import ImportSource
from ingestion.parsing.parsed_transaction import ParsedTransaction
from ingestion.parsing.parser_identity import ParserIdentity
from ingestion.pdf_document import read_pdf_page_texts
from institutions.achieva.gic_evidence import (
    AchievaGicEvidence,
    ParsedAchievaGic,
    legacy_activity_row,
    legacy_dollars,
)
from institutions.achieva.raw_sources import ACHIEVA_GIC_PDF


class AchievaGicParser:
    """Parse Achieva holdings and printed transaction rows without database access."""

    identity = ParserIdentity("achieva.gic.pdf", "2026.12.01.1")

    def parse(self, source: ImportSource) -> ParsedAchievaGic:
        pages = read_pdf_page_texts(
            source.content, error_message="Could not read the Achieva GIC PDF"
        )
        return ParsedAchievaGic(
            source, self.identity, parse_achieva_evidence(pages, source.filename)
        )


def _cents(text: str) -> int:
    return to_cents(text.replace(",", ""))


def parse_achieva_evidence(page_texts: Iterable[str], filename: str) -> AchievaGicEvidence:
    text = "\n".join(page_texts).replace("\xa0", " ")
    if "Transactions" not in text or "System Generated Entry" not in text:
        raise ValueError(f"{filename} does not look like an Achieva GIC statement")
    title_match = re.search(r"Transactions\s*\n([^\n]+)\s*\n\$([\d,]+\.\d{2})", text)
    if not title_match:
        raise ValueError(f"Could not read the Achieva GIC title in {filename}")
    date_line = re.compile(
        r"^(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),\s+([A-Z][a-z]{2})\s+(\d{1,2}),\s+(\d{4})$", re.MULTILINE
    )
    blocks = list(date_line.finditer(text, re.MULTILINE))
    rows: list[ParsedTransaction] = []
    for index, match in enumerate(blocks):
        block = text[
            match.end() : blocks[index + 1].start() if index + 1 < len(blocks) else len(text)
        ]
        amounts = re.findall(r"\$([\d,]+\.\d{2})", block)
        if len(amounts) < 2:
            continue
        description = " ".join(line.strip() for line in block.splitlines() if line.strip())
        if "interest" in description.lower():
            transaction_type, category, clean_description = "interest", "Interest", "GIC interest"
        elif "Tax Sheltered TFSA Transfer" in description:
            transaction_type, category, clean_description = (
                "transfer",
                "Transfer",
                "TFSA transfer into GIC",
            )
        else:
            continue
        transaction_date = (
            datetime.strptime(f"{match.group(1)} {match.group(2)} {match.group(3)}", "%b %d %Y")
            .date()
            .isoformat()
        )
        balance = _cents(amounts[1])
        rows.append(
            ParsedTransaction(
                row_number=len(rows) + 1,
                transaction_date=transaction_date,
                amount_cents=_cents(amounts[0]),
                source_balance_cents=balance,
                description=clean_description,
                category=category,
                transaction_type=transaction_type,
                raw_data=json.dumps(
                    {
                        "source": ACHIEVA_GIC_PDF,
                        "source_block": match.group(0) + block,
                        "balance": amounts[1],
                    }
                ),
            )
        )
    if not rows:
        raise ValueError(f"No Achieva GIC transactions found in {filename}")
    return AchievaGicEvidence(
        name=title_match.group(1).strip(),
        closing_value_cents=_cents(title_match.group(2)),
        statement_date=max(row.transaction_date for row in rows),
        principal_cents=next(
            (row.amount_cents for row in rows if row.transaction_type == "transfer"), None
        ),
        start_date=min(row.transaction_date for row in rows),
        rows=tuple(rows),
    )


def parse_achieva_gic_pdf(
    page_texts: Iterable[str], filename: str = "statement.pdf"
) -> dict[str, object]:
    """Preserve the original parser's numeric dollar result for callers."""
    evidence = parse_achieva_evidence(page_texts, filename)
    return {
        "name": evidence.name,
        "closing_value": legacy_dollars(evidence.closing_value_cents),
        "rows": [legacy_activity_row(row) for row in evidence.rows],
        "statement_date": evidence.statement_date,
        "principal": legacy_dollars(evidence.principal_cents),
        "start_date": evidence.start_date,
    }


def is_achieva_gic_pdf(content: bytes) -> bool:
    try:
        with pdfplumber.open(io.BytesIO(content)) as pdf:
            text = "\n".join(page.extract_text() or "" for page in pdf.pages[:1])
        return "Transactions" in text and "System Generated Entry" in text and "TFSA GIC" in text
    except Exception:
        return False
