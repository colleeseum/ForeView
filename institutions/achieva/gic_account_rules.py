# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

import re
from dataclasses import dataclass, field, replace

from account_types import account_type_registry
from domain.account import Account
from domain.gic_terms import GicTerms
from domain.money import optional_decimal_from_cents
from institutions.achieva.gic_evidence import AchievaGicDetails


def _name_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def matches_gic_name(stored_name: str | None, parsed_name: str) -> bool:
    """Match the existing Achieva case- and punctuation-independent name rule."""
    stored, parsed = _name_key(str(stored_name)), _name_key(parsed_name)
    return stored in parsed or parsed in stored


@dataclass(frozen=True, slots=True)
class AchievaChildCreation:
    parent: Account = field(repr=False)
    name: str = field(repr=False)
    principal_cents: int | None
    start_date: str

    @classmethod
    def from_evidence(cls, parent: Account, evidence: AchievaGicDetails) -> "AchievaChildCreation":
        if not parent.tax_treatment:
            account_type = account_type_registry().find(parent.account_type)
            parent = replace(
                parent, tax_treatment=account_type.tax_treatment if account_type else "unspecified"
            )
        return cls(parent, evidence.name, evidence.principal_cents, evidence.start_date)

    def terms(self) -> GicTerms:
        return GicTerms(
            account_number=f"gic:{self.parent.id}:{self.name}:open",
            principal=optional_decimal_from_cents(self.principal_cents),
            start_date=self.start_date,
        )
