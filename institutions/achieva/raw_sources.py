# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Source tags stored with raw rows imported from achieva documents.

Rows with these tags carry the balance printed on the statement in their
``balance`` field. The values are persisted, so they must never change.
"""

ACHIEVA_GIC_PDF = "achieva_gic_pdf"
ACHIEVA_GIC_SNAPSHOT_SOURCE = "Achieva GIC PDF"

STATEMENT_SOURCES = (ACHIEVA_GIC_PDF,)
