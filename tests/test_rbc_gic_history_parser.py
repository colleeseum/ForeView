# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

import json
from dataclasses import FrozenInstanceError

import pytest

from ingestion.parsing.import_source import ImportSource
from institutions.rbc.gic_history_parser import (
    RbcGicHistoryParser,
    parse_gic_history,
    parse_gic_transaction_history,
)

GIC = """Account Transaction History
RESP.. 000001234
Redeemable Term Deposit #000000005
Total
Date Description Value
01 Jun 2026 Opening Balance 7.44
03 Jun 2026 Maturity Value Reinvested 90,071,992,547,409.93
03 Jun 2026 Maturity Value Reinvested 90,071,992,547,409.93
02 Jun 2026 Interest 7.44 0.00
30 Jun 2026 Closing Balance 7.44 0.00
RBC Savings Deposit
Total
Date Description Value
01 Jun 2026 Interest 1.22
30 Jun 2026 Closing Balance 0.00
"""


def test_exact_gic_history_keeps_occurrences_and_explicit_zero():
    evidence = parse_gic_history([GIC], "synthetic.pdf")
    assert (evidence.account_type, evidence.account_number, evidence.certificate) == (
        "resp",
        "000001234",
        "000000005",
    )
    assert evidence.gic_name == "Redeemable Term Deposit #000000005"
    assert evidence.redeemable
    assert evidence.closing_value_cents == evidence.savings_closing_cents == 0
    assert evidence.statement_date == "2026-06-30"
    first, second, interest = evidence.gic_rows
    [savings] = evidence.savings_rows
    assert [row.row_number for row in (first, second, interest, savings)] == [1, 2, 3, 4]
    assert first.raw_data == second.raw_data
    assert first.transaction_date == second.transaction_date == "2026-06-03"
    assert first.amount_cents == second.amount_cents == 9_007_199_254_740_993
    assert first.category == "Transfer" and first.transaction_type == "transfer"
    assert first.source_balance_cents is None
    assert interest.source_balance_cents == 0 and interest.transaction_date == "2026-06-02"
    assert savings.amount_cents == 122 and savings.transaction_type == "interest"
    assert json.loads(first.raw_data) == {
        "source": "rbc_gic_pdf",
        "raw_line": "03 Jun 2026 Maturity Value Reinvested 90,071,992,547,409.93",
    }
    assert json.loads(savings.raw_data)["source"] == "rbc_gic_pdf_cash"
    with pytest.raises(FrozenInstanceError):
        evidence.closing_value_cents = 100
    legacy = parse_gic_transaction_history([GIC])
    assert legacy["closing_value"] == 0
    assert legacy["savings_closing"] == 0


def test_savings_closing_is_optional():
    before_closing, _, _ = GIC.rpartition("30 Jun 2026 Closing Balance 0.00")
    evidence = parse_gic_history([before_closing], "synthetic.pdf")
    assert evidence.savings_closing_cents is None
    assert len(evidence.savings_rows) == 1


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (GIC.replace("RESP..", "Other.."), "does not look like"),
        (GIC.replace("RBC Savings Deposit", "Unrecognized"), "does not look like"),
        (GIC.replace("#000000005", ""), "Could not read the RBC GIC section"),
        (
            GIC.replace("30 Jun 2026 Closing Balance 7.44 0.00", ""),
            "Could not read RBC GIC transactions",
        ),
        (GIC.replace("02 Jun 2026", "32 Jun 2026"), "does not match format"),
    ],
)
def test_gic_history_rejects_malformed_summary_or_dates(text, reason):
    with pytest.raises(ValueError, match=reason):
        parse_gic_history([text], "synthetic.pdf")


def test_gic_history_rejects_unreadable_pdf():
    with pytest.raises(ValueError, match="Could not read the statement PDF"):
        RbcGicHistoryParser().parse(ImportSource("broken.pdf", b"broken"))
