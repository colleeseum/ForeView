# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Source tags stored with raw rows imported from rbc documents.

Rows with these tags carry the balance printed on the statement in their
``balance`` field. The values are persisted, so they must never change.
"""

RBC_GIC_PDF = "rbc_gic_pdf"
RBC_GIC_PDF_CASH = "rbc_gic_pdf_cash"
RBC_GIC_HISTORY_SNAPSHOT_SOURCE = "RBC GIC PDF"
RBC_TFSA_PDF = "rbc_tfsa_pdf"
RBC_TFSA_SNAPSHOT_SOURCE = "RBC TFSA PDF"
RBC_DEPOSIT_SNAPSHOT_SOURCE = "RBC PDF reconciliation"

STATEMENT_SOURCES = (
    RBC_GIC_PDF,
    RBC_GIC_PDF_CASH,
    RBC_TFSA_PDF,
)
