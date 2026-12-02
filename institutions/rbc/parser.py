# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Parsers for RBC transaction and investment documents."""

import io
import re
from collections.abc import Iterable
from datetime import datetime

import pdfplumber

from domain.deposit_statement_summary import DepositStatementSummary
from domain.money import from_cents, to_cents
from institutions.rbc.gic_history_parser import (
    parse_gic_transaction_history as parse_gic_transaction_history,
)
from institutions.rbc.tfsa_evidence import legacy_dollars
from institutions.rbc.tfsa_parser import parse_tfsa_evidence


def parse_deposit_statement_text(text: str, filename: str = "statement.pdf") -> dict[str, object]:
    """Expose the existing summary's numeric dollar fields for legacy callers."""
    summary = parse_deposit_summary(text, filename)
    deposits = summary.statement_deposits_cents
    withdrawals = summary.statement_withdrawals_cents
    return {
        "account_number": summary.account_number,
        "statement_start": summary.statement_start,
        "statement_end": summary.statement_end,
        "opening_balance": float(from_cents(summary.opening_balance_cents)),
        "closing_balance": float(from_cents(summary.closing_balance_cents)),
        "statement_deposits": float(from_cents(deposits)) if deposits is not None else None,
        "statement_withdrawals": float(from_cents(withdrawals))
        if withdrawals is not None
        else None,
    }


def parse_deposit_summary(text: str, filename: str) -> DepositStatementSummary:
    """Extract the supported statement layouts with cent-exact printed amounts."""
    text = text.replace("\xa0", " ")
    english = "Personal Deposit Account" in text and "Account Summary" in text
    french = "Compte de dépôt de particulier" in text and "Sommaire du compte" in text
    if not english and not french:
        raise ValueError(f"{filename} does not look like an RBC deposit statement")
    if english:
        period = re.search(
            r"For\s+([A-Za-z]+\s+\d{1,2},\s+\d{4})\s*-\s*([A-Za-z]+\s+\d{1,2},\s+\d{4})",
            text,
        )
        account_match = re.search(
            r"Transit Number\s*:\s*(\d+).*?Account Number\s*:\s*(\d+)", text, re.S
        )
        opening = re.search(r"Opening Balance.*?\$([\d,]+\.\d{2})", text, re.S)
        closing = re.search(r"Closing Balance.*?\$([\d,]+\.\d{2})", text, re.S)
        totals = re.search(
            r"Total deposits.*?Total withdrawals.*?\+\s*\$([\d,]+\.\d{2}).*?-\s*\$([\d,]+\.\d{2})",
            text,
            re.S,
        )

        def parse_date(value: str) -> str:
            for date_format in ("%B %d, %Y", "%b %d, %Y"):
                try:
                    return datetime.strptime(value, date_format).date().isoformat()
                except ValueError:
                    continue
            raise ValueError(f"Unsupported RBC statement date: {value}")

        def amount_cents(match: re.Match[str], group: int = 1) -> int:
            return to_cents(match.group(group).replace(",", ""))

    else:
        period = re.search(
            r"Compte de dépôt de particulier\s*\|\s*(\d{1,2}\s+[^\s]+\s+\d{4})\s*-\s*(\d{1,2}\s+[^\s]+\s+\d{4})",
            text,
        )
        account_match = re.search(
            r"Numéro de transit\s*:\s*(\d+).*?Numéro de compte\s*:\s*(\d+)", text, re.S
        )
        french_money = r"([\d ]+,\d{2})\s*\$"
        opening = re.search(r"Solde d’ouverture.*?" + french_money, text, re.S)
        closing = re.search(r"Solde de clôture.*?" + french_money, text, re.S)
        totals = None
        french_months = {
            "janvier": "January",
            "février": "February",
            "mars": "March",
            "avril": "April",
            "mai": "May",
            "juin": "June",
            "juillet": "July",
            "août": "August",
            "sept.": "September",
            "septembre": "September",
            "octobre": "October",
            "novembre": "November",
            "décembre": "December",
        }

        def parse_date(value: str) -> str:
            day, month, year = value.split()
            english_month = french_months.get(month.lower())
            if english_month is None:
                raise ValueError(f"Unsupported RBC statement date: {value}")
            return datetime.strptime(f"{day} {english_month} {year}", "%d %B %Y").date().isoformat()

        def amount_cents(match: re.Match[str], group: int = 1) -> int:
            return to_cents(match.group(group).replace(" ", "").replace(",", "."))

    if not period or not account_match or not opening or not closing:
        raise ValueError(f"Could not read the RBC statement summary in {filename}")
    start = parse_date(period.group(1))
    end = parse_date(period.group(2))
    if start > end:
        raise ValueError(f"RBC statement period ends before it starts in {filename}")
    return DepositStatementSummary(
        account_number=f"{account_match.group(1)}-{account_match.group(2)}",
        statement_start=start,
        statement_end=end,
        opening_balance_cents=amount_cents(opening),
        closing_balance_cents=amount_cents(closing),
        statement_deposits_cents=amount_cents(totals) if totals else None,
        statement_withdrawals_cents=amount_cents(totals, 2) if totals else None,
    )


def parse_tfsa_statement(
    page_texts: Iterable[str], filename: str = "statement.pdf"
) -> dict[str, object]:
    """Expose the existing dollar-based parser result for compatibility."""
    evidence = parse_tfsa_evidence(page_texts, filename)
    return {
        "account_number": evidence.account_number,
        "statement_start": evidence.statement_start,
        "statement_end": evidence.statement_end,
        "opening_value": legacy_dollars(evidence.opening_value_cents),
        "closing_value": legacy_dollars(evidence.closing_value_cents),
        "savings_closing": legacy_dollars(evidence.savings_closing_cents),
        "savings_events": [event.legacy_row() for event in evidence.savings],
        "gics": [
            {
                "certificate": gic.certificate,
                "start_date": gic.start_date,
                "principal": legacy_dollars(gic.principal_cents),
                "interest_rate": gic.interest_rate,
                "value_at_statement": legacy_dollars(gic.value_at_statement_cents),
                "maturity_date": gic.maturity_date,
                "maturity_value": legacy_dollars(gic.maturity_value_cents),
                "redeemable": gic.redeemable,
            }
            for gic in evidence.gics
        ],
        "document_type": evidence.document_type,
    }


def is_gic_transaction_history_pdf(content: bytes) -> bool:
    try:
        with pdfplumber.open(io.BytesIO(content)) as pdf:
            text = "\n".join(page.extract_text() or "" for page in pdf.pages[:1])
        return (
            "Account Transaction History" in text
            and "RBC Savings Deposit" in text
            and "Closing Balance" in text
        )
    except Exception:
        return False


def is_resp_gic_transaction_history_pdf(content: bytes) -> bool:
    try:
        with pdfplumber.open(io.BytesIO(content)) as pdf:
            text = "\n".join(page.extract_text() or "" for page in pdf.pages[:1])
        return (
            "Account Transaction History" in text
            and "RESP.." in text
            and "RBC Savings Deposit" in text
            and "Closing Balance" in text
        )
    except Exception:
        return False


def is_tfsa_gic_transaction_history_pdf(content: bytes) -> bool:
    try:
        with pdfplumber.open(io.BytesIO(content)) as pdf:
            text = "\n".join(page.extract_text() or "" for page in pdf.pages[:1])
        return (
            "Account Transaction History" in text
            and "TFSA.." in text
            and "RBC Savings Deposit" in text
            and "Closing Balance" in text
        )
    except Exception:
        return False
