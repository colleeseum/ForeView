# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from domain.validation_error import ValidationError


@dataclass(frozen=True, slots=True)
class AccountOwnership:
    """One person's ownership share in an account."""

    account_id: int
    person_id: int
    share: float


def validate_owner_shares(owners: Sequence[tuple[int, float]]) -> None:
    if not owners:
        raise ValidationError(
            "input_at_least_one_account_owner_is_required",
            "At least one account owner is required",
        )
    total = sum(share for _, share in owners)
    if abs(total - 1.0) > 0.000001:
        raise ValidationError(
            "input_account_ownership_shares_must_total_100",
            "Account ownership shares must total 100%",
        )
    if any(share <= 0 or share > 1 for _, share in owners):
        raise ValidationError(
            "input_ownership_shares_must_be_between_0_and_100",
            "Ownership shares must be between 0% and 100%",
        )
