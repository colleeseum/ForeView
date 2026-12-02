# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field

from domain.account import Account


@dataclass(frozen=True, slots=True)
class GicAccountSnapshot:
    """Account metadata with the exact amounts used for importing and matching."""

    account: Account = field(repr=False)
    principal_cents: int | None
    maturity_value_cents: int | None
