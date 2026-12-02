# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Parser for Manulife Personal Plan RRSP progress and annual statements."""

import io
import json
import re
from collections.abc import Iterable
from datetime import date, datetime

import pdfplumber

from domain.money import from_cents, to_cents
from ingestion.parsing.import_source import ImportSource
from ingestion.parsing.parsed_transaction import ParsedTransaction
from ingestion.parsing.parser_identity import ParserIdentity
from ingestion.pdf_document import read_pdf_page_texts
from institutions.manulife.raw_sources import MANULIFE_RRSP_PDF
from institutions.manulife.rrsp_evidence import (
    ManulifeHolding,
    ManulifeRrspEvidence,
    ParsedManulifeRrsp,
    legacy_activity_row,
)


class ManulifeRrspParser:
    """Read Manulife statement figures without consulting persistent state."""

    identity = ParserIdentity("manulife.rrsp.pdf", "2026.12.02.1")

    def parse(self, source: ImportSource) -> ParsedManulifeRrsp:
        pages = read_pdf_page_texts(source.content)
        return ParsedManulifeRrsp(
            source, self.identity, parse_rrsp_evidence(pages, source.filename)
        )


def _cents(value: str) -> int:
    return to_cents(value.replace(",", ""))


def _parse_holdings(text: str, statement_end: str) -> tuple[ManulifeHolding, ...]:
    """Read the holdings table from Manulife annual and semiannual statements."""
    match = re.search(
        r"(?:Details\s*(?:of\s*)?(?:your\s*)?investments)(.*?)(?:Your\s*current\s*investment\s*instructions|Your\s*current\s*investment)",
        text,
        re.S | re.I,
    )
    if not match:
        return ()
    body = match.group(1)
    holdings: list[ManulifeHolding] = []
    row_pattern = re.compile(
        r"(\d{4})\s*(?=ML)(.*?)\s+([\d,]+\.\d{3,5})\s+\$?([\d,]+\.\d{4})\s+\$([\d,]+\.\d{2})\s+(\d+\.\d+)%",
        re.S,
    )
    asset_class = ""
    known_classes = (
        "Target Date Funds",
        "Balanced",
        "Cdn Lrg Cap Eqty",
        "US Large Cap Eqty",
        "Global Equity",
    )
    for row in row_pattern.finditer(body):
        name = " ".join(row.group(2).split())
        if not name or name.startswith("Total"):
            continue
        prefix = body[max(0, row.start() - 100) : row.start()]
        suffix_class = next(
            (candidate for candidate in known_classes if name.endswith(candidate)), None
        )
        if suffix_class:
            asset_class = suffix_class
            name = name[: -len(suffix_class)].strip()
        else:
            for candidate in known_classes:
                if candidate in prefix:
                    asset_class = candidate
                    break
        holdings.append(
            ManulifeHolding(
                valuation_date=statement_end,
                asset_class=asset_class,
                fund_code=row.group(1),
                fund_name=name,
                units=row.group(3).replace(",", ""),
                unit_price=row.group(4).replace(",", ""),
                market_value_cents=_cents(row.group(5)),
                allocation_pct=row.group(6),
                source_text=row.group(0),
            )
        )
    return tuple(holdings)


def parse_rrsp_evidence(page_texts: Iterable[str], filename: str) -> ManulifeRrspEvidence:
    text = "\n".join(page_texts).replace("\xa0", " ")
    if "Manulife Financial Personal Plan" not in text or not re.search(
        r"Personal\s*Registered\s*Savings\s*Plan\s*\(RRSP\)", text
    ):
        raise ValueError(f"{filename} does not look like a Manulife RRSP statement")
    customer_match = re.search(
        r"(?:Your\s*customer\s*number\s*:?[\s]*|customer\s*number\s*:?[\s]*)(\d+)",
        text,
        re.IGNORECASE,
    )
    period_match = re.search(
        r"(January|February|March|April|May|June|July|August|September|October|November|December)\s*"
        r"(\d{1,2}),\s*(\d{4})\s*to\s*"
        r"(January|February|March|April|May|June|July|August|September|October|November|December)\s*"
        r"(\d{1,2}),\s*(\d{4})",
        text,
    )
    if not customer_match or not period_match:
        raise ValueError(f"Could not read the Manulife RRSP identity or period in {filename}")
    start_date = date(
        int(period_match.group(3)),
        datetime.strptime(period_match.group(1), "%B").month,
        int(period_match.group(2)),
    ).isoformat()
    end_date = date(
        int(period_match.group(6)),
        datetime.strptime(period_match.group(4), "%B").month,
        int(period_match.group(5)),
    ).isoformat()
    section = re.search(
        r"(?:What\s*happened\s*in\s*your\s*plan\s*this\s*period|happened\s*What\s*this\s*period\s*in\s*your\s*plan)(.*?)(?:Your\s*plan\s*assets\s*are\s*not\s*locked\s*in\.|How\s*your\s*investments\s*are\s*performing)",
        text,
        re.S | re.IGNORECASE,
    )
    if not section:
        raise ValueError(f"Could not read the Manulife RRSP period totals in {filename}")
    body = section.group(1)

    def value_after(label: str) -> int | None:
        label_pattern = r"\s*".join(re.escape(part) for part in label.split())
        match = re.search(rf"{label_pattern}\s*\$([\d,]+\.\d{{2}})", body, re.IGNORECASE)
        return _cents(match.group(1)) if match else None

    opening = value_after("Opening value")
    closing_match = re.search(
        r"Value\s*on\s*(?:[A-Za-z]+\s*\d{1,2},\s*\d{4})\s*\$([\d,]+\.\d{2})", body
    )
    closing = _cents(closing_match.group(1)) if closing_match else None
    incoming_label = "Plus money that went in"
    money_in = value_after(incoming_label)
    money_out = value_after("Less money that came out")
    if money_in is None:
        incoming_label = "Plus contributions for"
        contributions_section = re.search(
            r"Plus\s*contributions\s*for\s*:(.*?)(?:Plus\s*savings\s*bonus)",
            body,
            re.S | re.IGNORECASE,
        )
        money_in = 0
        if contributions_section:
            for line in contributions_section.group(1).splitlines():
                amounts = re.findall(r"\$([\d,]+\.\d{2})", line)
                if amounts:
                    money_in += _cents(amounts[-1])
    if money_out is None:
        money_out = 0
    bonus = value_after("Plus savings bonus")
    growth = value_after("Plus growth in value")
    if opening is None or closing is None:
        raise ValueError(f"Could not read the Manulife RRSP balances in {filename}")

    rows: list[ParsedTransaction] = []
    running = opening
    for amount, label, description, category, transaction_type in (
        (
            money_in,
            "Plus money that went in",
            "Manulife contributions",
            "Contribution",
            "contribution",
        ),
        (
            -money_out,
            "Less money that came out",
            "Manulife withdrawals",
            "Withdrawal",
            "withdrawal",
        ),
        (bonus or 0, "Plus savings bonus", "Manulife savings bonus", "Interest", "interest"),
        (growth or 0, "Plus growth in value", "Manulife investment growth", "Growth", "growth"),
    ):
        if not amount:
            continue
        running += amount
        rows.append(
            ParsedTransaction(
                row_number=len(rows) + 1,
                transaction_date=end_date,
                amount_cents=amount,
                source_balance_cents=running,
                description=description,
                category=category,
                transaction_type=transaction_type,
                raw_data=json.dumps(
                    {
                        "source": MANULIFE_RRSP_PDF,
                        "summary_label": label,
                        "balance": str(from_cents(running)),
                        "balance_basis": "statement_subtotals",
                    }
                ),
            )
        )
    if running != closing:
        raise ValueError(f"Manulife period totals do not reconcile in {filename}")
    return ManulifeRrspEvidence(
        customer_match.group(1),
        start_date,
        end_date,
        opening,
        closing,
        tuple(rows),
        _parse_holdings(text, end_date),
    )


def parse_rrsp_statement(
    page_texts: Iterable[str], filename: str = "statement.pdf"
) -> dict[str, object]:
    """Expose the original dollar-based parser result for legacy callers."""
    evidence = parse_rrsp_evidence(page_texts, filename)
    return {
        "account_number": evidence.account_number,
        "statement_start": evidence.statement_start,
        "statement_end": evidence.statement_end,
        "opening_value": float(from_cents(evidence.opening_value_cents)),
        "closing_value": float(from_cents(evidence.closing_value_cents)),
        "rows": [legacy_activity_row(row) for row in evidence.rows],
        "holdings": [holding.legacy_values() for holding in evidence.holdings],
    }


def is_manulife_rrsp_pdf(content: bytes) -> bool:
    try:
        with pdfplumber.open(io.BytesIO(content)) as pdf:
            text = "\n".join(page.extract_text() or "" for page in pdf.pages[:3])
        return "Manulife Financial Personal Plan" in text and bool(
            re.search(r"Personal\s*Registered\s*Savings\s*Plan\s*\(RRSP\)", text)
        )
    except Exception:
        return False
