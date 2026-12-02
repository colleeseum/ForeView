# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

import json
import re
from collections.abc import Iterable
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from domain.money import to_cents
from ingestion.parsing.import_source import ImportSource
from ingestion.parsing.parsed_transaction import ParsedTransaction
from ingestion.parsing.parser_identity import ParserIdentity
from ingestion.pdf_document import read_pdf_page_texts
from institutions.rbc.raw_sources import RBC_TFSA_PDF
from institutions.rbc.tfsa_evidence import (
    ParsedRbcTfsaDocument,
    RbcTfsaEvidence,
    RbcTfsaGicEvidence,
    RbcTfsaSavingsEvent,
)


class RbcTfsaParser:
    """Parse RBC TFSA investment documents into immutable, cent-exact evidence."""

    identity = ParserIdentity("rbc.tfsa.investment.pdf", "2026.12.01.1")

    def parse(self, source: ImportSource) -> ParsedRbcTfsaDocument:
        pages = read_pdf_page_texts(source.content, error_message="Could not read the RBC TFSA PDF")
        return ParsedRbcTfsaDocument(
            source, self.identity, parse_tfsa_evidence(pages, source.filename)
        )


_FRENCH_MONTHS = {
    "jan": 1,
    "janvier": 1,
    "fév": 2,
    "févr": 2,
    "février": 2,
    "mar": 3,
    "mars": 3,
    "avr": 4,
    "avril": 4,
    "mai": 5,
    "jun": 6,
    "juin": 6,
    "jui": 7,
    "juil": 7,
    "juillet": 7,
    "aoû": 8,
    "août": 8,
    "sep": 9,
    "sept": 9,
    "septembre": 9,
    "oct": 10,
    "octobre": 10,
    "nov": 11,
    "novembre": 11,
    "déc": 12,
    "dec": 12,
    "décembre": 12,
}


def _parse_french_compact_date(value: str, default_year: int | None = None) -> str:
    compact = re.sub(r"\s+", "", value.strip().lower().replace(".", ""))
    match = re.fullmatch(r"(\d{1,2})([a-zéû]+)(\d{4})?", compact)
    if not match or match.group(2) not in _FRENCH_MONTHS:
        raise ValueError(f"Unsupported French date: {value}")
    year = int(match.group(3) or default_year or 0)
    if not year:
        raise ValueError(f"Year is missing from date: {value}")
    return date(year, _FRENCH_MONTHS[match.group(2)], int(match.group(1))).isoformat()


def _cents(text: str) -> int:
    return to_cents(text.replace(",", ""))


def _french_cents(text: str) -> int:
    return to_cents(text.replace(" ", "").replace(",", "."))


def _rate(text: str) -> float:
    try:
        return float(Decimal(text.replace(",", ".")) / 100)
    except InvalidOperation as error:
        raise ValueError("Invalid RBC GIC interest rate") from error


def parse_tfsa_evidence(page_texts: Iterable[str], filename: str) -> RbcTfsaEvidence:
    """Parse RBC French TFSA investment statements and CPG maturity notices."""
    pages = list(page_texts)
    text = "\n".join(pages).replace("\xa0", " ")
    is_french_tfsa = "Compte d'épargne libre d'impôt" in text
    is_english_maturity_notice = (
        "GIC Maturity Notice" in text and "Tax-Free Savings Account" in text
    )
    if not is_french_tfsa and not is_english_maturity_notice:
        raise ValueError(f"{filename} does not look like an RBC TFSA investment document")
    account_match = re.search(r"Numéro de compte\s*:\s*(\d+)", text)
    if not account_match:
        account_match = re.search(r"Account Number:\s*(\d+)", text)
    if not account_match:
        account_match = re.search(r"Votre n° de compte\s+Votre succursale\s*\n(\d+)", text)
    if not account_match:
        raise ValueError(f"Could not read the RBC TFSA account number in {filename}")
    notice_match = re.search(r"Date de l’avis\s*:\s*(\d{1,2})\s+([^,]+),\s*(\d{4})", text)
    if not notice_match:
        notice_match = re.search(r"Date:\s+([A-Z][a-z]+)\s+(\d{1,2}),\s+(\d{4})", text)
    statement_match = re.search(
        r"(\d{1,2})\s+janvier\s+(\d{4})\s+au\s+(\d{1,2})\s+décembre\s+(\d{4})", text
    )
    start = end = None
    opening = closing = savings_closing = None
    events: list[RbcTfsaSavingsEvent] = []
    gics: list[RbcTfsaGicEvidence] = []
    if statement_match:
        start = date(int(statement_match.group(2)), 1, int(statement_match.group(1))).isoformat()
        end = date(int(statement_match.group(4)), 12, int(statement_match.group(3))).isoformat()
        total_match = re.search(
            r"Total\s+\$([\d,]+\.\d{2})\s+\$([\d,]+\.\d{2})\s+\$([\d,]+\.\d{2})", text
        )
        if total_match:
            opening = _cents(total_match.group(1))
            closing = _cents(total_match.group(2))
        savings_match = re.search(
            r"Activité de vos dépôts d'épargne(.*?)(?:Activité de vos CPG|Page\s+\d+\s+de\s+\d+)",
            text,
            re.S,
        )
        if savings_match:
            event_pattern = re.compile(
                r"^(\d{1,2}[a-zéû]+\d{4})\s+(.+?)\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})$"
            )
            for line in savings_match.group(1).splitlines():
                match = event_pattern.match(line.strip())
                if match:
                    source_description = match.group(2).strip()
                    description = {
                        "Intérêtsréinvesti": "Interest reinvested",
                        "IntérêtsCPGversésàl'épargne": "GIC interest paid to savings",
                    }.get(source_description, source_description)
                    raw_line = line.strip()
                    events.append(
                        RbcTfsaSavingsEvent(
                            ParsedTransaction(
                                row_number=len(events) + 1,
                                transaction_date=_parse_french_compact_date(match.group(1)),
                                description=description,
                                amount_cents=_cents(match.group(3)),
                                raw_data=json.dumps({"source": RBC_TFSA_PDF, "raw_line": raw_line}),
                                category="Interest",
                                transaction_type="interest",
                            ),
                            printed_balance_cents=_cents(match.group(4)),
                            raw_line=raw_line,
                        )
                    )
            closing_match = re.search(r"Soldedeclôture\s+([\d,]+\.\d{2})", savings_match.group(1))
            if closing_match:
                savings_closing = _cents(closing_match.group(1))
    notice_year = int(notice_match.group(3)) if notice_match else None
    statement_gic_pattern = re.compile(
        r"BanqueRoyaleCPG\s+(\d{9})\s+(\d{1,2}[a-zéû]+\d{4})\s+"
        r"([\d,]+\.\d{2})\s+([\d.]+)\s+([\d,]+\.\d{2})\s+"
        r"(\d{1,2}[a-zéû]+\d{4})\s+([\d,]+\.\d{2})"
    )
    gic_match = statement_gic_pattern.search(text)
    redeemable = bool(re.search(r"Remboursable", text, re.IGNORECASE))
    if gic_match:
        gics.append(
            RbcTfsaGicEvidence(
                certificate=gic_match.group(1),
                start_date=_parse_french_compact_date(gic_match.group(2)),
                principal_cents=_cents(gic_match.group(3)),
                interest_rate=_rate(gic_match.group(4)),
                value_at_statement_cents=_cents(gic_match.group(5)),
                maturity_date=_parse_french_compact_date(gic_match.group(6)),
                maturity_value_cents=_cents(gic_match.group(7)),
                redeemable=redeemable,
            )
        )
    elif notice_match:
        certificate_match = re.search(r"Numéro de certificate\s*:\s*(\d+)", text)
        maturity_match = re.search(r"Date d’échéance\s*:\s*(\d{1,2})\s+([^,]+),", text)
        investment_match = re.search(
            r"(\d{1,2})\s+([^,]+),\s*(\d{4})\s+([\d ]+,\d{2})\s*\$\s*"
            r"([\d.,]+)\s*%\s*([\d ]+,\d{2})\s*\$",
            text,
        )
        if is_english_maturity_notice:
            certificate_match = re.search(r"Certificate\s*#:\s*(\d+)", text)
            maturity_match = re.search(
                r"Maturity Date:\s+([A-Z][a-z]+)\s+(\d{1,2}),\s+(\d{4})", text
            )
            investment_match = re.search(
                r"([A-Z][a-z]+)\s+(\d{1,2}),\s+(\d{4})\s+\$([\d,]+\.\d{2})\s+"
                r"([\d.]+)%\s+\$([\d,]+\.\d{2})",
                text,
            )
        if certificate_match and maturity_match and investment_match:
            if is_english_maturity_notice:
                maturity_date = date(
                    int(maturity_match.group(3)),
                    datetime.strptime(maturity_match.group(1), "%B").month,
                    int(maturity_match.group(2)),
                ).isoformat()
                start_date = date(
                    int(investment_match.group(3)),
                    datetime.strptime(investment_match.group(1), "%B").month,
                    int(investment_match.group(2)),
                ).isoformat()
                principal = _cents(investment_match.group(4))
                interest_rate = _rate(investment_match.group(5))
                maturity_value = _cents(investment_match.group(6))
            else:
                assert notice_year is not None
                maturity_date = date(
                    notice_year,
                    _FRENCH_MONTHS[maturity_match.group(2).lower()],
                    int(maturity_match.group(1)),
                ).isoformat()
                start_date = date(
                    int(investment_match.group(3)),
                    _FRENCH_MONTHS[investment_match.group(2).lower()],
                    int(investment_match.group(1)),
                ).isoformat()
                principal = _french_cents(investment_match.group(4))
                interest_rate = _rate(investment_match.group(5))
                maturity_value = _french_cents(investment_match.group(6))
            gics.append(
                RbcTfsaGicEvidence(
                    certificate_match.group(1),
                    start_date,
                    principal,
                    interest_rate,
                    None,
                    maturity_date,
                    maturity_value,
                    redeemable,
                )
            )
    if not gics and not statement_match:
        raise ValueError(f"Could not read the RBC TFSA CPG details in {filename}")
    if statement_match and closing is None:
        raise ValueError(f"Could not read the RBC TFSA statement totals in {filename}")
    return RbcTfsaEvidence(
        account_match.group(1),
        "statement" if statement_match else "maturity_notice",
        start,
        end,
        opening,
        closing,
        savings_closing,
        tuple(events),
        tuple(gics),
    )
