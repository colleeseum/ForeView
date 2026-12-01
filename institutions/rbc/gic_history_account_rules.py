# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field

from domain.account import Account
from domain.gic_terms import GicTerms
from domain.money import from_cents
from ingestion.statement_import import account_digits
from institutions.rbc.gic_history_evidence import RbcGicHistoryEvidence


def validate_gic_history_parent(
    parent: Account | None, evidence: RbcGicHistoryEvidence, filename: str
) -> None:
    if parent is None or account_digits(parent.account_number) != account_digits(
        evidence.account_number
    ):
        raise ValueError(f"{filename} belongs to a different account")


@dataclass(frozen=True, slots=True)
class GicHistoryChildCreation:
    """New child terms and the parent classification they inherit."""

    parent: Account = field(repr=False)
    name: str = field(repr=False)
    account_number: str = field(repr=False)
    principal_cents: int
    redeemable: bool

    @classmethod
    def from_history(
        cls, parent: Account, evidence: RbcGicHistoryEvidence
    ) -> "GicHistoryChildCreation":
        if not evidence.certificate:
            raise ValueError("Could not identify the GIC certificate in this transaction history")
        return cls(
            parent,
            f"RBC GIC {evidence.certificate}",
            f"gic:{parent.id}:{evidence.certificate}",
            evidence.closing_value_cents,
            evidence.redeemable,
        )

    def terms(self) -> GicTerms:
        return GicTerms(
            account_number=self.account_number,
            principal=from_cents(self.principal_cents),
            redeemable=self.redeemable,
        )

    def matches_certificate(self, certificate: str) -> bool:
        """Mirror the repository's substring match for the parser's decimal certificate."""
        return certificate in self.name or certificate in self.account_number
