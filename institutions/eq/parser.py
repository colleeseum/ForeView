# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Parser for EQ monthly PDF transaction statements."""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

_MONTHS = "Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec"
_DATE_LINE = re.compile(rf"^({_MONTHS})\s+(\d{{1,2}})\s+(.+)$")
_MONEY = re.compile(r"\$[\d,]+\.\d{2}")
_STATEMENT_YEAR = re.compile(r"^[A-Za-z]+\s+(\d{4})\s+Statement\s*$", re.MULTILINE)
_ACCOUNT_NUMBER = re.compile(r"Account\s*#\s*([\d -]+)", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class EqStatementRow:
    """EQ layout fields with the printed money preserved as decimal text."""

    page: int
    line: int
    transaction_date: str
    amount_text: str
    balance_text: str
    description: str = field(repr=False)
    raw_line: str = field(repr=False)

    def legacy_fields(self) -> dict[str, object]:
        """Keep the legacy raw evidence keys and numeric representation."""
        return {
            "page": self.page,
            "line": self.line,
            "date": self.transaction_date,
            "amount": float(self.amount_text),
            "description": self.description,
            "balance": float(self.balance_text),
            "raw_line": self.raw_line,
        }


def parse_eq_pdf_transactions(
    page_texts: Iterable[str], filename: str = "statement.pdf"
) -> tuple[str | None, list[dict[str, object]]]:
    """Parse EQ transaction rows while retaining the source row details."""
    statement = parse_eq_statement_rows(page_texts, filename)
    if statement is None:
        raise ValueError(f"{filename} does not look like an EQ monthly statement")
    statement_account, rows = statement
    return statement_account, [row.legacy_fields() for row in rows]


def parse_eq_statement_rows(
    page_texts: Iterable[str], filename: str
) -> tuple[str | None, tuple[EqStatementRow, ...]] | None:
    """Return None for other layouts and reject malformed EQ transaction rows."""
    pages = list(page_texts)
    full_text = "\n".join(pages)
    year_match = _STATEMENT_YEAR.search(full_text)
    if not year_match:
        return None
    year = int(year_match.group(1))
    account_match = _ACCOUNT_NUMBER.search(full_text)
    statement_account = re.sub(r"\D", "", account_match.group(1)) if account_match else None
    rows = []
    unparsed = 0
    for page_number, page_text in enumerate(pages, start=1):
        for line_number, line in enumerate(page_text.splitlines(), start=1):
            match = _DATE_LINE.match(line.strip())
            if not match:
                continue
            money = list(_MONEY.finditer(line))
            if len(money) < 2:
                unparsed += 1
                continue
            amount_match, balance_match = money[-2], money[-1]
            prefix = line[: amount_match.start()]
            amount = amount_match.group().replace("$", "").replace(",", "")
            if re.search(r"-\s*$", prefix):
                amount = "-" + amount
            description = line[match.start(3) : amount_match.start()]
            description = re.sub(r"-\s*$", "", description).strip()
            try:
                transaction_date = (
                    datetime.strptime(f"{match.group(1)} {match.group(2)} {year}", "%b %d %Y")
                    .date()
                    .isoformat()
                )
            except ValueError:
                unparsed += 1
                continue
            rows.append(
                EqStatementRow(
                    page=page_number,
                    line=line_number,
                    transaction_date=transaction_date,
                    amount_text=amount,
                    balance_text=balance_match.group().replace("$", "").replace(",", ""),
                    description=description,
                    raw_line=line.strip(),
                )
            )
    if unparsed:
        raise ValueError(f"Could not parse {unparsed} transaction row(s) in {filename}")
    if not rows:
        raise ValueError(f"No transaction rows found in {filename}")
    return statement_account, tuple(rows)
